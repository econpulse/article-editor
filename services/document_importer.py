"""
LUKB Investment Office — Dokumentenimport (.docx und .txt).
Extrahiert Überschriften, Absätze/Listen, Grafiken und Tabellen aus Word- oder
Plain-Text-Dateien und überführt sie in ein neues ArticleDocument.
"""

from __future__ import annotations

import hashlib
import html
import io
import logging
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph

from schemas.article import (
    ArticleDocument,
    ArticleMetadata,
    AuthorItem,
    BoxEndBlock,
    BoxStartBlock,
    FigureBlock,
    HeadingBlock,
    RichTextBlock,
    TableBlock,
    TableColumn,
    TableMerge,
)
from services.html_to_typst import sanitize_richtext_html
from services.pdf_extractor import extract_pdf_bytes
from services.svg_sanitize import sanitize_svg_bytes

logger = logging.getLogger("lukb_cms.importer")

DEFAULT_IMPORT_TEMPLATE_ID = "investment_focus"
MAX_IMPORT_IMAGE_BYTES = 15 * 1024 * 1024  # Analog zu server/editor_handlers.py
MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB entpacktes Limit (ZIP-Bomb-Schutz)
MAX_DOCX_ZIP_ENTRIES = 1000
MAX_DOCX_ZIP_RATIO = 100
MAX_IMPORT_IMAGES = 60
MAX_IMPORT_TOTAL_IMAGE_BYTES = 50 * 1024 * 1024


def _validate_docx_zip_safety(data: bytes, filename: str) -> None:
    """Prüft das DOCX-ZIP-Archiv vor dem Öffnen auf ZIP-Bomben, Entry-Flut und Kompressionsrate."""
    try:
        with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ZIP_ENTRIES:
                raise ValueError(
                    f"Die Word-Datei '{filename}' enthält zu viele Archiv-Einträge ({len(infos)} > {MAX_DOCX_ZIP_ENTRIES})."
                )
            total_uncompressed = sum(max(0, info.file_size) for info in infos)
            if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise ValueError(
                    f"Die entpackte Grösse von '{filename}' überschreitet das Limit von 100 MB."
                )
            compressed_len = max(1, len(data))
            if total_uncompressed > 10 * 1024 * 1024 and (total_uncompressed / compressed_len) > MAX_DOCX_ZIP_RATIO:
                raise ValueError(
                    f"Verdächtiges Kompressionsverhältnis in '{filename}' (möglicher ZIP-Bomb-Schutz)."
                )
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Die Word-Datei '{filename}' ist kein gültiges ZIP/DOCX-Archiv: {exc}") from exc

_SUPPORTED_IMAGE_MIMES: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}

_HEADING_STYLE_RE = re.compile(r"^(?:heading|überschrift)\s*(\d+)$", re.IGNORECASE)
_ORDERED_LIST_STYLE_RE = re.compile(r"(?:number|num|numbered)", re.IGNORECASE)
_TXT_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_TXT_UL_RE = re.compile(r"^[-*•▪–]\s+(.+)$")
_TXT_OL_RE = re.compile(r"^\d+[.)]\s+(.+)$")

_NS_A_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_NS_R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_NS_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_NS_V_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"
_NS_ASVG_BLIP = "{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip"

AssetSaver = Callable[[str, str, bytes, Optional[str]], str]


@dataclass
class ImportResult:
    """Ergebnis eines Dokumentenimports inkl. erzeugtem Artikel, Statistik und Hinweisen."""

    document: ArticleDocument
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, int] = field(
        default_factory=lambda: {
            "headings": 0,
            "paragraphs": 0,
            "figures": 0,
            "tables": 0,
            "skipped_images": 0,
        }
    )


def _decode_text_bytes(data: bytes) -> str:
    """Dekodiert Plain-Text-Bytes mit Fallbacks für UTF-8 (mit/ohne BOM) und Windows-1252."""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _empty_metadata() -> ArticleMetadata:
    """Erstellt leere Artikel-Metadaten, wenn im Importfile keine Header-Infos erkennbar sind."""
    return ArticleMetadata(
        title="",
        subtitle="",
        lead="",
        publication_date="",
        authors=[],
    )


