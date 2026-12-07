import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import UploadFile

from app.core.config import ParsingSettings
from app.core.exceptions import AppException
from app.services import chat_attachments, document_parsing


class _MemoryRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.store[key] = value

    async def mget(self, keys: list[str]) -> list[str | None]:
        return [self.store.get(k) for k in keys]


def test_parse_store_load_and_format_chat_attachment(monkeypatch: pytest.MonkeyPatch):
    async def _run():
        fake_parsed = SimpleNamespace(
            file_name="扫描件.png",
            file_type="png",
            page_count=1,
            ocr_provider="rapidocr",
            chunks=[
                SimpleNamespace(
                    content="第十三条 上市公司年度报告应当在每个会计年度结束之日起四个月内披露。"
                )
            ],
        )
        monkeypatch.setattr(
            document_parsing, "parse_upload", AsyncMock(return_value=fake_parsed)
        )
        cache = _MemoryRedis()
        user_id = uuid4()
        other_user = uuid4()
        upload = UploadFile(filename="扫描件.png", file=BytesIO(b"fake-png"))

        resp = await chat_attachments.parse_and_store_attachment(
            upload,
            user_id,
            cache,  # type: ignore[arg-type]
            ParsingSettings(),
        )
        assert resp.file_name == "扫描件.png"
        assert resp.file_type == "png"
        assert resp.ocr_used is True
        assert resp.page_count == 1
        assert resp.char_count > 10

        # Owner can load attachment
        loaded = await chat_attachments.load_attachments(
            [resp.id], user_id, cache  # type: ignore[arg-type]
        )
        assert len(loaded) == 1
        assert "四个月内披露" in loaded[0].content

        # Prompt formatting wraps in untrusted XML tags
        prompt_block = chat_attachments.format_attachments_for_prompt(loaded)
        assert "<uploaded_attachments>" in prompt_block
        assert 'file_name="扫描件.png"' in prompt_block
        assert 'ocr_used="true"' in prompt_block
        assert "四个月内披露" in prompt_block

        # Another user cannot load this attachment
        with pytest.raises(AppException) as exc:
            await chat_attachments.load_attachments(
                [resp.id], other_user, cache  # type: ignore[arg-type]
            )
        assert exc.value.code == "CHAT_ATTACHMENT_NOT_FOUND"
        assert exc.value.status_code == 404

    asyncio.run(_run())


def test_empty_attachment_raises_422(monkeypatch: pytest.MonkeyPatch):
    async def _run():
        fake_parsed = SimpleNamespace(
            file_name="blank.png",
            file_type="png",
            page_count=1,
            ocr_provider="rapidocr",
            chunks=[SimpleNamespace(content="   ")],
        )
        monkeypatch.setattr(
            document_parsing, "parse_upload", AsyncMock(return_value=fake_parsed)
        )
        cache = _MemoryRedis()
        upload = UploadFile(filename="blank.png", file=BytesIO(b"fake"))
        with pytest.raises(AppException) as exc:
            await chat_attachments.parse_and_store_attachment(
                upload,
                uuid4(),
                cache,  # type: ignore[arg-type]
                ParsingSettings(),
            )
        assert exc.value.code == "CHAT_ATTACHMENT_EMPTY"
        assert exc.value.status_code == 422

    asyncio.run(_run())
