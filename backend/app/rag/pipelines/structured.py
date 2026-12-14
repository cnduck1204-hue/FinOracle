"""结构化解析器：转换、解析、OCR、按条文切片。支持全部上传格式。"""

import asyncio
import logging
import tempfile
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageSequence
from pydantic import TypeAdapter, ValidationError

from app.core.config import ParsingSettings
from app.rag.files import download
from app.rag.models import IngestRun, ParsedUnits, SourceFile
from app.rag.parsing import PARSER_VERSION, TextBlock, convert_to_pdf, parse_file
from app.rag.parsing.converters import CONVERTIBLE_TYPES, ConverterProvider
from app.rag.parsing.errors import (
    document_empty,
    invalid_parse_options,
)
from app.rag.parsing.parameters import ParseRequest, parse_options
from app.rag.parsing.providers import create_document_converter, ocr_provider
from app.storage.keys import blocks_key, converted_pdf_key

logger = logging.getLogger(__name__)
_BLOCKS = TypeAdapter(list[TextBlock])
_TIFF_TYPES = frozenset({"tif", "tiff"})
_PREVIEW_PDF_TYPES = frozenset({"docx"}) | _TIFF_TYPES


def _flatten_rgb(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA", "P", "PA"):
        rgba = image.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        return rgb
    return image.copy() if image.mode == "RGB" else image.convert("RGB")


def _tiff_to_pdf(path: Path, workdir: Path) -> Path:
    output = workdir / "preview.pdf"
    with Image.open(path) as image:
        pages = [_flatten_rgb(frame) for frame in ImageSequence.Iterator(image)]
    if not pages:
        raise ValueError("TIFF image has no frames")
    pages[0].save(output, format="PDF", save_all=True, append_images=pages[1:])
    return output


def _sanitize_docx_for_preview(path: Path, workdir: Path) -> Path:
    """将含 WPS 私有 XML 等异常结构的 .docx 重序列化为洁净单栏 OOXML，避免 LibreOffice 转换超时。"""
    import docx

    src = docx.Document(str(path))
    clean = docx.Document()
    for para in src.paragraphs:
        if para.text.strip():
            clean.add_paragraph(para.text)
    for table in src.tables:
        new_table = clean.add_table(rows=len(table.rows), cols=len(table.columns))
        for r_idx, row in enumerate(table.rows):
            for c_idx, cell in enumerate(row.cells):
                new_table.cell(r_idx, c_idx).text = cell.text
    sanitized = workdir / f"{path.stem}_sanitized.docx"
    clean.save(str(sanitized))
    return sanitized


def _render_preview_pdf(
    path: Path,
    file_type: str,
    workdir: Path,
    converter_factory: Callable[[], ConverterProvider],
) -> Path | None:
    """为 .docx / .tiff 生成仅供原文对照使用的 PDF 副本；失败时降级返回 None。"""
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        if file_type == "docx":
            try:
                return converter_factory().to_pdf(path, workdir)
            except Exception:
                logger.warning(
                    "Direct DOCX preview PDF failed; retrying after OOXML sanitization",
                    exc_info=True,
                )
                sanitized = _sanitize_docx_for_preview(path, workdir)
                return converter_factory().to_pdf(sanitized, workdir)
        if file_type in _TIFF_TYPES:
            return _tiff_to_pdf(path, workdir)
    except Exception:
        logger.warning(
            "Preview PDF generation failed for %s", file_type, exc_info=True
        )
    return None


class StructuredParser:
    def __init__(
        self,
        settings: ParsingSettings,
        converter_factory: Callable[
            [ParsingSettings], ConverterProvider
        ] = create_document_converter,
    ) -> None:
        self.settings = settings
        self.converter_factory = converter_factory

    def accepts(self, source: SourceFile) -> bool:
        return True

    async def parse(self, run: IngestRun, source: SourceFile) -> ParsedUnits:
        try:
            request = ParseRequest.model_validate(source.parse_options)
        except ValidationError as error:
            raise invalid_parse_options() from error

        pdf_key: str | None = None
        with tempfile.TemporaryDirectory(prefix="finoracle-parse-") as directory:
            workdir = Path(directory)
            run.report("downloading")
            original = workdir / f"original.{source.file_type}"
            await asyncio.to_thread(download, run.storage, source.object_key, original)
            document = original
            if source.file_type in CONVERTIBLE_TYPES:
                run.report("converting")
                document = await asyncio.to_thread(
                    convert_to_pdf,
                    original,
                    self.converter_factory(self.settings),
                    workdir,
                )
                pdf_key = converted_pdf_key(source.document_id, source.version_id)
                await run.run_owned(
                    run.storage.put_file,
                    pdf_key,
                    document,
                    content_type="application/pdf",
                )
            result = await asyncio.to_thread(
                parse_file,
                document,
                ocr=ocr_provider(request.ocr),
                chunker=request.chunker,
                options=parse_options(request),
                progress=run.report,
            )
            if result.status == "empty":
                raise document_empty()
            if pdf_key is None and source.file_type in _PREVIEW_PDF_TYPES:
                preview = await asyncio.to_thread(
                    _render_preview_pdf,
                    original,
                    source.file_type,
                    workdir / "preview",
                    lambda: self.converter_factory(self.settings),
                )
                if preview is not None:
                    pdf_key = converted_pdf_key(source.document_id, source.version_id)
                    await run.run_owned(
                        run.storage.put_file,
                        pdf_key,
                        preview,
                        content_type="application/pdf",
                    )
            run.report("saving")
            blocks = workdir / "blocks.json"
            blocks.write_bytes(_BLOCKS.dump_json(result.blocks or []))
            await run.run_owned(
                run.storage.put_file,
                blocks_key(source.document_id, source.version_id),
                blocks,
                content_type="application/json",
            )
        return ParsedUnits(
            chunks=result.chunks,
            status=result.status,
            page_count=result.page_count,
            stats={
                **result.stats.model_dump(),
                # auto 时实际采用的切片方式与 OCR 实现
                "chunker": result.chunker,
                "ocr_provider": result.ocr_provider,
            },
            warnings=result.warnings,
            parser_version=PARSER_VERSION,
            pdf_object_key=pdf_key,
        )