def import_txt_bytes(
    data: bytes,
    filename: str = "import.txt",
    template_id: str = DEFAULT_IMPORT_TEMPLATE_ID,
    article_id: Optional[str] = None,
) -> ImportResult:
    """Importiert eine Plain-Text-Datei (.txt) in ein neues ArticleDocument."""
    text = _decode_text_bytes(data).replace("\r\n", "\n").replace("\r", "\n")
    chunks = [chunk.strip() for chunk in re.split(r"\n\s*\n", text) if chunk.strip()]

    blocks: list[dict[str, Any]] = []
    stats = {"headings": 0, "paragraphs": 0, "figures": 0, "tables": 0, "skipped_images": 0}
    warnings: list[str] = []

    for chunk in chunks:
        lines = [line.rstrip() for line in chunk.split("\n") if line.strip()]
        if not lines:
            continue

        # Einfache Markdown-Überschrift (# / ## / ###)
        if len(lines) == 1:
            m_head = _TXT_HEADING_RE.match(lines[0].strip())
            if m_head:
                level = min(3, len(m_head.group(1)))
                blocks.append(HeadingBlock(level=level, text=m_head.group(2).strip()).model_dump())
                stats["headings"] += 1
                continue

        # Aufzählungsliste (- / * / •)
        ul_matches = [_TXT_UL_RE.match(ln.strip()) for ln in lines]
        if all(m is not None for m in ul_matches):
            items_html = "".join(f"<li>{html.escape(m.group(1).strip())}</li>" for m in ul_matches if m)
            clean_html = sanitize_richtext_html(f"<ul>{items_html}</ul>")
            if clean_html:
                blocks.append(RichTextBlock(html=clean_html).model_dump())
                stats["paragraphs"] += 1
            continue

        # Nummerierte Liste (1. / 1))
        ol_matches = [_TXT_OL_RE.match(ln.strip()) for ln in lines]
        if all(m is not None for m in ol_matches):
            items_html = "".join(f"<li>{html.escape(m.group(1).strip())}</li>" for m in ol_matches if m)
            clean_html = sanitize_richtext_html(f"<ol>{items_html}</ol>")
            if clean_html:
                blocks.append(RichTextBlock(html=clean_html).model_dump())
                stats["paragraphs"] += 1
            continue

        # Standard-Absatz (einfache Zeilenumbrüche als <br>)
        escaped_lines = [html.escape(ln.strip()) for ln in lines]
        raw_html = f"<p>{'<br>'.join(escaped_lines)}</p>"
        clean_html = sanitize_richtext_html(raw_html)
        if clean_html:
            blocks.append(RichTextBlock(html=clean_html).model_dump())
            stats["paragraphs"] += 1

    if not blocks:
        warnings.append(f"Die Datei '{filename}' enthielt keinen importierbaren Text.")

    doc_model = ArticleDocument(
        id=article_id or str(uuid.uuid4()),
        template_id=template_id,
        status="draft",
        metadata=_empty_metadata(),
        blocks=blocks,
    )
    return ImportResult(document=doc_model, warnings=warnings, stats=stats)


def _is_truthy_oxml_prop(el: Any) -> bool:
    if el is None:
        return False
    val = el.get(qn("w:val"))
    if val is None:
        return True
    return str(val).strip().lower() not in ("0", "false", "off", "none")


def _run_element_to_html(r_el: Any) -> str:
    """Konvertiert ein einzelnes Word-`w:r`-Element inkl. Formatierung in HTML."""
    parts: list[str] = []
    for child in r_el:
        tag = child.tag
        if tag == qn("w:t"):
            if child.text:
                parts.append(html.escape(child.text))
        elif tag == qn("w:tab"):
            parts.append(" ")
        elif tag in (qn("w:br"), qn("w:cr")):
            br_type = child.get(qn("w:type"))
            if br_type in (None, "", "textWrapping"):
                parts.append("<br>")
        elif tag == qn("w:noBreakHyphen"):
            parts.append("-")

    content = "".join(parts)
    if not content:
        return ""

    rpr = r_el.find(qn("w:rPr"))
    if rpr is None:
        return content

    # Vertikale Ausrichtung (hoch-/tiefgestellt)
    vert = rpr.find(qn("w:vertAlign"))
    if vert is not None:
        val = (vert.get(qn("w:val")) or "").lower()
        if val == "superscript":
            content = f"<sup>{content}</sup>"
        elif val == "subscript":
            content = f"<sub>{content}</sub>"

    # Unterstrichen, Kursiv, Fett
    u_el = rpr.find(qn("w:u"))
    if u_el is not None and (u_el.get(qn("w:val")) or "").lower() not in ("none", "0", "false"):
        content = f"<u>{content}</u>"

    if _is_truthy_oxml_prop(rpr.find(qn("w:i"))):
        content = f"<em>{content}</em>"

    if _is_truthy_oxml_prop(rpr.find(qn("w:b"))):
        content = f"<strong>{content}</strong>"

    return content


