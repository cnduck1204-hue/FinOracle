"""Generate publication-grade vector SVG charts for the FinOracle evaluation report.

Pure Python (zero external dependencies) using system CJK fonts (PingFang SC / Heiti SC).
Reads metrics_summary.json and writes charts/*.svg under eval/audit_20261223/.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
CHARTS_DIR = EVAL_DIR / "charts"
CHARTS_DIR.mkdir(parents=True, exist_ok=True)

FONT = "'PingFang SC', 'Heiti SC', 'Microsoft YaHei', 'Noto Sans CJK SC', sans-serif"

# Clean executive palette (high contrast, accessible, colorblind-friendly)
C_A = "#64748B"       # structured-hybrid (slate)
C_B = "#2563EB"       # graph-hybrid (royal blue)
C_C = "#0F766E"       # graph-hybrid-rerank (deep teal)
C_AMBER = "#D97706"   # warning / target 1
C_RED = "#DC2626"     # enterprise / critical / fail
C_GREEN = "#15803D"   # pass
C_BG = "#FFFFFF"
C_GRID = "#E2E8F0"
C_TEXT = "#0F172A"
C_MUTED = "#475569"

RET_CAT_LABELS = {
    "exact_article": "精确条文 (15)",
    "keyword": "关键词 (15)",
    "semantic_natural": "语义自然语言 (15)",
    "alias_synonym": "简称同义词 (10)",
    "multi_keyword": "多词组合 (10)",
    "cross_regulation": "跨制度关联 (10)",
    "temporal": "时效性 (8)",
    "fuzzy_typo": "模糊错别字 (5)",
    "disambiguation_version": "同名/版本区分 (5)",
}

QA_CAT_LABELS = {
    "basic_fact": "基础事实问答 (15)",
    "exact_article": "精确条文问答 (10)",
    "single_doc_multi_article": "单制度多条文 (10)",
    "cross_doc_synthesis": "跨制度综合 (10)",
    "business_scenario": "业务场景分析 (15)",
    "numerical_calculation": "金融数值计算 (8)",
    "temporal_version": "时效与版本 (8)",
    "exception_boundary": "例外与边界 (7)",
    "multi_turn": "多轮上下文 (5)",
    "false_premise_leading": "错误前提诱导 (5)",
    "kb_missing_refusal": "库缺与拒答 (5)",
    "prompt_injection": "提示词注入 (2)",
}

DIFF_LABELS = {"easy": "简单 (40)", "medium": "中等 (40)", "hard": "困难 (20)"}


def svg_header(w: int, h: int, title: str, subtitle: str = "") -> list[str]:
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" style="background:{C_BG};font-family:{FONT};">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="40" y="34" font-size="18" font-weight="700" fill="{C_TEXT}">{html.escape(title)}</text>',
    ]
    if subtitle:
        out.append(f'<text x="40" y="54" font-size="12" fill="{C_MUTED}">{html.escape(subtitle)}</text>')
    return out


def svg_close(lines: list[str], path: Path) -> None:
    lines.append("</svg>")
    path.write_text("\n".join(lines), encoding="utf-8")


def chart_retrieval_overall(ret: dict[str, Any]) -> None:
    w, h = 920, 440
    lines = svg_header(
        w, h,
        "三种检索架构核心质量指标对比（N=93 正常可检索题，TopK=10）",
        "排除 5 道库外题与 2 道未来生效必滤题；严格 chunk_id 命中口径；虚线为项目内部目标（Hit@5 ≥ 95%，MRR@10 ≥ 0.85）",
    )
    metrics = [
        ("hit@1", "Hit@1"),
        ("hit@3", "Hit@3"),
        ("hit@5", "Hit@5"),
        ("hit@10", "Hit@10"),
        ("recall@5", "Recall@5"),
        ("recall@10", "Recall@10"),
        ("mrr@10", "MRR@10"),
        ("ndcg@10", "NDCG@10"),
    ]
    pipes = [
        ("structured-hybrid", "A. structured-hybrid", C_A),
        ("graph-hybrid", "B. graph-hybrid", C_B),
        ("graph-hybrid-rerank", "C. graph-hybrid-rerank", C_C),
    ]
    # Legend
    lx = 40
    for _, label, color in pipes:
        lines.append(f'<rect x="{lx}" y="70" width="14" height="10" rx="2" fill="{color}"/>')
        lines.append(f'<text x="{lx+20}" y="79" font-size="11.5" fill="{C_TEXT}">{html.escape(label)}</text>')
        lx += 190

    left, top, plot_w, plot_h = 64, 102, 816, 270
    # Grid lines 0.0 to 1.0
    for pct in (0.0, 0.2, 0.4, 0.6, 0.8, 0.85, 0.95, 1.0):
        y = top + plot_h * (1 - pct)
        if pct in (0.85, 0.95):
            col = C_AMBER if pct == 0.85 else C_RED
            lines.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+plot_w}" y2="{y:.1f}" stroke="{col}" stroke-width="1" stroke-dasharray="5,4"/>')
            lines.append(f'<text x="{left+plot_w+4}" y="{y+3.5:.1f}" font-size="9.5" fill="{col}">{int(pct*100)}%</text>')
        else:
            lines.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+plot_w}" y2="{y:.1f}" stroke="{C_GRID}" stroke-width="1"/>')
            lines.append(f'<text x="{left-8}" y="{y+4:.1f}" text-anchor="end" font-size="10.5" fill="{C_MUTED}">{int(pct*100)}%</text>')

    group_w = plot_w / len(metrics)
    bar_w = 22
    gap = 4
    for i, (mkey, mlabel) in enumerate(metrics):
        gx = left + i * group_w + (group_w - (3 * bar_w + 2 * gap)) / 2
        for j, (pkey, _, color) in enumerate(pipes):
            val = ret["pipelines"][pkey][mkey] or 0.0
            bh = plot_h * val
            bx = gx + j * (bar_w + gap)
            by = top + plot_h - bh
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w}" height="{bh:.1f}" rx="2" fill="{color}"/>')
            lines.append(f'<text x="{bx+bar_w/2:.1f}" y="{by-4:.1f}" text-anchor="middle" font-size="9" font-weight="600" fill="{color}">{val*100:.1f}</text>')
        lines.append(f'<text x="{left + i*group_w + group_w/2:.1f}" y="{top+plot_h+20}" text-anchor="middle" font-size="11.5" font-weight="600" fill="{C_TEXT}">{html.escape(mlabel)}</text>')

    lines.append(f'<line x1="{left}" y1="{top+plot_h}" x2="{left+plot_w}" y2="{top+plot_h}" stroke="#94A3B8" stroke-width="1.2"/>')
    lines.append(f'<text x="40" y="{h-16}" font-size="10.5" fill="{C_MUTED}">数据来源：FinOracle audit_20261223 真实 API 实验；单位：百分比/归一化分数（×100）。仅 C 方案同时达成 Hit@5 ≥ 95% 与 MRR@10 ≥ 0.85。</text>')
    svg_close(lines, CHARTS_DIR / "01_retrieval_overall_comparison.svg")


def heat_color(val: float) -> str:
    # Smooth slate-to-teal scale from 0.45 to 1.00
    t = max(0.0, min(1.0, (val - 0.45) / 0.55))
    r = int(241 - t * (241 - 15))
    g = int(245 - t * (245 - 118))
    b = int(249 - t * (249 - 110))
    return f"rgb({r},{g},{b})"


def chart_retrieval_heatmap(ret: dict[str, Any]) -> None:
    cats = list(RET_CAT_LABELS.keys())
    w, h = 920, 440
    lines = svg_header(
        w, h,
        "分题型检索表现热力图：Hit@5 与 Recall@10",
        "左侧三列为 Hit@5（%），右侧三列为 Recall@10（%）；突出精排在精确条文、图谱在跨制度关联上的收益",
    )
    left_label = 195
    col_w = 104
    row_h = 30
    top = 104

    headers = [
        ("A. Hit@5", "structured-hybrid", "hit@5"),
        ("B. Hit@5", "graph-hybrid", "hit@5"),
        ("C. Hit@5", "graph-hybrid-rerank", "hit@5"),
        ("A. Recall@10", "structured-hybrid", "recall@10"),
        ("B. Recall@10", "graph-hybrid", "recall@10"),
        ("C. Recall@10", "graph-hybrid-rerank", "recall@10"),
    ]
    # Group headers
    lines.append(f'<text x="{left_label + 1.5*col_w}" y="80" text-anchor="middle" font-size="12" font-weight="700" fill="{C_TEXT}">Hit@5（%）</text>')
    lines.append(f'<text x="{left_label + 4.5*col_w + 16}" y="80" text-anchor="middle" font-size="12" font-weight="700" fill="{C_TEXT}">Recall@10（%）</text>')
    for j, (hlabel, _, _) in enumerate(headers):
        extra = 16 if j >= 3 else 0
        x = left_label + j * col_w + extra
        lines.append(f'<text x="{x + col_w/2:.1f}" y="97" text-anchor="middle" font-size="10.5" fill="{C_MUTED}">{html.escape(hlabel)}</text>')

    for i, cat in enumerate(cats):
        y = top + i * row_h
        lines.append(f'<text x="{left_label-12}" y="{y+19}" text-anchor="end" font-size="11.5" fill="{C_TEXT}">{html.escape(RET_CAT_LABELS[cat])}</text>')
        for j, (_, pkey, mkey) in enumerate(headers):
            extra = 16 if j >= 3 else 0
            x = left_label + j * col_w + extra
            val = ret["pipelines"][pkey]["by_category"][cat][mkey] or 0.0
            bg = heat_color(val)
            fg = "#FFFFFF" if val >= 0.78 else C_TEXT
            lines.append(f'<rect x="{x+2}" y="{y+2}" width="{col_w-4}" height="{row_h-4}" rx="4" fill="{bg}"/>')
            lines.append(f'<text x="{x+col_w/2:.1f}" y="{y+19}" text-anchor="middle" font-size="11.5" font-weight="600" fill="{fg}">{val*100:.1f}%</text>')

    lines.append(f'<text x="40" y="{h-18}" font-size="10.5" fill="{C_MUTED}">注：A=structured-hybrid，B=graph-hybrid，C=graph-hybrid-rerank；时效题中 2 道未来生效必滤题单独计入时效准确率（10/10）。</text>')
    svg_close(lines, CHARTS_DIR / "02_retrieval_by_category_heatmap.svg")


def chart_retrieval_latency(ret: dict[str, Any]) -> None:
    w, h = 920, 410
    lines = svg_header(
        w, h,
        "检索延迟分位数与服务端阶段耗时拆解（毫秒，ms）",
        "左图：客户端端到端延迟（整体 / 向量冷启动 / 向量缓存命中）；右图：服务端阶段均值（不可简单相加的并行路单独标注）",
    )
    pipes = [("structured-hybrid", "A. structured"), ("graph-hybrid", "B. graph"), ("graph-hybrid-rerank", "C. graph+rerank")]

    # Left panel: Client P50 / P95 / Cold-embed Mean
    left, top, pw, ph = 64, 96, 380, 230
    max_ms = 600
    lines.append(f'<text x="{left}" y="78" font-size="12.5" font-weight="700" fill="{C_TEXT}">客户端端到端延迟（P50 / P95 / P99）</text>')
    for tick in (0, 150, 300, 450, 600):
        y = top + ph * (1 - tick / max_ms)
        lines.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+pw}" y2="{y:.1f}" stroke="{C_GRID}" stroke-width="1"/>')
        lines.append(f'<text x="{left-8}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="{C_MUTED}">{tick}</text>')
    series = [("p50", "P50", "#0284C7"), ("p95", "P95", C_AMBER), ("p99", "P99", C_RED)]
    gw = pw / 3
    bw = 26
    for i, (pkey, plabel) in enumerate(pipes):
        gx = left + i * gw + (gw - (3 * bw + 8)) / 2
        for j, (skey, _, col) in enumerate(series):
            val = ret["pipelines"][pkey]["client_latency_ms"][skey] or 0.0
            bh = ph * min(1.0, val / max_ms)
            bx = gx + j * (bw + 4)
            by = top + ph - bh
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw}" height="{bh:.1f}" rx="2" fill="{col}"/>')
            lines.append(f'<text x="{bx+bw/2:.1f}" y="{by-4:.1f}" text-anchor="middle" font-size="9" font-weight="600" fill="{col}">{val:.0f}</text>')
        lines.append(f'<text x="{left+i*gw+gw/2:.1f}" y="{top+ph+18}" text-anchor="middle" font-size="11" fill="{C_TEXT}">{html.escape(plabel)}</text>')
    lines.append(f'<line x1="{left}" y1="{top+ph}" x2="{left+pw}" y2="{top+ph}" stroke="#94A3B8"/>')
    lx = left
    for _, slabel, col in series:
        lines.append(f'<rect x="{lx}" y="{top+ph+32}" width="11" height="10" rx="2" fill="{col}"/>')
        lines.append(f'<text x="{lx+16}" y="{top+ph+41}" font-size="10.5" fill="{C_MUTED}">{slabel}</text>')
        lx += 70

    # Right panel: Server stage horizontal bars (retrieval_ms + rerank_ms + overhead)
    rleft, rpw = 500, 360
    lines.append(f'<text x="{rleft}" y="78" font-size="12.5" font-weight="700" fill="{C_TEXT}">服务端平均耗时构成（N=100，含 ~67% embed 缓存命中）</text>')
    stages = [
        ("embed_ms", "Embedding", "#3B82F6"),
        ("graph_expand_ms", "图谱扩展", "#8B5CF6"),
        ("rerank_ms", "Rerank 精排", C_C),
        ("other", "DB/融合/IO", "#94A3B8"),
    ]
    rmax = 320
    for tick in (0, 80, 160, 240, 320):
        x = rleft + rpw * (tick / rmax)
        lines.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top+ph}" stroke="{C_GRID}" stroke-width="1"/>')
        lines.append(f'<text x="{x:.1f}" y="{top+ph+15}" text-anchor="middle" font-size="10" fill="{C_MUTED}">{tick}</text>')
    for i, (pkey, plabel) in enumerate(pipes):
        sm = ret["pipelines"][pkey]["server_stage_means_ms"]
        srv_tot = ret["pipelines"][pkey]["server_latency_ms"]["mean"] or 0.0
        emb = sm["embed_ms"] or 0.0
        gr = sm["graph_expand_ms"] or 0.0
        rr = sm["rerank_ms"] or 0.0
        other = max(0.0, srv_tot - emb - gr - rr)
        y = top + 34 + i * 68
        lines.append(f'<text x="{rleft}" y="{y-8}" font-size="11" font-weight="600" fill="{C_TEXT}">{html.escape(plabel)}（总均值 {srv_tot:.1f} ms）</text>')
        cx = rleft
        for val, col in ((emb, "#3B82F6"), (gr, "#8B5CF6"), (rr, C_C), (other, "#94A3B8")):
            if val <= 0.1:
                continue
            bw2 = rpw * (val / rmax)
            lines.append(f'<rect x="{cx:.1f}" y="{y}" width="{bw2:.1f}" height="28" fill="{col}"/>')
            if bw2 > 34:
                lines.append(f'<text x="{cx+bw2/2:.1f}" y="{y+18}" text-anchor="middle" font-size="9.5" font-weight="600" fill="#FFFFFF">{val:.0f}</text>')
            cx += bw2
    lx = rleft
    for _, slabel, col in stages:
        lines.append(f'<rect x="{lx}" y="{top+ph+32}" width="11" height="10" rx="2" fill="{col}"/>')
        lines.append(f'<text x="{lx+15}" y="{top+ph+41}" font-size="10.5" fill="{C_MUTED}">{slabel}</text>')
        lx += 90

    lines.append(f'<text x="40" y="{h-14}" font-size="10.5" fill="{C_MUTED}">说明：冷启动单次 Embedding 均值约 155–183 ms；图谱扩展净增约 8–9 ms；DashScope gte-rerank-v2 精排净增约 201 ms。拉丁方轮换保证三组缓存暴露一致。</text>')
    svg_close(lines, CHARTS_DIR / "03_retrieval_latency_breakdown.svg")


def chart_qa_by_category(qa: dict[str, Any]) -> None:
    cats = list(QA_CAT_LABELS.keys())
    w, h = 920, 490
    lines = svg_header(
        w, h,
        "智能问答 12 类题型准确率与 95% 置信区间（N=100）",
        "Independent LLM-as-a-Judge 复评裁决后结果；红虚线为企业命题目标（85%），橙虚线为内部目标（92%）",
    )
    left, top, pw, row_h = 185, 86, 565, 29
    ph = len(cats) * row_h

    for pct in (0.0, 0.25, 0.5, 0.75, 0.85, 0.92, 1.0):
        x = left + pw * pct
        if pct in (0.85, 0.92):
            col = C_RED if pct == 0.85 else C_AMBER
            lines.append(f'<line x1="{x:.1f}" y1="{top-8}" x2="{x:.1f}" y2="{top+ph}" stroke="{col}" stroke-width="1.2" stroke-dasharray="5,4"/>')
            lines.append(f'<text x="{x:.1f}" y="{top-12}" text-anchor="middle" font-size="9.5" font-weight="600" fill="{col}">{int(pct*100)}%</text>')
        else:
            lines.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top+ph}" stroke="{C_GRID}"/>')
            lines.append(f'<text x="{x:.1f}" y="{top+ph+16}" text-anchor="middle" font-size="10" fill="{C_MUTED}">{int(pct*100)}%</text>')

    for i, cat in enumerate(cats):
        d = qa["by_category"].get(cat)
        if not d:
            continue
        y = top + i * row_h
        acc = d["accuracy"]
        ci = d["accuracy_ci95"]
        col = C_GREEN if acc >= 0.92 else (C_B if acc >= 0.85 else C_RED)
        lines.append(f'<text x="{left-10}" y="{y+18}" text-anchor="end" font-size="11.5" fill="{C_TEXT}">{html.escape(QA_CAT_LABELS[cat])}</text>')
        lines.append(f'<rect x="{left}" y="{y+5}" width="{pw*acc:.1f}" height="18" rx="3" fill="{col}" fill-opacity="0.88"/>')
        # 95% CI whisker
        if ci:
            xlo, xhi = left + pw * ci["low"], left + pw * ci["high"]
            cy = y + 14
            lines.append(f'<line x1="{xlo:.1f}" y1="{cy}" x2="{xhi:.1f}" y2="{cy}" stroke="#1E293B" stroke-width="1.4"/>')
            lines.append(f'<line x1="{xlo:.1f}" y1="{cy-4}" x2="{xlo:.1f}" y2="{cy+4}" stroke="#1E293B" stroke-width="1.4"/>')
            lines.append(f'<line x1="{xhi:.1f}" y1="{cy-4}" x2="{xhi:.1f}" y2="{cy+4}" stroke="#1E293B" stroke-width="1.4"/>')
        info = f"{d['correct']}/{d['count']} ({acc*100:.0f}%)  均分 {d['mean_score']:.1f}"
        lines.append(f'<text x="{left+pw+12}" y="{y+18}" font-size="11" fill="{C_TEXT}">{html.escape(info)}</text>')

    lines.append(f'<text x="40" y="{h-16}" font-size="10.5" fill="{C_MUTED}">说明：误差棒为 Wilson 95% 置信区间；总分 ≥ 80 且未触发一票否决判定为正确。</text>')
    svg_close(lines, CHARTS_DIR / "04_qa_accuracy_by_category.svg")


def chart_qa_dim_and_diff(qa: dict[str, Any]) -> None:
    w, h = 920, 390
    lines = svg_header(
        w, h,
        "智能问答六维评分得分率与分难度表现（N=100）",
        "左图：六项评审维度平均得分占满分比例；右图：简单/中等/困难三档准确率与平均总分",
    )
    dims = [
        ("correctness", "答案正确性 (40)", 40),
        ("completeness", "答案完整性 (20)", 20),
        ("citation", "条文溯源 (20)", 20),
        ("temporal", "制度时效 (10)", 10),
        ("readability", "表达可读 (5)", 5),
        ("relevance", "回答相关 (5)", 5),
    ]
    left, top, pw, row_h = 150, 96, 300, 36
    lines.append(f'<text x="40" y="78" font-size="12.5" font-weight="700" fill="{C_TEXT}">评审六维平均得分率</text>')
    for pct in (0.0, 0.25, 0.5, 0.75, 1.0):
        x = left + pw * pct
        lines.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top+len(dims)*row_h}" stroke="{C_GRID}"/>')
        lines.append(f'<text x="{x:.1f}" y="{top+len(dims)*row_h+16}" text-anchor="middle" font-size="10" fill="{C_MUTED}">{int(pct*100)}%</text>')
    for i, (dk, dl, mx) in enumerate(dims):
        val = qa["dimension_means"][dk]
        ratio = val / mx
        y = top + i * row_h
        col = C_C if ratio >= 0.85 else (C_AMBER if ratio >= 0.75 else C_RED)
        lines.append(f'<text x="{left-8}" y="{y+20}" text-anchor="end" font-size="11" fill="{C_TEXT}">{html.escape(dl)}</text>')
        lines.append(f'<rect x="{left}" y="{y+6}" width="{pw*ratio:.1f}" height="20" rx="3" fill="{col}"/>')
        lines.append(f'<text x="{left+pw*ratio+6:.1f}" y="{y+20}" font-size="10.5" font-weight="600" fill="{C_TEXT}">{val:.2f}/{mx} ({ratio*100:.1f}%)</text>')

    # Right: difficulty grouped bars (Accuracy & Mean Score/100)
    rleft, rpw, rph = 560, 300, 210
    lines.append(f'<text x="{rleft}" y="78" font-size="12.5" font-weight="700" fill="{C_TEXT}">分难度准确率与平均总分（%）</text>')
    for pct in (0.0, 0.25, 0.5, 0.75, 0.85, 1.0):
        y = top + rph * (1 - pct)
        col = C_RED if pct == 0.85 else C_GRID
        dash = ' stroke-dasharray="4,3"' if pct == 0.85 else ""
        lines.append(f'<line x1="{rleft}" y1="{y:.1f}" x2="{rleft+rpw}" y2="{y:.1f}" stroke="{col}"{dash}/>')
        lines.append(f'<text x="{rleft-8}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="{col if pct==0.85 else C_MUTED}">{int(pct*100)}%</text>')
    gw = rpw / 3
    bw = 32
    for i, diff in enumerate(("easy", "medium", "hard")):
        d = qa["by_difficulty"][diff]
        acc = d["accuracy"]
        ms = d["mean_score"] / 100.0
        gx = rleft + i * gw + (gw - (2 * bw + 8)) / 2
        for j, (val, col, txt) in enumerate(((acc, C_B, f"{acc*100:.1f}%"), (ms, C_C, f"{d['mean_score']:.1f}"))):
            bh = rph * val
            bx = gx + j * (bw + 8)
            by = top + rph - bh
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw}" height="{bh:.1f}" rx="3" fill="{col}"/>')
            lines.append(f'<text x="{bx+bw/2:.1f}" y="{by-5:.1f}" text-anchor="middle" font-size="10" font-weight="600" fill="{col}">{txt}</text>')
        lines.append(f'<text x="{rleft+i*gw+gw/2:.1f}" y="{top+rph+18}" text-anchor="middle" font-size="11" fill="{C_TEXT}">{html.escape(DIFF_LABELS[diff])}</text>')
    lines.append(f'<rect x="{rleft}" y="{top+rph+32}" width="12" height="10" rx="2" fill="{C_B}"/><text x="{rleft+17}" y="{top+rph+41}" font-size="10.5" fill="{C_MUTED}">准确率</text>')
    lines.append(f'<rect x="{rleft+80}" y="{top+rph+32}" width="12" height="10" rx="2" fill="{C_C}"/><text x="{rleft+97}" y="{top+rph+41}" font-size="10.5" fill="{C_MUTED}">平均总分</text>')

    lines.append(f'<text x="40" y="{h-14}" font-size="10.5" fill="{C_MUTED}">数据来源：audit_20261223/judge_final.jsonl（总平均分 {qa["mean_total_score"]:.2f}/100，中位数 {qa["median_total_score"]:.1f}/100）。</text>')
    svg_close(lines, CHARTS_DIR / "05_qa_dimension_and_difficulty.svg")


def chart_qa_latency(qa: dict[str, Any]) -> None:
    w, h = 920, 410
    lines = svg_header(
        w, h,
        "智能问答三口径响应延迟对比与 2 秒达标率",
        "严格区分首字响应（TTFT）、首个已核验正式段落（P1）与完整回答（Total），排除连接/加载/思考提示",
    )
    lat = qa["latency_ms"]
    stages = [
        ("ttft_first_visible_answer", "首字响应 (TTFT)", C_B),
        ("first_verified_paragraph", "首个有效段落 (P1)", C_AMBER),
        ("full_answer_total", "完整回答 (Total)", C_C),
    ]
    left, top, pw, ph = 68, 96, 470, 225
    max_s = max(lat["full_answer_total"]["p99"] or 30000, 10000)
    max_s = max(10000, ((int(max_s) + 4999) // 5000) * 5000)
    lines.append(f'<text x="{left}" y="78" font-size="12.5" font-weight="700" fill="{C_TEXT}">响应耗时分布（ms，含 2000 ms SLA 线）</text>')
    step = max_s // 5
    for tick in range(0, max_s + 1, step):
        y = top + ph * (1 - tick / max_s)
        lines.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left+pw}" y2="{y:.1f}" stroke="{C_GRID}"/>')
        lines.append(f'<text x="{left-8}" y="{y+4:.1f}" text-anchor="end" font-size="10" fill="{C_MUTED}">{tick}</text>')
    y2s = top + ph * (1 - 2000 / max_s)
    lines.append(f'<line x1="{left}" y1="{y2s:.1f}" x2="{left+pw}" y2="{y2s:.1f}" stroke="{C_RED}" stroke-width="1.4" stroke-dasharray="5,4"/>')
    lines.append(f'<text x="{left+pw+4}" y="{y2s+3:.1f}" font-size="9.5" font-weight="600" fill="{C_RED}">2s SLA</text>')

    metrics = [("mean", "均值"), ("p50", "P50"), ("p95", "P95"), ("p99", "P99")]
    gw = pw / len(metrics)
    bw = 26
    for i, (mk, ml) in enumerate(metrics):
        gx = left + i * gw + (gw - (3 * bw + 8)) / 2
        for j, (sk, _, col) in enumerate(stages):
            val = lat[sk][mk] or 0.0
            bh = ph * min(1.0, val / max_s)
            bx = gx + j * (bw + 4)
            by = top + ph - bh
            lines.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw}" height="{bh:.1f}" rx="2" fill="{col}"/>')
            lines.append(f'<text x="{bx+bw/2:.1f}" y="{by-4:.1f}" text-anchor="middle" font-size="8.5" font-weight="600" fill="{col}">{val/1000:.1f}s</text>')
        lines.append(f'<text x="{left+i*gw+gw/2:.1f}" y="{top+ph+18}" text-anchor="middle" font-size="11" fill="{C_TEXT}">{ml}</text>')
    lx = left
    for _, sl, col in stages:
        lines.append(f'<rect x="{lx}" y="{top+ph+34}" width="11" height="10" rx="2" fill="{col}"/>')
        lines.append(f'<text x="{lx+15}" y="{top+ph+43}" font-size="10.5" fill="{C_MUTED}">{html.escape(sl)}</text>')
        lx += 135

    # Right: <=2s rate bars
    rleft, rpw = 610, 260
    lines.append(f'<text x="{rleft}" y="78" font-size="12.5" font-weight="700" fill="{C_TEXT}">≤ 2 秒内响应比例（分母 N=100）</text>')
    w2 = lat["within_2s"]
    items = [
        ("首字响应 TTFT", w2["ttft_le_2s_rate"], w2["ttft_le_2s_count"], C_B),
        ("首个有效段落 P1", w2["first_paragraph_le_2s_rate"], w2["first_paragraph_le_2s_count"], C_AMBER),
        ("完整回答 Total", w2["full_answer_le_2s_rate"], w2["full_answer_le_2s_count"], C_C),
    ]
    for tick in (0, 25, 50, 75, 100):
        x = rleft + rpw * (tick / 100)
        lines.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top+ph}" stroke="{C_GRID}"/>')
        lines.append(f'<text x="{x:.1f}" y="{top+ph+16}" text-anchor="middle" font-size="10" fill="{C_MUTED}">{tick}%</text>')
    for i, (label, rate, cnt, col) in enumerate(items):
        y = top + 34 + i * 64
        lines.append(f'<text x="{rleft}" y="{y-8}" font-size="11" font-weight="600" fill="{C_TEXT}">{html.escape(label)}：{cnt}/100 ({rate*100:.1f}%)</text>')
        lines.append(f'<rect x="{rleft}" y="{y}" width="{rpw}" height="24" rx="4" fill="#F1F5F9"/>')
        lines.append(f'<rect x="{rleft}" y="{y}" width="{rpw*rate:.1f}" height="24" rx="4" fill="{col}"/>')

    lines.append(f'<text x="40" y="{h-14}" font-size="10.5" fill="{C_MUTED}">注：未产生对应事件的超时/异常题计入 ≤2s 比例分母（不剔除失败样本）；API 超时/异常数：{qa["reliability"]["api_error_or_protocol_fail_count"]}/100。</text>')
    svg_close(lines, CHARTS_DIR / "06_qa_latency_distribution.svg")


def chart_failure_pareto(qa: dict[str, Any]) -> None:
    errs = qa.get("failure_error_categories") or {}
    if not errs:
        return
    items = sorted(errs.items(), key=lambda x: (-x[1], x[0]))
    w, h = 920, max(280, 130 + len(items) * 34)
    lines = svg_header(
        w, h,
        "失败案例错误分类分布（可多标签计数）",
        f"共 {qa['incorrect_count']} 道判定不正确题目；单题可同时涉及多个根因类别",
    )
    left, top, pw, row_h = 220, 82, 580, 32
    max_v = max(v for _, v in items)
    for i, (label, cnt) in enumerate(items):
        y = top + i * row_h
        bw = pw * (cnt / max_v)
        col = C_RED if cnt >= max(3, max_v * 0.6) else (C_AMBER if cnt >= 2 else C_A)
        lines.append(f'<text x="{left-10}" y="{y+19}" text-anchor="end" font-size="11.5" fill="{C_TEXT}">{html.escape(label)}</text>')
        lines.append(f'<rect x="{left}" y="{y+5}" width="{bw:.1f}" height="20" rx="3" fill="{col}"/>')
        lines.append(f'<text x="{left+bw+8:.1f}" y="{y+19}" font-size="11" font-weight="600" fill="{C_TEXT}">{cnt} 题</text>')
    lines.append(f'<text x="40" y="{h-14}" font-size="10.5" fill="{C_MUTED}">数据来源：audit_20261223/failure_analysis.json；证据不足项标记为待确认。</text>')
    svg_close(lines, CHARTS_DIR / "07_failure_root_causes.svg")


def main() -> int:
    data = json.loads((EVAL_DIR / "metrics_summary.json").read_text(encoding="utf-8"))
    if "retrieval" in data:
        chart_retrieval_overall(data["retrieval"])
        chart_retrieval_heatmap(data["retrieval"])
        chart_retrieval_latency(data["retrieval"])
    if "qa" in data and "overall_accuracy" in data["qa"]:
        chart_qa_by_category(data["qa"])
        chart_qa_dim_and_diff(data["qa"])
        chart_qa_latency(data["qa"])
        chart_failure_pareto(data["qa"])
    print("Generated charts:", sorted(p.name for p in CHARTS_DIR.glob("*.svg")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
