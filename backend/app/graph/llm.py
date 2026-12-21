"""用大模型读条文、复核规则识别出的关系：通读条文列出引用，判断关系类型，或在几个候选制度里选出被引用的那一部。

模型不能凭空产生结论。通读条文时每条引用必须附上逐字摘自原文的片段，由调用方核对（见 llm_extract）；
判断类型和消歧是**选择题**：

- 判断类型时只能在固定的几种关系里选，且只依据我们给出的原文摘录；
- 消歧时只能在我们给出的候选里选一个序号，或者选“都不是”；
- 每个回答都要带确信程度，调用方只采纳“高”；
- 回答格式不对、取值超出范围、网络或接口出错，一律当作没有回答，不影响已有结果。

请求里只有制度标题、文号和条文摘录。
"""

import json
import logging
import time
from collections.abc import Callable
from typing import Literal, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import GraphLlmSettings
from app.graph.llm_extract import LlmReference

logger = logging.getLogger(__name__)

_Verdict = TypeVar("_Verdict", bound=BaseModel)
Certainty = Literal["high", "medium", "low"]
JudgedType = Literal["cites", "based_on", "amends", "repeals", "none"]

_CLASSIFY_PROMPT = """你是金融监管制度的法规编辑。判断【来源制度】的下面这些原文，对【对方制度】建立的是哪一种关系。
只依据给出的原文，不要使用外部知识，不要猜测。

关系类型：
- repeals：原文明确写明对方被废止、失效或不再执行（整部）。
- amends：原文修改、调整、取代对方的条款，或形成对方修订后的新版本。
- based_on：原文说明本制度依据对方制定。
- cites：原文只是提及、适用、参照或引用对方。
- none：原文并不是在说对方这部制度，或无法判断。

只输出 JSON：{"relation_type": "...", "certainty": "high|medium|low", "reason": "一句话理由"}。
只有原文明确写出时 certainty 才能是 high；有任何疑问就写 medium 或 low。"""

_TARGET_PROMPT = """你是金融监管制度的法规编辑。【来源制度】的条文引用了一部名为“引用名称”的制度，
请在候选列表里选出与它是同一部制度的一项（可能只是简称、全称或错别字的差异）。

注意区分版本：试行与正式、不同年份、不同序号、不同发文机关的同名文件是不同的制度。
没有把握，或候选里没有，就把 choice 写成 null。

只输出 JSON：{"choice": 候选序号或null, "certainty": "high|medium|low", "reason": "一句话理由"}。"""


_EXTRACT_PROMPT = """你是金融监管制度的法规编辑。下面是【来源制度】的若干段原文（带序号）。
请找出每一段里提到的**其他**制度（法律、行政法规、部门规章、规范性文件、通知、指引等），并判断来源制度与它的关系。
只依据原文，不要使用外部知识，不要猜测。

关系类型：
- repeals：原文明确写明对方这部制度（整部）被废止、失效或不再执行，如“《X》同时废止”“废止《X》”。只废止其中几条的不算，那是 amends。
- amends：原文修改、调整、补充、取代对方的条款，或本制度是对方修订后的新版本。
- based_on：原文说明本制度根据、依据对方制定。
- cites：其余情形，如提及、适用、参照、衔接、转引。

不要列出：来源制度自己；表格、报表、附件、模板、书籍、文章的名称；“有关规定”之类既没有书名号也没有文号的泛指。
同一制度在多段出现时每段各列一次。字段要求：
- chunk：段的序号；
- title：原文里写的名称，去掉书名号；
- number：原文里紧跟名称的文号，没有写 null；
- quote：该段原文里连续的一小段（不超过 80 字），能看出这层关系，必须逐字摘自原文；
- certainty：原文明确写出才是 high，需要少量推断是 medium，拿不准就不要列出。

只输出 JSON：{"references":[{"chunk":0,"title":"","number":null,"relation_type":"","quote":"","certainty":""}]}；没有则输出 {"references":[]}。"""


class RelationVerdict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    relation_type: JudgedType
    certainty: Certainty
    reason: str = Field(default="", max_length=500)


class TargetVerdict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    choice: int | None
    certainty: Certainty
    reason: str = Field(default="", max_length=500)


# 这些状态码是密钥无效、余额不足、无权访问：再请求也不会成功，暂停一段时间不再请求
_FATAL_STATUSES = frozenset({401, 402, 403})
UNAVAILABLE_SECONDS = 600.0