def _paragraph_inline_html(paragraph: Paragraph) -> str:
    """Extrahiert formatierten Inline-HTML-Text (inkl. Hyperlinks, ohne Track-Changes-Löschungen)."""
    p_el = paragraph._p
    rels = getattr(paragraph.part, "rels", {})
    out: list[str] = []

    def _walk(node: Any) -> None:
        for child in node:
            tag = child.tag
            if tag == qn("w:del"):
                # Gelöschte Track-Changes-Inhalte überspringen
                continue
            if tag in (qn("w:ins"), qn("w:sdt"), qn("w:sdtContent")):
                _walk(child)
                continue
            if tag == qn("w:r"):
                out.append(_run_element_to_html(child))
                continue
            if tag == qn("w:hyperlink"):
                r_id = child.get(_NS_R_ID)
                href = ""
                if r_id and r_id in rels:
                    rel = rels[r_id]
                    if getattr(rel, "is_external", False):
                        href = str(getattr(rel, "target_ref", "") or "").strip()
                inner_parts: list[str] = []
                for sub in child:
                    if sub.tag == qn("w:r"):
                        inner_parts.append(_run_element_to_html(sub))
                inner_html = "".join(inner_parts)
                if inner_html:
                    if href and href.lower().startswith(("http://", "https://", "mailto:")):
                        out.append(f'<a href="{html.escape(href, quote=True)}">{inner_html}</a>')
                    else:
                        out.append(inner_html)
                continue

    _walk(p_el)
    return "".join(out).strip()


def _paragraph_plain_text(paragraph: Paragraph) -> str:
    """Extrahiert Klartext aus einem Absatz (ignoriert `w:del`-Track-Changes)."""
    parts: list[str] = []

    def _walk(node: Any) -> None:
        for child in node:
            if child.tag == qn("w:del"):
                continue
            if child.tag == qn("w:t") and child.text:
                parts.append(child.text)
            elif child.tag in (qn("w:tab"), qn("w:br"), qn("w:cr")):
                parts.append(" ")
            else:
                _walk(child)

    _walk(paragraph._p)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _detect_heading_level(paragraph: Paragraph) -> Optional[int]:
    """Ermittelt die Überschriften-Ebene (1..3) über Style-Namen oder XML-outlineLvl."""
    style_name = (paragraph.style.name if paragraph.style else "") or ""
    m = _HEADING_STYLE_RE.match(style_name.strip())
    if m:
        return max(1, min(3, int(m.group(1))))

    ppr = paragraph._p.find(qn("w:pPr"))
    if ppr is not None:
        outline = ppr.find(qn("w:outlineLvl"))
        if outline is not None:
            val = outline.get(qn("w:val"))
            try:
                lvl = int(val)
                if 0 <= lvl <= 8:
                    return max(1, min(3, lvl + 1))
            except (TypeError, ValueError):
                pass
    return None


def _build_numbering_format_cache(word_doc: Any) -> dict[tuple[str, str], str]:
    """Erstellt einen O(1)-Lookup (numId, ilvl) -> 'ol'|'ul' für das gesamte DOCX-Dokument."""
    cache: dict[tuple[str, str], str] = {}
    ordered_fmts = {"decimal", "lowerletter", "upperletter", "lowerroman", "upperroman"}
    try:
        numbering_part = getattr(word_doc.part, "numbering_part", None)
        if numbering_part is None:
            return cache
        n_el = numbering_part.numbering_definitions._numbering
        abstract_formats: dict[str, dict[str, str]] = {}
        for abs_el in n_el.findall(qn("w:abstractNum")):
            abs_id = abs_el.get(qn("w:abstractNumId"))
            if not abs_id:
                continue
            lvl_map: dict[str, str] = {}
            for lvl_el in abs_el.findall(qn("w:lvl")):
                ilvl_val = str(lvl_el.get(qn("w:ilvl")) or "0")
                fmt_el = lvl_el.find(qn("w:numFmt"))
                fmt = ((fmt_el.get(qn("w:val")) if fmt_el is not None else "") or "").lower()
                lvl_map[ilvl_val] = "ol" if fmt in ordered_fmts else "ul"
            abstract_formats[str(abs_id)] = lvl_map

        for num_el in n_el.findall(qn("w:num")):
            num_id = num_el.get(qn("w:numId"))
            abs_ref = num_el.find(qn("w:abstractNumId"))
            abs_id = abs_ref.get(qn("w:val")) if abs_ref is not None else None
            if not num_id or not abs_id:
                continue
            for ilvl_val, kind in abstract_formats.get(str(abs_id), {}).items():
                cache[(str(num_id), ilvl_val)] = kind
    except Exception:
        pass
    return cache


