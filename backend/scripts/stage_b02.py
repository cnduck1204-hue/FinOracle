"""Stage B02 formula images as searchable text. No database or index writes.

Run from backend: python scripts/stage_b02.py NEW_DIRECTORY
Only the reviewed 2023 edition is supported. Keep the original PDF with the draft.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[2]

PDF_SHA = "315e6fb245883a576bfd4630851c6a3093544f222760579e84b7bad337625e37"
MD_LF_SHA = "8c3045d31f519dd243a7ec82684ae85d54e4b07a9dce9012f6c40620b7e3cbaf"
# Page 2, xrefs 15 and 19. Parentheses preserve the fraction bars in plain text.
FORMULAS = {
    "第十九条": (
        "资本充足率＝（总资本－对应资本扣除项）÷风险加权资产×100%",
        "一级资本充足率＝（一级资本－对应资本扣除项）÷风险加权资产×100%",
        "核心一级资本充足率＝（核心一级资本－对应资本扣除项）÷风险加权资产×100%",
    ),
    "第二十条": ("杠杆率＝（一级资本－一级资本扣除项）÷调整后表内外资产余额×100%",),
}


def stage(output: Path) -> None:
    sys.path.insert(0, str(ROOT / "backend"))
    from app.rag.parsing.parameters import ParseRequest
    from app.rag.parsing.quality import capital_dependencies
    from app.services.document_parsing import parse_document

    source = ROOT / "data/regulations/B02_商业银行资本管理办法_2023年发布.md"
    pdf = ROOT / "based_knowledge/official-regulations/商业银行资本管理办法.pdf"
    raw = source.read_bytes()
    if hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest() != MD_LF_SHA:
        raise ValueError(
            "B02 source changed. Review article boundaries before staging."
        )
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != PDF_SHA:
        raise ValueError("Unreviewed PDF edition")
    request = ParseRequest(ocr="none", max_chunk_chars=800, chunk_overlap=100)
    original = parse_document(source, request)
    text = raw.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    for article, formulas in FORMULAS.items():
        (anchor,) = [c.content for c in original.chunks if c.article == article]
        if not anchor.endswith("计算公式为：") or text.count(anchor) != 1:
            raise ValueError(f"Expected one empty formula at {article}")
        text = text.replace(anchor, newline.join((anchor, *formulas)))
    output.mkdir(parents=True, exist_ok=False)
    draft = output / source.name
    draft.write_bytes(text.encode("utf-8"))
    parsed = parse_document(draft, request)
    changes = []
    with pymupdf.open(pdf) as doc:
        for before, after in zip(original.chunks, parsed.chunks, strict=True):
            if before == after:
                continue
            article = after.article
            if (
                article not in FORMULAS
                or before.model_copy(update={"content": after.content}) != after
            ):
                raise ValueError(f"Unexpected change at {article}")
            if after.content.splitlines() != [before.content, *FORMULAS[article]]:
                raise ValueError(f"Formula lost in parsing {article}")
            xref = {"第十九条": 15, "第二十条": 19}[article]
            if not doc[1].get_image_rects(xref):
                raise ValueError("Formula image missing")
            image = doc.extract_image(xref)
            (output / f"{article}.{image['ext']}").write_bytes(image["image"])
            changes.append({"page": 2, "xref": xref, "chunk": after.model_dump()})
    if [c["chunk"]["article"] for c in changes] != list(FORMULAS):
        raise ValueError("Expected exactly two changed chunks")
    report = {
        "source_sha256": original.sha256,
        "pdf_sha256": PDF_SHA,
        "draft_sha256": parsed.sha256,
        "chunks": len(parsed.chunks),
        "changes": changes,
        "source_warnings": original.warnings,
        "candidate_warnings": parsed.warnings,
        # This stage contains the main regulation only. No accompanying text
        # has been reviewed here; mentions inside article 205 are not sources.
        "outside_reviewed_package": capital_dependencies(set()),
        "release_status": "candidate_only",
        "verification_required": ["effective_version", "mysql", "milvus", "citations"],
    }
    (output / "preview.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    stage(parser.parse_args().output)
