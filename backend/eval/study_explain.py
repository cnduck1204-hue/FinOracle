"""Render an offline view of actual attach_confidence outputs without any labels.

From backend: .venv/bin/python -m eval.study_explain > ../docs/finoracle-study/search.html
"""

from html import escape
from itertools import groupby

from eval.study_match import attach
from eval.study_match_inputs import Unranked, added
from eval.study_match_rules import Query
from eval.study_panel import DAY, fixture


def examples():
    for case in ("MIN", "GAP"):
        question, refs, _, _ = fixture(case)
        hits = [
            Unranked(
                **r.model_dump(),
                ordinal=i,
                dense_score=None,
                dense_rank=None,
                keyword_rank=None,
                keyword_score=None,
            )
            for i, r in enumerate(refs, 1)
        ]
        yield (
            case,
            attach([dict(q=Query(question, DAY), pipeline="public-fixture")], hits),
        )
    for pro, ids in [
        (False, ("Z05", "Z10", "Z15", "Z18", "Z19", "Z25", "Z26")),
        (True, ("G13",)),
    ]:
        for qid, batch in groupby(added(pro=pro), lambda row: row["qid"]):
            if qid in ids:
                rows = list(batch)
                yield qid, attach(rows, [row["hit"] for row in rows])


def render(name, response):
    c = response.coverage
    out = [f'<section id="{escape(name)}"><h2>{escape(response.query)}</h2>']
    if c:
        out.append(
            f"<p>核对日 {c.as_of} · {c.document_count} 部制度 · {c.version_count} 个版本 · 去重后 {c.unique_hit_count} 处</p>"
        )
        out.extend('<p class="note">' + escape(g) + "</p>" for g in c.gaps)
    else:
        out.append("<p>历史结果未提供核对日和范围，请重新检索。</p>")
    out.append(
        '<p class="note">未逐项核实问题是否答全。请对照主体、条件和例外阅读原文。</p>'
    )
    for i, hit in enumerate(response.results, 1):
        score = hit.confidence
        level = (
            {"high": "高", "medium": "中", "low": "低"}[score.level]
            if score
            else "未提供"
        )
        out.append(
            f"<article><h3>《{escape(hit.document.title)}》{escape(hit.article or '片段')}</h3>"
        )
        out.append(
            f"<p>{escape(hit.version.version_note or '版本备注未填')} · {escape(hit.temporal_note or '时效待核对')}</p>"
        )
        v = hit.version
        dates = [f"返回片段 {i}/{len(response.results)}"]
        if v.effective_date:
            dates.append(f"登记生效 {v.effective_date}")
        if v.expiry_date:
            dates.append(f"登记失效 {v.expiry_date}（当日起）")
        out.append("<p>" + " · ".join(dates) + "</p>")
        out.append(
            "<blockquote>"
            + escape(hit.content or "未返回可读正文，请核对原件。")
            + "</blockquote>"
        )
        if score:
            out.append(
                f"<details><summary>查询匹配程度：{level}　查看计算依据</summary>"
            )
            out.append(
                f"<p>匹配分 {score.score}/100，不是结论正确率。旧界面标签：可信度 {score.score} · {level}</p>"
            )
            out.extend("<p>" + escape(s) + "</p>" for s in score.reasons)
            out.append("</details>")
        else:
            out.append("<p>无单条匹配信息</p>")
        out.append("</article>")
    return "".join(out) + "</section>"


def main():
    data = dict(examples())
    assert len(data) == 10
    for key in ("MIN", "GAP"):
        assert (
            data[key].results[0].confidence.score == 96
            and data[key].coverage.gaps == []
        )
    assert data["MIN"].results[0].content == data["GAP"].results[0].content
    assert data["Z26"].coverage.unique_hit_count < len(data["Z26"].results)
    legacy = data["MIN"].model_copy(
        update={"coverage": None, "confidence": data["MIN"].results[0].confidence}
    )
    assert (
        "历史结果" in render("old", legacy)
        and render("old", legacy).count("匹配分") == 1
    )
    print("""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FinOracle | 匹配解释 · 离线样例</title><style>
body{max-width:48rem;margin:auto;padding:1.25rem;line-height:1.7;color:#192e3c;font-family:system-ui,sans-serif}h1{font-size:1.6rem}h2{font-size:1.24rem}h3{font-size:1rem}nav{display:flex;flex-wrap:wrap;gap:1rem}a,summary{color:#005f68;cursor:pointer}section{margin-top:3rem;border-top:2px solid #385565}article{padding:.65rem 0;border-bottom:1px solid #c7d3d9}p{margin:.25rem 0;font-size:.93rem}blockquote{margin:.7rem 0;white-space:pre-line}details p{padding-left:1.25rem}.note{color:#814700}summary{padding:.45rem 0}</style>
<h1>条文匹配与适用日期</h1><p>离线研究样本 · 前两题命中同一条文。比较原文能否支持各自的问题。其余为构造候选，末组 G13 为历史召回片段。顺序固定，登记信息仅供本次回放。</p><nav>""")
    for key in data:
        print(f'<a href="#{key}">{key}</a>')
    print("</nav>")
    for key, response in data.items():
        print(render(key, response))
    print("</html>")


if __name__ == "__main__":
    main()