def _iter_docx_body_elements(parent_elm: Any):
    """Durchläuft direkte Absätze/Tabellen sowie Inhalte innerhalb von Content Controls (w:sdt)."""
    for child in parent_elm:
        if isinstance(child, (CT_P, CT_Tbl)):
            yield child
        elif child.tag == qn("w:sdt"):
            sdt_content = child.find(qn("w:sdtContent"))
            if sdt_content is not None:
                yield from _iter_docx_body_elements(sdt_content)
        elif child.tag == qn("w:sdtContent"):
            yield from _iter_docx_body_elements(child)


def _detect_list_kind(
    paragraph: Paragraph,
    numbering_cache: Optional[dict[tuple[str, str], str]] = None,
) -> Optional[str]:
    """Erkennt Listenabsätze und gibt `'ol'` oder `'ul'` zurück (sonst `None`)."""
    ppr = paragraph._p.find(qn("w:pPr"))
    style_name = ((paragraph.style.name if paragraph.style else "") or "").strip()

    num_pr = ppr.find(qn("w:numPr")) if ppr is not None else None
    is_list_style = style_name.lower().startswith(("list", "aufzählung", "listenabsatz"))

    if num_pr is None and not is_list_style:
        return None

    # Prüfe Numbering-Definition im Dokument, falls numId vorhanden
    if num_pr is not None:
        num_id_el = num_pr.find(qn("w:numId"))
        ilvl_el = num_pr.find(qn("w:ilvl"))
        num_id = num_id_el.get(qn("w:val")) if num_id_el is not None else None
        ilvl = ilvl_el.get(qn("w:val")) if ilvl_el is not None else "0"
        if num_id and num_id != "0":
            if numbering_cache is not None:
                cached = numbering_cache.get((str(num_id), str(ilvl)))
                if cached is not None:
                    return cached
            else:
                try:
                    numbering_part = paragraph.part.numbering_part
                    if numbering_part is not None:
                        n_el = numbering_part.numbering_definitions._numbering
                        abstract_id = None
                        for num_el in n_el.findall(qn("w:num")):
                            if num_el.get(qn("w:numId")) == str(num_id):
                                abs_ref = num_el.find(qn("w:abstractNumId"))
                                if abs_ref is not None:
                                    abstract_id = abs_ref.get(qn("w:val"))
                                break
                        if abstract_id is not None:
                            for abs_el in n_el.findall(qn("w:abstractNum")):
                                if abs_el.get(qn("w:abstractNumId")) == str(abstract_id):
                                    for lvl_el in abs_el.findall(qn("w:lvl")):
                                        if lvl_el.get(qn("w:ilvl")) == str(ilvl):
                                            fmt_el = lvl_el.find(qn("w:numFmt"))
                                            fmt = (fmt_el.get(qn("w:val")) if fmt_el is not None else "") or ""
                                            if fmt.lower() in (
                                                "decimal",
                                                "lowerletter",
                                                "upperletter",
                                                "lowerroman",
                                                "upperroman",
                                            ):
                                                return "ol"
                                            return "ul"
                except Exception:
                    pass

    if _ORDERED_LIST_STYLE_RE.search(style_name):
        return "ol"
    return "ul"


