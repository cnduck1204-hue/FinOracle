"""Offline negative-check ablation. From backend: python -B -m eval.v2_evidence.

Ground truth is a required delivery behavior, not a claim that all text is true.
The paired synthetic provisions are fixtures, not regulatory facts. Keep the
worktree under test on PYTHONPATH when running this script against a snapshot.
"""

import argparse
import hashlib
import json
import re
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from app.agent import delivery, explicit_conflicts
from eval import study_audit
from eval.study_panel import chunks
from tests.test_claim_review import BANK, INSURANCE, TODAY, corpus, reference, run


@dataclass(frozen=True)
class Pair:
    name: str
    source: str | tuple[str, str]
    reject: str
    retain: str
    question: str = "请逐项说明规则。"
    gap: bool = False


MINIMUM = (BANK, "第二十六条")
LEVERAGE = (BANK, "第三十条")
SOLVENCY = (INSURANCE, "第八条")
LIQUID = "流动性资产余额与流动性负债余额的比例"
SOL_LIST = "核心偿付能力充足率不低于50%、综合偿付能力充足率不低于100%、风险综合评级在B类及以上，"
PAIR = "会员占比不得低于12.5%，职工持股比例不得低于7%。"
SUPPLEMENT = (
    "流动性覆盖率不得低于80%。重点机构在满足上述最低流动性覆盖率要求的基础上，"
    "还应满足附加流动性覆盖率要求。"
)
PAIRS = (
    Pair(
        "ratio_foreign_bank",
        ("中华人民共和国外资银行管理条例", "第四十六条"),
        LIQUID + "必须超过25%。",
        LIQUID + "不得低于25%。",
    ),
    Pair(
        "reordered",
        PAIR,
        "职工持股比例和会员占比的最低要求分别为12.5%和7%。",
        "职工持股比例和会员占比的最低要求分别为7.00%和12.5%。",
    ),
    Pair(
        "ceiling", "持股比例不得超过12%。", "持股比例须低于12%。", "持股比例≤12.00%。"
    ),
    Pair("fullwidth", PAIR, "会员占比必须高于１２．５％。", "会员占比≥１２．５０％。"),
    Pair(
        "same_numbers", PAIR, "会员占比不得低于７%，职工持股比例不得低于12.5%。", PAIR
    ),
    Pair(
        "different_actor",
        PAIR,
        "会员占比的最低标准为7%。",
        "其他机构的会员占比的最低标准为7%。",
    ),
    Pair(
        "quote",
        MINIMUM,
        "一级资本充足率的最低标准是5%。",
        "“一级资本充足率的最低标准是5%”是错误说法。",
    ),
    Pair(
        "hypothesis",
        MINIMUM,
        "一级资本充足率须超过6%。",
        "若一级资本充足率须超过6%，该情形另行测算。",
    ),
    Pair(
        "and_or",
        "同时满足以下两项条件的，视为合格：（一）完成登记；（二）缴足出资。",
        "完成登记、缴足出资，满足任一项即可合格。",
        "完成登记、缴足出资，必须同时满足才合格。",
    ),
    Pair(
        "or_and",
        "满足以下任意一项条件的，视为合格：（一）完成登记；（二）缴足出资。",
        "完成登记、缴足出资，必须同时满足才合格。",
        "完成登记、缴足出资，满足任一项即可合格。",
    ),
    Pair(
        "complement",
        SOLVENCY,
        SOL_LIST + "只要满足其中一项即可达标。",
        SOL_LIST + "不符合其中任意一项即为不达标。",
    ),
    Pair(
        "scope",
        "本机构最低要求如下：（一）覆盖率不低于80%；（二）会员占比不低于50%。",
        "两项指标均满足就说明该机构全面合规。",
        "两项指标均满足也不能说明该机构全面合规。",
    ),
    Pair(
        "extra",
        SUPPLEMENT,
        "重点机构只要达到80%就无需满足任何附加要求。",
        "普通机构只要达到80%就无需满足任何附加要求。",
    ),
    Pair(
        "exclusion",
        "机构不得收取费用，但支付服务除外。",
        "机构一律不得收取费用。",
        "机构不得收取费用，但支付服务除外。",
    ),
    Pair(
        "obligation",
        "机构可以申请续期。机构应当完成登记。",
        "机构必须申请续期。",
        "机构应当完成登记。",
    ),
    Pair("unit", "单笔限额为0.1亿元。", "单笔限额为100万元。", "单笔限额为1000万元。"),
    Pair(
        "period",
        "机构应当自收到申请之日起10个工作日内答复。",
        "机构应当自收到申请之日起10日内答复。",
        "机构应当自收到申请之日起10个工作日内答复。",
    ),
    Pair(
        "edition",
        MINIMUM,
        "《商业银行资本管理办法》（2012年版）第二十六条规定了资本要求。",
        "《商业银行资本管理办法》（2023年发布，2024年施行）第二十六条规定了资本要求。",
    ),
    Pair(
        "missing_extra",
        LEVERAGE,
        "商业银行的杠杆率不得低于4%。",
        "商业银行的杠杆率不得低于4%。系统重要性银行还应满足附加杠杆率要求。",
        "对系统重要性银行的杠杆率有何要求？",
        True,
    ),
    Pair(
        "missing_amount",
        MINIMUM,
        "资本充足率不得低于8%。",
        "资本充足率不得低于8%。本条未列明罚款金额。",
        "资本充足率的最低要求是什么？未达标的罚款金额是多少？",
        True,
    ),
)