class RelationJudge:
    def __init__(
        self,
        settings: GraphLlmSettings,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if settings.deepseek_api_key is None:
            raise ValueError("未配置 DEEPSEEK_API_KEY，无法使用模型复核")
        self._settings = settings
        self._client = client or httpx.AsyncClient(
            timeout=settings.graph_llm_timeout_seconds
        )
        self._owns_client = client is None
        self._clock = clock
        self._unavailable_until = 0.0
        self._unavailable_reason: str | None = None
        self.calls = 0

    @property
    def unavailable(self) -> str | None:
        """接口拒绝了请求（密钥无效、余额不足）时的原因；暂停期内不再发请求，期满后再试。"""
        if self._clock() < self._unavailable_until:
            return self._unavailable_reason
        return None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def classify(
        self, *, source_title: str, target_title: str, excerpts: list[str]
    ) -> RelationVerdict | None:
        reply = await self._complete(
            _CLASSIFY_PROMPT,
            {
                "来源制度": source_title,
                "对方制度": target_title,
                "原文": [text[:400] for text in excerpts[:3]],
            },
        )
        return self._parse(RelationVerdict, reply)

    async def choose_target(
        self,
        *,
        source_title: str,
        cited_title: str,
        cited_number: str | None,
        excerpt: str,
        candidates: list[dict[str, str | None]],
    ) -> TargetVerdict | None:
        reply = await self._complete(
            _TARGET_PROMPT,
            {
                "来源制度": source_title,
                "引用名称": cited_title,
                "引用文号": cited_number,
                "原文": excerpt[:400],
                "候选": [
                    {"序号": index, **item} for index, item in enumerate(candidates)
                ],
            },
        )
        verdict = self._parse(TargetVerdict, reply)
        if (
            verdict is not None
            and verdict.choice is not None
            and not 0 <= verdict.choice < len(candidates)
        ):
            # 序号超出我们给出的候选，不是有效的回答
            return None
        return verdict

    async def extract_references(
        self, *, source_title: str, segments: list[str]
    ) -> list[LlmReference] | None:
        """让模型读几段原文，列出其中引用的其他制度。

        返回 None 表示没有可用的回答；空列表表示读过、没有引用。个别条目格式不对时只丢弃
        该条。条目是否真的出自原文由调用方核对（见 llm_extract.verify）。
        """
        reply = await self._complete(
            _EXTRACT_PROMPT,
            {
                "来源制度": source_title,
                "原文": [
                    {"序号": index, "文本": text} for index, text in enumerate(segments)
                ],
            },
        )
        items = reply.get("references") if reply is not None else None
        if not isinstance(items, list):
            return None
        found: list[LlmReference] = []
        for item in items:
            try:
                found.append(LlmReference.model_validate(item))
            except ValidationError:
                logger.warning("graph_llm_unusable_reference")
        return found

    @staticmethod
    def _parse(model: type[_Verdict], reply: dict | None) -> _Verdict | None:
        if reply is None:
            return None
        try:
            return model.model_validate(reply)
        except ValidationError:
            logger.warning("graph_llm_unusable_reply")
            return None

    async def _complete(self, system: str, payload: dict) -> dict | None:
        if self.unavailable is not None:
            return None
        self.calls += 1
        try:
            response = await self._client.post(
                f"{self._settings.chat_base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._settings.deepseek_api_key.get_secret_value()}"
                },
                json={
                    "model": self._settings.chat_model,
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system},
                        {
                            "role": "user",
                            "content": json.dumps(payload, ensure_ascii=False),
                        },
                    ],
                },
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            reply = json.loads(content)
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status in _FATAL_STATUSES:
                self._unavailable_reason = f"HTTP {status}"
                self._unavailable_until = self._clock() + UNAVAILABLE_SECONDS
                logger.error(
                    "graph_llm_unavailable: HTTP %d，请检查 DEEPSEEK_API_KEY 与账户余额",
                    status,
                )
            else:
                logger.warning("graph_llm_failed: HTTP %d", status)
            return None
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
            # 不记录请求与回答内容，也不记录密钥
            logger.warning("graph_llm_failed: %s", type(error).__name__)
            return None
        return reply if isinstance(reply, dict) else None