def _extract_paragraph_images(
    paragraph: Paragraph,
    article_id: str,
    asset_saver: Optional[AssetSaver],
    warnings: list[str],
    stats: dict[str, int],
    *,
    image_state: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Extrahiert eingebettete Grafiken aus einem Absatz und speichert sie dedupliziert via `asset_saver`."""
    figures: list[dict[str, Any]] = []
    related_parts = getattr(paragraph.part, "related_parts", {})
    if image_state is None:
        image_state = {"seen_hashes": {}, "count": 0, "total_bytes": 0}
    seen_hashes: dict[str, str] = image_state.setdefault("seen_hashes", {})

    rids: list[str] = []
    seen_rids: set[str] = set()

    # 1. Standard DrawingML (w:drawing / a:blip) + SVG-Erweiterung (asvg:svgBlip)
    for blip in paragraph._p.iter(_NS_A_BLIP):
        svg_blip = None
        for sub in blip.iter(_NS_ASVG_BLIP):
            svg_blip = sub
            break
        chosen_rid = None
        if svg_blip is not None:
            chosen_rid = svg_blip.get(_NS_R_EMBED)
        if not chosen_rid:
            chosen_rid = blip.get(_NS_R_EMBED)
        if chosen_rid and chosen_rid not in seen_rids:
            seen_rids.add(chosen_rid)
            rids.append(chosen_rid)

    # 2. Legacy VML (v:imagedata)
    for vml in paragraph._p.iter(_NS_V_IMAGEDATA):
        rid = vml.get(_NS_R_ID)
        if rid and rid not in seen_rids:
            seen_rids.add(rid)
            rids.append(rid)

    for rid in rids:
        part = related_parts.get(rid)
        if part is None:
            continue
        mime_type = str(getattr(part, "content_type", "") or "").lower().split(";")[0].strip()
        if mime_type == "image/jpg":
            mime_type = "image/jpeg"

        part_name = Path(str(getattr(part, "partname", "") or "grafik")).name
        if mime_type not in _SUPPORTED_IMAGE_MIMES:
            stats["skipped_images"] += 1
            warnings.append(
                f"Grafik '{part_name}' (Format {mime_type or 'unbekannt'}) wird nicht unterstützt und wurde übersprungen."
            )
            continue

        blob = getattr(part, "blob", b"")
        if not blob:
            continue
        if len(blob) > MAX_IMPORT_IMAGE_BYTES:
            stats["skipped_images"] += 1
            warnings.append(f"Grafik '{part_name}' überschreitet das Limit von 15 MB und wurde übersprungen.")
            continue

        if mime_type == "image/svg+xml":
            try:
                blob = sanitize_svg_bytes(blob)
            except ValueError as exc:
                stats["skipped_images"] += 1
                warnings.append(f"SVG-Grafik '{part_name}' wurde aus Sicherheitsgründen übersprungen: {exc}")
                continue

        ext = _SUPPORTED_IMAGE_MIMES[mime_type]
        if not part_name.lower().endswith(ext):
            part_name = f"{Path(part_name).stem}{ext}"

        digest = hashlib.sha256(blob).hexdigest()
        if digest in seen_hashes:
            asset_id = seen_hashes[digest]
        else:
            if image_state.get("count", 0) >= MAX_IMPORT_IMAGES:
                stats["skipped_images"] += 1
                warnings.append(f"Maximale Anzahl von {MAX_IMPORT_IMAGES} Grafiken pro Import erreicht.")
                continue
            if image_state.get("total_bytes", 0) + len(blob) > MAX_IMPORT_TOTAL_IMAGE_BYTES:
                stats["skipped_images"] += 1
                warnings.append("Gesamt-Bildvolumen von 50 MB pro Import überschritten.")
                continue
            if asset_saver is not None:
                asset_id = asset_saver(part_name, mime_type, blob, article_id)
            else:
                asset_id = f"asset_{uuid.uuid4().hex[:12]}"
            seen_hashes[digest] = asset_id
            image_state["count"] = int(image_state.get("count", 0)) + 1
            image_state["total_bytes"] = int(image_state.get("total_bytes", 0)) + len(blob)

        figures.append(
            FigureBlock(
                asset_id=asset_id,
                title="",
                subtitle="",
                source="",
            ).model_dump()
        )
        stats["figures"] += 1

    return figures


def _map_paragraph_align(paragraph: Paragraph) -> str:
    align = paragraph.alignment
    if align == WD_ALIGN_PARAGRAPH.RIGHT:
        return "right"
    if align == WD_ALIGN_PARAGRAPH.CENTER:
        return "center"
    if align == WD_ALIGN_PARAGRAPH.JUSTIFY:
        return "justify"
    return "left"


def _convert_docx_table(table: Table) -> Optional[dict[str, Any]]:
    """Konvertiert eine Word-Tabelle in ein `TableBlock`-Dict inkl. Zell-Merges."""
    raw_rows = list(table.rows)
    if not raw_rows:
        return None
    col_count = len(table.columns)
    if col_count <= 0:
        return None

    header_cells = raw_rows[0].cells
    body_rows_raw = raw_rows[1:]

    # Spaltenbreiten aus Kopfzeile ableiten (falls vorhanden)
    raw_widths: list[float] = []
    for c_idx in range(col_count):
        w = getattr(header_cells[c_idx], "width", None) if c_idx < len(header_cells) else None
        raw_widths.append(float(w) if w and w > 0 else 0.0)

    has_widths = all(w > 0 for w in raw_widths)
    total_w = sum(raw_widths) if has_widths else 0.0

    columns: list[TableColumn] = []
    running_pct = 0.0
    for c_idx in range(col_count):
        hdr_cell = header_cells[c_idx] if c_idx < len(header_cells) else None
        title = " ".join(_paragraph_plain_text(p) for p in hdr_cell.paragraphs).strip() if hdr_cell else ""
        if not title:
            title = f"Spalte {c_idx + 1}"

        # Ausrichtung aus erster Body-Zelle (oder Kopfzeile) ableiten
        align = "left"
        sample_cell = body_rows_raw[0].cells[c_idx] if body_rows_raw and c_idx < len(body_rows_raw[0].cells) else hdr_cell
        if sample_cell and sample_cell.paragraphs:
            align = _map_paragraph_align(sample_cell.paragraphs[0])

        if has_widths and total_w > 0:
            if c_idx < col_count - 1:
                pct = round((raw_widths[c_idx] / total_w) * 100.0, 1)
                running_pct = round(running_pct + pct, 1)
            else:
                pct = round(max(0.1, 100.0 - running_pct), 1)
        else:
            if c_idx < col_count - 1:
                pct = round(100.0 / col_count, 1)
                running_pct = round(running_pct + pct, 1)
            else:
                pct = round(max(0.1, 100.0 - running_pct), 1)

        columns.append(TableColumn(field=f"col_{c_idx + 1}", title=title, align=align, width=pct))

    # Body-Zeilen & verbundene Zellen (_tc-Identität)
    rows_out: list[dict[str, str]] = []
    merges: list[TableMerge] = []
    seen_tcs: set[Any] = set()

    # Vorab Grid der _tc-Elemente für Body-Zeilen aufbauen
    tc_grid: list[list[Any]] = []
    for r_obj in body_rows_raw:
        row_tcs: list[Any] = []
        for c_idx in range(col_count):
            cell = r_obj.cells[c_idx] if c_idx < len(r_obj.cells) else None
            row_tcs.append(cell._tc if cell is not None else None)
        tc_grid.append(row_tcs)

    body_count = len(body_rows_raw)
    for r_idx, r_obj in enumerate(body_rows_raw):
        row_dict: dict[str, str] = {}
        for c_idx in range(col_count):
            field_name = f"col_{c_idx + 1}"
            cell = r_obj.cells[c_idx] if c_idx < len(r_obj.cells) else None
            if cell is None:
                row_dict[field_name] = ""
                continue

            tc_el = tc_grid[r_idx][c_idx]
            if tc_el is not None and tc_el in seen_tcs:
                # Überdeckte Zelle eines Merge-Bereichs
                row_dict[field_name] = ""
                continue

            if tc_el is not None:
                seen_tcs.add(tc_el)
                # Colspan bestimmen
                cspan = 1
                while c_idx + cspan < col_count and tc_grid[r_idx][c_idx + cspan] == tc_el:
                    cspan += 1
                # Rowspan bestimmen
                rspan = 1
                while r_idx + rspan < body_count and tc_grid[r_idx + rspan][c_idx] == tc_el:
                    rspan += 1
                if rspan > 1 or cspan > 1:
                    merges.append(TableMerge(row=r_idx, col=c_idx, rowspan=rspan, colspan=cspan))

            cell_html_parts: list[str] = []
            for p in cell.paragraphs:
                p_html = _paragraph_inline_html(p)
                if p_html:
                    cell_html_parts.append(p_html)
            raw_cell_html = "<br>".join(cell_html_parts)
            row_dict[field_name] = sanitize_richtext_html(raw_cell_html) if raw_cell_html else ""

        rows_out.append(row_dict)

    return TableBlock(
        title="",
        subtitle="",
        source="",
        show_header=True,
        columns=columns,
        rows=rows_out,
        merges=merges,
    ).model_dump()


def import_docx_bytes(
    data: bytes,
    filename: str = "import.docx",
    template_id: str = DEFAULT_IMPORT_TEMPLATE_ID,
    article_id: Optional[str] = None,
    asset_saver: Optional[AssetSaver] = None,
) -> ImportResult:
    """Importiert eine Word-Datei (.docx) in ein neues ArticleDocument."""
    _validate_docx_zip_safety(data, filename)
    try:
        word_doc = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ValueError(f"Die Word-Datei '{filename}' konnte nicht gelesen werden: {exc}") from exc

    target_article_id = article_id or str(uuid.uuid4())
    metadata = _empty_metadata()

    # Optionale Dokument-Properties übernehmen, falls im File vorhanden
    try:
        props = word_doc.core_properties
        if props.title and str(props.title).strip():
            metadata.title = str(props.title).strip()
        if props.author and str(props.author).strip():
            author_name = str(props.author).strip()
            if author_name.lower() != "python-docx":
                metadata.authors = [AuthorItem(name=author_name, role="")]
    except Exception:
        pass

    blocks: list[dict[str, Any]] = []
    warnings: list[str] = []
    stats = {"headings": 0, "paragraphs": 0, "figures": 0, "tables": 0, "skipped_images": 0}
    image_state: dict[str, Any] = {"seen_hashes": {}, "count": 0, "total_bytes": 0}

    pending_list_kind: Optional[str] = None
    pending_list_items: list[str] = []

    def _flush_list() -> None:
        nonlocal pending_list_kind, pending_list_items
        if not pending_list_items:
            pending_list_kind = None
            return
        tag = "ol" if pending_list_kind == "ol" else "ul"
        raw_html = f"<{tag}>{''.join(f'<li>{item}</li>' for item in pending_list_items)}</{tag}>"
        clean_html = sanitize_richtext_html(raw_html)
        if clean_html:
            blocks.append(RichTextBlock(html=clean_html).model_dump())
            stats["paragraphs"] += 1
        pending_list_kind = None
        pending_list_items = []

    numbering_cache = _build_numbering_format_cache(word_doc)
    for child in _iter_docx_body_elements(word_doc.element.body):
        if isinstance(child, CT_P):
            p = Paragraph(child, word_doc)
            style_name = ((p.style.name if p.style else "") or "").strip().lower()
            plain_text = _paragraph_plain_text(p)

            # Eingebettete Bilder im Absatz extrahieren
            extracted_figures = _extract_paragraph_images(
                p,
                target_article_id,
                asset_saver,
                warnings,
                stats,
                image_state=image_state,
            )

            # Dokument-Titel / Untertitel aus Word-Formatvorlagen übernehmen, falls noch leer
            if style_name in ("title", "titel") and plain_text and not metadata.title:
                metadata.title = plain_text
                if extracted_figures:
                    _flush_list()
                    blocks.extend(extracted_figures)
                continue

            if style_name in ("subtitle", "untertitel") and plain_text and not metadata.subtitle:
                metadata.subtitle = plain_text
                if extracted_figures:
                    _flush_list()
                    blocks.extend(extracted_figures)
                continue

            # Überschrift (Heading 1..3 / Überschrift 1..3)
            heading_lvl = _detect_heading_level(p)
            if heading_lvl is not None and plain_text:
                _flush_list()
                blocks.append(HeadingBlock(level=heading_lvl, text=plain_text).model_dump())
                stats["headings"] += 1
                if extracted_figures:
                    blocks.extend(extracted_figures)
                continue

            # Listenabsatz
            list_kind = _detect_list_kind(p, numbering_cache=numbering_cache)
            inline_html = _paragraph_inline_html(p)
            if list_kind is not None and inline_html:
                if pending_list_kind is not None and pending_list_kind != list_kind:
                    _flush_list()
                pending_list_kind = list_kind
                pending_list_items.append(inline_html)
                if extracted_figures:
                    _flush_list()
                    blocks.extend(extracted_figures)
                continue

            # Normaler Absatz
            _flush_list()
            if inline_html:
                clean_html = sanitize_richtext_html(f"<p>{inline_html}</p>")
                if clean_html:
                    blocks.append(RichTextBlock(html=clean_html).model_dump())
                    stats["paragraphs"] += 1

            if extracted_figures:
                blocks.extend(extracted_figures)

        elif isinstance(child, CT_Tbl):
            _flush_list()
            try:
                tbl = Table(child, word_doc)
                tbl_block = _convert_docx_table(tbl)
                if tbl_block is not None:
                    blocks.append(tbl_block)
                    stats["tables"] += 1
            except Exception as exc:
                warnings.append(f"Eine komplexe Word-Tabelle konnte nicht vollständig importiert werden ({exc}).")

    _flush_list()

    if not blocks:
        warnings.append(f"Die Word-Datei '{filename}' enthielt keine importierbaren Inhaltsblöcke.")

    doc_model = ArticleDocument(
        id=target_article_id,
        template_id=template_id,
        status="draft",
        metadata=metadata,
        blocks=blocks,
    )
    return ImportResult(document=doc_model, warnings=warnings, stats=stats)


def import_pdf_bytes(
    data: bytes,
    filename: str = "import.pdf",
    template_id: str = DEFAULT_IMPORT_TEMPLATE_ID,
    article_id: Optional[str] = None,
    *,
    columns: bool = True,
    clean: bool = True,
) -> ImportResult:
    """Importiert eine PDF-Datei (.pdf) spaltenweise und mit Zahlenfilter in ein neues ArticleDocument."""
    pdf_res = extract_pdf_bytes(data, filename=filename, columns=columns, clean=clean)

    metadata = _empty_metadata()
    if pdf_res.doc_title:
        metadata.title = pdf_res.doc_title

    blocks: list[dict[str, Any]] = []
    warnings: list[str] = list(pdf_res.warnings)
    stats = {"headings": 0, "paragraphs": 0, "figures": 0, "tables": 0, "skipped_images": 0}

    active_box_key: Optional[tuple[int, int]] = None
    pending_list_items: list[str] = []

    def _flush_list() -> None:
        nonlocal pending_list_items
        if not pending_list_items:
            return
        items_html = "".join(f"<li>{html.escape(item)}</li>" for item in pending_list_items)
        clean_html = sanitize_richtext_html(f"<ul>{items_html}</ul>")
        if clean_html:
            blocks.append(RichTextBlock(html=clean_html).model_dump())
            stats["paragraphs"] += 1
        pending_list_items = []

    def _close_box() -> None:
        nonlocal active_box_key
        _flush_list()
        if active_box_key is not None:
            blocks.append(BoxEndBlock().model_dump())
            active_box_key = None

    for page_idx, page_blocks in enumerate(pdf_res.pages):
        for blk in page_blocks:
            text = (blk.get("text") or "").strip()
            if not text:
                continue

            box_id = int(blk.get("box") or 0)
            target_box_key = (page_idx, box_id) if box_id > 0 else None

            if target_box_key != active_box_key:
                _close_box()
                if target_box_key is not None:
                    blocks.append(BoxStartBlock().model_dump())
                    active_box_key = target_box_key

            typ = blk.get("typ") or "Text"
            if typ == "Titel":
                _flush_list()
                if not metadata.title:
                    metadata.title = text
                blocks.append(HeadingBlock(level=2, text=text).model_dump())
                stats["headings"] += 1
                continue

            m_ul = _TXT_UL_RE.match(text)
            if m_ul:
                pending_list_items.append(m_ul.group(1).strip())
                continue

            _flush_list()
            clean_html = sanitize_richtext_html(f"<p>{html.escape(text)}</p>")
            if clean_html:
                blocks.append(RichTextBlock(html=clean_html).model_dump())
                stats["paragraphs"] += 1

    _close_box()

    if not blocks:
        warnings.append(
            f"Die PDF-Datei '{filename}' enthielt keinen extrahierbaren Text (ggf. Scan ohne Textebene)."
        )

    doc_model = ArticleDocument(
        id=article_id or str(uuid.uuid4()),
        template_id=template_id,
        status="draft",
        metadata=metadata,
        blocks=blocks,
    )
    return ImportResult(document=doc_model, warnings=warnings, stats=stats)


def import_document_bytes(
    data: bytes,
    filename: str,
    template_id: str = DEFAULT_IMPORT_TEMPLATE_ID,
    article_id: Optional[str] = None,
    asset_saver: Optional[AssetSaver] = None,
) -> ImportResult:
    """Einstiegspunkt für den Dokumentenimport anhand der Dateiendung (.docx, .txt oder .pdf)."""
    ext = Path(filename or "").suffix.lower()
    if ext == ".docx":
        return import_docx_bytes(
            data=data,
            filename=filename,
            template_id=template_id,
            article_id=article_id,
            asset_saver=asset_saver,
        )
    if ext == ".txt":
        return import_txt_bytes(
            data=data,
            filename=filename,
            template_id=template_id,
            article_id=article_id,
        )
    if ext == ".pdf":
        return import_pdf_bytes(
            data=data,
            filename=filename,
            template_id=template_id,
            article_id=article_id,
        )
    raise ValueError(f"Nicht unterstütztes Dateiformat '{ext or 'unbekannt'}'. Erlaubt sind .docx, .txt und .pdf.")
