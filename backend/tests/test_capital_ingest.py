import json

from app.rag.parsing.models import Chunk, TextBlock
from app.rag.parsing.quality import capital_dependencies, quality_warnings
from scripts.stage_b02 import stage


def test_formula_repair_is_limited_to_reviewed_articles(tmp_path):
    target = tmp_path / "stage"
    stage(target)
    report = json.loads((target / "preview.json").read_text(encoding="utf-8"))
    assert report["release_status"] == "candidate_only"
    assert report["chunks"] == 210
    assert len(report["outside_reviewed_package"]) == 3
    for changed in report["changes"]:
        article = changed["chunk"]["article"]
        assert any(article in note for note in report["source_warnings"])
        assert not any(article in note for note in report["candidate_warnings"])


def test_warn_on_ragged_tables_and_empty_image_formula():
    bad = TextBlock(page=2, order=0, kind="table", text="银行 | 档次\n甲")
    formula = Chunk(
        ordinal=2,
        page_start=2,
        page_end=2,
        sources=["text"],
        content="杠杆率计算公式为：",
    )
    notes = quality_warnings([bad], [formula], has_images=True)
    assert "图片公式" in notes[0] and "列数" in notes[1]
    assert (
        quality_warnings(
            [bad.model_copy(update={"text": "甲 | 乙\n1 | 2"})],
            [formula.model_copy(update={"part_count": 2})],
            has_images=True,
        )
        == []
    )
    assert len(capital_dependencies({"商业银行资本管理办法"})) == 3
    assert len(capital_dependencies({"附件19：调整后表内外资产余额计算方法"})) == 2