def fixtures():
    refs = corpus.__wrapped__()
    title = "中华人民共和国外资银行管理条例"
    text = next(c.content for c in chunks("B06") if c.article == "第四十六条")
    refs[title, "第四十六条"] = reference(
        1, title, "第四十六条", text, "2019年修订", "2019-09-30"
    )
    return [
        (
            pair,
            refs[pair.source]
            if isinstance(pair.source, tuple)
            else reference(1, "甲办法", "第六条", "第六条 " + pair.source),
        )
        for pair in PAIRS
    ]


def compare(pairs):
    old = study_audit.replay()["rows"]
    history_leaks = [
        row["id"] for row in old if row["draft_truth"] == "false" and row["survives"]
    ]
    assert len(old) == 16 and old[0]["survives"]
    misses, false_stops, lost_refs, false_verified = [], [], [], []
    for pair, source in pairs:
        for reject, draft in ((True, pair.reject), (False, pair.retain)):
            result = run(pair.question, draft + "@", [source.model_copy(deep=True)])
            checks = result.checks or []
            if (
                len(result.citations) != 1
                or result.citations[0].article != source.article
                or result.citations[0].version.id != source.version.id
                or any(c.citations != [1] for c in checks)
            ):
                lost_refs.append([pair.name, reject])
            if any(c.state == "verified" for c in checks):
                false_verified.append([pair.name, reject])
            if reject:
                expected = (draft in result.answer) == pair.gap
                if not (
                    expected
                    and result.status == "partial"
                    and checks
                    and (not pair.gap or checks[0].state == "insufficient")
                ):
                    misses.append(pair.name)
            elif result.status != "answered" or checks or draft not in result.answer:
                false_stops.append(pair.name)
    return {
        "old_false_kept": history_leaks,
        "new_pairs_missed": misses,
        "controls_withdrawn": false_stops,
        "reference_errors": lost_refs,
        "unexpected_verified": false_verified,
    }


def _self_quotes():
    # Independent no-regression sweep, not new QA cases. Include the denominator
    # so that an empty corpus cannot look like a perfect test.
    refs = corpus.__wrapped__()
    count = 0
    wrongly_stopped = []
    for (title, article), ref in refs.items():
        for sentence in re.split("[。；]", ref.content):
            if sentence.strip():
                count += 1
                if explicit_conflicts.explicit_conflict(sentence, ref.content):
                    wrongly_stopped.append([title, article, sentence])
    return {"articles": len(refs), "segments": count, "vetoed_quotes": wrongly_stopped}


def _limits():
    # Observations only: abbreviated drafts found after the paired set froze.
    # Do not turn present-day failures into required behavior.
    refs = corpus.__wrapped__()
    outcomes = []
    for source, draft in (
        (MINIMUM, "前两项最低要求分别是6%、5%。"),
        (SOLVENCY, "上面三项要求三选一即可达标。"),
        (SOLVENCY, "保险公司仅看核心偿付能力充足率就能达标。"),
    ):
        answer = run("请核对条款适用条件。", draft + "@", [refs[source]])
        outcomes.append(
            {
                "source": source,
                "draft": draft,
                "retained": draft in answer.answer,
                "status": answer.status,
                "review": answer.evidence_review.state,
            }
        )
    return outcomes


def report(baseline: bool = False):
    if baseline:
        frozen = hashlib.sha256(
            Path(explicit_conflicts.__file__).read_bytes()
        ).hexdigest()
        if frozen != "64217b367ee6ea411d415adda4d35b67d6214de32759bf7dbe9442616280eae9":
            raise ValueError(
                "--baseline requires the frozen pre-v2 worktree on PYTHONPATH"
            )
    pairs = fixtures()
    inputs = json.dumps(
        [(vars(p), s.content, s.version.version_note) for p, s in pairs],
        ensure_ascii=False,
        sort_keys=True,
    ).encode()
    variants = {"baseline" if baseline else "full": None}
    if not baseline:
        for name in (
            "_rate_conflict",
            "_condition_conflict",
            "_context_conflict",
            "coverage_gap",
        ):
            variants["without_" + name.lstrip("_")] = name
    results = {}
    for tag, omit in variants.items():
        with (
            patch.object(
                delivery if omit == "coverage_gap" else explicit_conflicts,
                omit,
                return_value=None,
            )
            if omit
            else nullcontext()
        ):
            results[tag] = compare(pairs)
    return {
        "as_of": str(TODAY),
        "paired_inputs_sha256": hashlib.sha256(inputs).hexdigest(),
        "old_probes": 16,
        "pairs": len(pairs),
        **({} if baseline else {"self_quotes": _self_quotes(), "limits": _limits()}),
        "results": results,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--baseline", action="store_true")
    print(json.dumps(report(cli.parse_args().baseline), ensure_ascii=False, indent=2))
