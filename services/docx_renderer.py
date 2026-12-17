"""
Microsoft Word (.docx) Export Generator im LUKB Corporate Design.
Ausgelagert aus services/renderer.py für klare Trennung von Typst/Web vs. DOCX.
"""

from __future__ import annotations

import hashlib
import html
import io
import logging
import re
from collections import OrderedDict
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import threading
from typing import Any

import docx
import typst
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from docx.shared import Inches, Pt, RGBColor

from schemas.article import ArticleDocument
from services.html_to_typst import sanitize_richtext_html

logger = logging.getLogger("lukb_cms.docx_renderer")

_SVG_PNG_CACHE: OrderedDict[str, bytes] = OrderedDict()
_SVG_PNG_CACHE_LOCK = threading.Lock()
_SVG_PNG_CACHE_MAX_SIZE = 128
_LOGO_PNG_CACHE: bytes | None = None
_LOGO_PNG_CACHE_LOCK = threading.Lock()


def _set_docx_cell_background(cell: Any, fill_hex: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))


def _set_docx_cell_margins(
    cell: Any,
    top: int = 120,
    bottom: int = 120,
    left: int = 150,
    right: int = 150,
) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>'
        f'<w:top w:w="{top}" w:type="dxa"/>'
        f'<w:bottom w:w="{bottom}" w:type="dxa"/>'
        f'<w:left w:w="{left}" w:type="dxa"/>'
        f'<w:right w:w="{right}" w:type="dxa"/>'
        f"</w:tcMar>"
    )
    tcPr.append(tcMar)


def _svg_to_png_bytes(svg_markup: str, ppi: float = 144.0) -> bytes | None:
    """Konvertiert SVG-Vektorgrafiken via temporäre Typst-Kompilierung in druckscharfe PNGs für Word (mit LRU-Cache)."""
    if not svg_markup or not svg_markup.strip():
        return None
    cache_key = f"{ppi}:{hashlib.sha256(svg_markup.encode('utf-8')).hexdigest()}"
    with _SVG_PNG_CACHE_LOCK:
        cached = _SVG_PNG_CACHE.get(cache_key)
        if cached is not None:
            _SVG_PNG_CACHE.move_to_end(cache_key)
            return cached
    from services.renderer import _get_font_paths

    try:
        with tempfile.TemporaryDirectory(prefix="lukb_svg2png_") as td:
            tdp = Path(td)
            svg_path = tdp / "chart.svg"
            svg_path.write_text(svg_markup, encoding="utf-8")
            typ_path = tdp / "render.typ"
            typ_path.write_text(
                '#set page(width: auto, height: auto, margin: 0pt)\n#image("chart.svg")',
                encoding="utf-8",
            )
            png_bytes = typst.compile(
                typ_path,
                format="png",
                ppi=ppi,
                font_paths=_get_font_paths(),
            )
            if isinstance(png_bytes, list):
                png_bytes = png_bytes[0]
            if png_bytes:
                with _SVG_PNG_CACHE_LOCK:
                    _SVG_PNG_CACHE[cache_key] = png_bytes
                    _SVG_PNG_CACHE.move_to_end(cache_key)
                    while len(_SVG_PNG_CACHE) > _SVG_PNG_CACHE_MAX_SIZE:
                        _SVG_PNG_CACHE.popitem(last=False)
            return png_bytes
    except Exception as exc:
        logger.warning("SVG-zu-PNG-Konvertierung für DOCX fehlgeschlagen: %s", exc)
        return None


class _DocxRichTextParser(HTMLParser):
    """Zustandsbasierter HTMLParser für Block- und Inline-RichText in python-docx."""

    def __init__(
        self,
        container: Any,
        *,
        target_paragraph: Any = None,
        footnote_collector: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.container = container
        self.target_paragraph = target_paragraph
        self.current_paragraph = target_paragraph
        self.footnote_collector = footnote_collector
        self.bold_depth = 0
        self.italic_depth = 0
        self.underline_depth = 0
        self.sub_depth = 0
        self.sup_depth = 0
        self.in_footnote = False
        self.current_footnote_parts: list[str] = []
        self.list_stack: list[str] = []
        self.link_stack: list[str] = []
        self.tooltip_stack: list[str | None] = []

    def _ensure_paragraph(self, *, style: str | None = None, space_after: int = 6) -> Any:
        if self.target_paragraph is not None:
            return self.target_paragraph
        if self.current_paragraph is None:
            p = self.container.add_paragraph(style=style) if style else self.container.add_paragraph()
            p.paragraph_format.space_after = Pt(space_after)
            p.paragraph_format.line_spacing = 1.15
            self.current_paragraph = p
        return self.current_paragraph

    def _close_paragraph(self) -> None:
        if self.target_paragraph is None:
            self.current_paragraph = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("ul", "ol"):
            self._close_paragraph()
            self.list_stack.append(t)
        elif t == "li":
            if self.target_paragraph is None:
                self._close_paragraph()
                list_kind = self.list_stack[-1] if self.list_stack else "ul"
                style_name = "List Number" if list_kind == "ol" else "List Bullet"
                try:
                    p = self.container.add_paragraph(style=style_name)
                except Exception:
                    p = self.container.add_paragraph(style="List Bullet")
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.15
                self.current_paragraph = p
        elif t in ("p", "div"):
            if self.target_paragraph is not None and len(self.target_paragraph.runs) > 0:
                self.target_paragraph.add_run().add_break()
            else:
                self._close_paragraph()
                self._ensure_paragraph(space_after=6)
        elif t in ("b", "strong"):
            self.bold_depth += 1
        elif t in ("i", "em"):
            self.italic_depth += 1
        elif t == "u":
            self.underline_depth += 1
        elif t == "sub":
            self.sub_depth += 1
        elif t == "sup":
            self.sup_depth += 1
        elif t == "br":
            if not self.in_footnote:
                p = self._ensure_paragraph()
                p.add_run().add_break()
        elif t == "a":
            href = ""
            for k, v in attrs:
                if k.lower() == "href" and v:
                    href = v.strip()
            self.link_stack.append(href)
        elif t == "span":
            tip = ""
            for k, v in attrs:
                if k.lower() in ("data-tooltip", "title") and v:
                    tip = v.strip()
            self.tooltip_stack.append(tip if tip else None)
        elif t == "footnote":
            self.in_footnote = True
            self.current_footnote_parts = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("ul", "ol"):
            self._close_paragraph()
            if self.list_stack:
                self.list_stack.pop()
        elif t in ("li", "p", "div"):
            self._close_paragraph()
        elif t in ("b", "strong"):
            self.bold_depth = max(0, self.bold_depth - 1)
        elif t in ("i", "em"):
            self.italic_depth = max(0, self.italic_depth - 1)
        elif t == "u":
            self.underline_depth = max(0, self.underline_depth - 1)
        elif t == "sub":
            self.sub_depth = max(0, self.sub_depth - 1)
        elif t == "sup":
            self.sup_depth = max(0, self.sup_depth - 1)
        elif t == "a":
            href = self.link_stack.pop() if self.link_stack else ""
            if href and not self.in_footnote:
                p = self._ensure_paragraph()
                r = p.add_run(" ↗")
                r.font.size = Pt(8.5)
                r.font.color.rgb = RGBColor(0x00, 0x5A, 0x9C)
        elif t == "span":
            if self.tooltip_stack:
                self.tooltip_stack.pop()
        elif t == "footnote":
            self.in_footnote = False
            fn_text = "".join(self.current_footnote_parts).strip()
            self.current_footnote_parts = []
            p = self._ensure_paragraph()
            if self.footnote_collector is not None:
                fn_num = len(self.footnote_collector) + 1
                self.footnote_collector.append({"num": str(fn_num), "text": fn_text})
                r = p.add_run(f"[{fn_num}]")
                r.font.superscript = True
                r.font.bold = True
                r.font.size = Pt(8.5)
                r.font.color.rgb = RGBColor(0x00, 0x9F, 0xE3)
            elif fn_text:
                r = p.add_run(f" [{fn_text}]")
                r.font.size = Pt(8.0)
                r.font.color.rgb = RGBColor(0x00, 0x9F, 0xE3)

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self.in_footnote:
            self.current_footnote_parts.append(data)
            return
        if self.current_paragraph is None and not data.strip():
            return
        p = self._ensure_paragraph()
        run = p.add_run(data)
        run.bold = self.bold_depth > 0
        run.italic = self.italic_depth > 0
        run.underline = self.underline_depth > 0
        if self.sub_depth > 0:
            run.font.subscript = True
        if self.sup_depth > 0:
            run.font.superscript = True
        if self.link_stack and self.link_stack[-1]:
            run.font.color.rgb = RGBColor(0x00, 0x28, 0x55)


def _add_html_runs_to_paragraph(
    paragraph: Any,
    html_fragment: str,
    footnote_collector: list[dict[str, str]] | None = None,
    already_sanitized: bool = False,
) -> None:
    if not html_fragment:
        return
    parser = _DocxRichTextParser(None, target_paragraph=paragraph, footnote_collector=footnote_collector)
    try:
        frag = html_fragment if already_sanitized else sanitize_richtext_html(html_fragment)
        parser.feed(frag)
        parser.close()
    except Exception as exc:
        logger.warning("HTML-Run-Parsing im DOCX-Export fehlgeschlagen, Fallback auf Klartext: %s", exc)
        plain = re.sub(r"<[^>]+>", " ", html_fragment).strip()
        paragraph.add_run(html.unescape(plain))


def _render_richtext_into_docx(
    doc_or_cell: Any,
    html_content: str,
    footnote_collector: list[dict[str, str]] | None = None,
) -> None:
    sanitized = sanitize_richtext_html(html_content)
    if not sanitized:
        return
    parser = _DocxRichTextParser(doc_or_cell, target_paragraph=None, footnote_collector=footnote_collector)
    try:
        parser.feed(sanitized)
        parser.close()
    except Exception as exc:
        logger.warning("RichText-Parsing im DOCX-Export fehlgeschlagen, Fallback auf Klartext: %s", exc)
        plain = re.sub(r"<[^>]+>", " ", sanitized).strip()
        p = doc_or_cell.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        p.add_run(html.unescape(plain))


def _get_cached_logo_png_bytes() -> bytes | None:
    """Rendert das statische LUKB-Logo einmalig als PNG für den Word-Export und cached es im Speicher."""
    global _LOGO_PNG_CACHE
    from services.renderer import LUKB_LOGO_SVG_PATH

    with _LOGO_PNG_CACHE_LOCK:
        if _LOGO_PNG_CACHE is None and LUKB_LOGO_SVG_PATH.exists():
            _LOGO_PNG_CACHE = _svg_to_png_bytes(
                LUKB_LOGO_SVG_PATH.read_text(encoding="utf-8"), ppi=200.0
            )
        return _LOGO_PNG_CACHE


def render_docx_bytes(doc_model: ArticleDocument) -> bytes:
    """
    Exportiert ein ArticleDocument als druckreifes, sauber formatiertes Microsoft Word Dokument (.docx)
    im offiziellen LUKB Corporate Design (inkl. Tabellen, Callout-Boxen, Vektor-Charts als PNG, Metadaten).
    """
    from services.kpi_icons import get_kpi_tone_palette, render_kpi_icon_svg
    from services.renderer import (
        _fetch_doc_asset_records,
        _group_blocks_into_render_items,
        _prepare_common_article_payload,
        _resolve_glossary_items,
        format_publication_date,
        render_block_chart_svg,
    )

    doc = docx.Document()

    # DIN A4 Seitenränder (oben 2.5cm, unten 2.5cm, links 2.2cm, rechts 2.2cm)
    section = doc.sections[0]
    section.top_margin = Inches(0.98)
    section.bottom_margin = Inches(0.98)
    section.left_margin = Inches(0.86)
    section.right_margin = Inches(0.86)

    # Standard-Schriftart: Calibri / Arial
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10)
    style.font.color.rgb = RGBColor(0x1A, 0x24, 0x33)

    meta = doc_model.metadata

    # 1. Kopfbereich: LUKB Logo & Kategorie
    logo_png = _get_cached_logo_png_bytes()
    if logo_png:
        doc.add_picture(io.BytesIO(logo_png), width=Inches(1.8))

    cat_date_p = doc.add_paragraph()
    cat_date_p.paragraph_format.space_before = Pt(8)
    cat_date_p.paragraph_format.space_after = Pt(2)
    cat_parts = []
    if meta.category:
        cat_parts.append(meta.category.upper())
    formatted_date = format_publication_date(meta.publication_date)
    if formatted_date:
        cat_parts.append(formatted_date)
    elif meta.publication_date:
        cat_parts.append(meta.publication_date)
    if not cat_parts:
        cat_parts.append("LUKB INVESTMENT OFFICE NEWS")
    r_cat = cat_date_p.add_run(" · ".join(cat_parts))
    r_cat.bold = True
    r_cat.font.size = Pt(9.5)
    r_cat.font.color.rgb = RGBColor(0x00, 0x9F, 0xE3)

    # 2. Titel & Untertitel
    title_p = doc.add_paragraph()
    title_p.paragraph_format.space_before = Pt(4)
    title_p.paragraph_format.space_after = Pt(2)
    title_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    title_lines = (meta.title or "Publikation").replace("\r\n", "\n").split("\n")
    for idx, line in enumerate(title_lines):
        if idx > 0:
            title_p.add_run().add_break()
        r_t = title_p.add_run(line)
        r_t.bold = True
        r_t.font.size = Pt(22)
        r_t.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

    if meta.subtitle:
        sub_p = doc.add_paragraph()
        sub_p.paragraph_format.space_before = Pt(0)
        sub_p.paragraph_format.space_after = Pt(8)
        sub_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r_s = sub_p.add_run(meta.subtitle)
        r_s.font.size = Pt(11.5)
        r_s.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)

    # 3. Lead-Absatz
    if meta.lead:
        lead_p = doc.add_paragraph()
        lead_p.paragraph_format.space_before = Pt(6)
        lead_p.paragraph_format.space_after = Pt(8)
        lead_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r_l = lead_p.add_run(meta.lead)
        r_l.bold = True
        r_l.font.size = Pt(10.5)
        r_l.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

    # 4. Autorenzeile
    if meta.authors:
        auth_p = doc.add_paragraph()
        auth_p.paragraph_format.space_before = Pt(0)
        auth_p.paragraph_format.space_after = Pt(6)
        r_albl = auth_p.add_run("Verfasst von: ")
        r_albl.font.size = Pt(8.5)
        r_albl.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)
        for idx, a in enumerate(meta.authors):
            if idx > 0:
                auth_p.add_run(" · ")
            r_aname = auth_p.add_run(a.name)
            r_aname.bold = True
            r_aname.font.size = Pt(8.5)
            if a.role:
                r_arole = auth_p.add_run(f" ({a.role})")
                r_arole.font.size = Pt(8.5)
                r_arole.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)

    # Schlagwörter / Tags
    if meta.tags:
        tags_p = doc.add_paragraph()
        tags_p.paragraph_format.space_before = Pt(2)
        tags_p.paragraph_format.space_after = Pt(10)
        rtlbl = tags_p.add_run("Schlagwörter: ")
        rtlbl.font.size = Pt(8.5)
        rtlbl.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)
        rtlbl.bold = True
        for t_idx, tag in enumerate(meta.tags):
            if t_idx > 0:
                tags_p.add_run("  •  ")
            rtag = tags_p.add_run(tag)
            rtag.font.size = Pt(8.5)
            rtag.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

    # 5. Inhaltsblöcke rendern
    common_payload = _prepare_common_article_payload(doc_model)
    raw_common_blocks = common_payload.get("blocks", [])
    docx_asset_records = _fetch_doc_asset_records(raw_common_blocks, article_id=doc_model.id)
    grouped_blocks = _group_blocks_into_render_items(raw_common_blocks)
    docx_inline_footnotes: list[dict[str, str]] = []
    docx_has_footnotes_block = False

    def _render_block(container: Any, blk: dict[str, Any], in_box: bool = False) -> None:
        nonlocal docx_has_footnotes_block
        btype = blk.get("type")
        if btype == "heading":
            lvl = int(blk.get("level") or 1)
            p = container.add_paragraph()
            p.paragraph_format.space_before = Pt(14 if lvl == 1 else (10 if lvl == 2 else 8))
            p.paragraph_format.space_after = Pt(3)
            r = p.add_run(blk.get("text", ""))
            r.bold = True
            if lvl == 1:
                r.font.size = Pt(13)
                r.font.color.rgb = RGBColor(0x00, 0x28, 0x55)
            elif lvl == 2:
                r.font.size = Pt(11.5)
                r.font.color.rgb = RGBColor(0x00, 0x5A, 0x9C)
            else:
                r.font.size = Pt(10.5)
                r.font.color.rgb = RGBColor(0x1A, 0x24, 0x33)

        elif btype == "richtext":
            _render_richtext_into_docx(container, blk.get("html", ""), footnote_collector=docx_inline_footnotes)

        elif btype == "callout":
            tbl = container.add_table(rows=1, cols=1)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            cell = tbl.rows[0].cells[0]
            _set_docx_cell_background(cell, "E4F4FE")
            _set_docx_cell_margins(cell, top=140, bottom=140, left=180, right=180)
            tcPr = cell._tc.get_or_add_tcPr()
            tcBorders = parse_xml(
                f'<w:tcBorders {nsdecls("w")}>'
                f'<w:top w:val="single" w:sz="4" w:space="0" w:color="D6DEE8"/>'
                f'<w:left w:val="single" w:sz="24" w:space="0" w:color="009FE3"/>'
                f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="D6DEE8"/>'
                f'<w:right w:val="single" w:sz="4" w:space="0" w:color="D6DEE8"/>'
                f"</w:tcBorders>"
            )
            tcPr.append(tcBorders)
            c_title = blk.get("title", "").strip()
            if c_title:
                cp = cell.paragraphs[0]
                cp.paragraph_format.space_after = Pt(4)
                cr = cp.add_run(c_title)
                cr.bold = True
                cr.font.size = Pt(10)
                cr.font.color.rgb = RGBColor(0x00, 0x28, 0x55)
            _render_richtext_into_docx(cell, blk.get("html", ""), footnote_collector=docx_inline_footnotes)
            container.add_paragraph().paragraph_format.space_after = Pt(4)

        elif btype in ("figure", "map", "db_chart", "custom_chart"):
            g_title = blk.get("title", "").strip()
            if g_title:
                pt = container.add_paragraph()
                pt.paragraph_format.space_before = Pt(12)
                pt.paragraph_format.space_after = Pt(2)
                r = pt.add_run(g_title)
                r.bold = True
                r.font.size = Pt(10.5)
                r.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

            g_sub = blk.get("subtitle", "").strip()
            if g_sub:
                ps = container.add_paragraph()
                ps.paragraph_format.space_before = Pt(0)
                ps.paragraph_format.space_after = Pt(6)
                r = ps.add_run(g_sub)
                r.font.size = Pt(8.5)
                r.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)

            img_bytes = None
            if btype in ("db_chart", "custom_chart"):
                svg_code = render_block_chart_svg(
                    blk,
                    embed_fonts=False,
                    max_date=doc_model.metadata.publication_date,
                )
                img_bytes = _svg_to_png_bytes(svg_code, ppi=144.0)
            else:
                asset_id = blk.get("asset_id", "")
                if asset_id:
                    rec = docx_asset_records.get(asset_id)
                    if rec and rec.get("data"):
                        data = rec["data"]
                        mime = rec.get("mime_type", "")
                        if "svg" in mime.lower() or rec.get("filename", "").lower().endswith(".svg"):
                            img_bytes = _svg_to_png_bytes(data.decode("utf-8", errors="ignore"), ppi=144.0)
                        else:
                            img_bytes = data
            src = blk.get("source", "").strip()
            if img_bytes:
                try:
                    p_pic = container.add_paragraph()
                    p_pic.paragraph_format.space_before = Pt(4)
                    p_pic.paragraph_format.space_after = Pt(2)
                    if src:
                        p_pic.paragraph_format.keep_with_next = True
                    r_pic = p_pic.add_run()
                    scale_pct = max(75, min(100, int(blk.get("scale_pct") or 100)))
                    scale_mode = blk.get("scale_mode") or "proportional"
                    if btype == "figure" and scale_mode == "original":
                        pic = r_pic.add_picture(io.BytesIO(img_bytes))
                        max_w = Inches(6.0)
                        if pic.width > max_w:
                            ratio = max_w / pic.width
                            pic.width = max_w
                            pic.height = int(pic.height * ratio)
                    elif btype == "figure" and scale_pct < 100 and scale_mode == "squeeze_y":
                        pic = r_pic.add_picture(io.BytesIO(img_bytes), width=Inches(6.0))
                        pic.height = int(pic.height * (scale_pct / 100.0))
                    elif btype == "figure" and scale_pct < 100:
                        r_pic.add_picture(io.BytesIO(img_bytes), width=Inches(6.0 * (scale_pct / 100.0)))
                    else:
                        r_pic.add_picture(io.BytesIO(img_bytes), width=Inches(6.0))
                except Exception as exc:
                    logger.warning("Bildeinbettung in DOCX fehlgeschlagen (%s): %s", btype, exc)

            if src:
                psrc = container.add_paragraph()
                psrc.paragraph_format.space_before = Pt(3)
                psrc.paragraph_format.space_after = Pt(8)
                r = psrc.add_run(src)
                r.font.size = Pt(8.0)
                r.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)
                r.italic = True

        elif btype == "table":
            tbl_design = blk.get("table_design", "lukb_design")
            is_white_design = (tbl_design == "white")
            is_lukb_design = (tbl_design != "standard")
            tbl_container = container
            if in_box and is_white_design:
                white_wrap = container.add_table(rows=1, cols=1)
                white_wrap.alignment = WD_TABLE_ALIGNMENT.CENTER
                white_cell = white_wrap.rows[0].cells[0]
                _set_docx_cell_background(white_cell, "FFFFFF")
                _set_docx_cell_margins(white_cell, top=100, bottom=100, left=140, right=140)
                white_wrap._tbl.tblPr.append(
                    parse_xml(
                        f'<w:tblBorders {nsdecls("w")}>'
                        f'<w:top w:val="none"/>'
                        f'<w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/>'
                        f'<w:insideH w:val="none"/><w:insideV w:val="none"/>'
                        f"</w:tblBorders>"
                    )
                )
                tbl_container = white_cell

            tbl_title = blk.get("title", "").strip()
            if tbl_title:
                pt = tbl_container.add_paragraph()
                pt.paragraph_format.space_before = Pt(4 if (in_box and is_white_design) else 12)
                pt.paragraph_format.space_after = Pt(2)
                r = pt.add_run(tbl_title)
                r.bold = True
                r.font.size = Pt(10.5)
                r.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

            cols = blk.get("columns", [])
            rows = blk.get("rows", [])
            show_header = blk.get("show_header", True)
            raw_font_step = blk.get("font_size_step", 0)
            try:
                font_step = max(-2, min(1, int(raw_font_step or 0)))
            except (TypeError, ValueError):
                font_step = 0
            table_font_pt = 10.0 if font_step == 1 else max(5.0, 8.5 + font_step * 0.7)
            raw_row_step = blk.get("row_spacing_step", 0)
            try:
                row_step = max(-2, min(0, int(raw_row_step or 0)))
            except (TypeError, ValueError):
                row_step = 0
            hdr_pad_y = 45 if row_step == -2 else (85 if row_step == -1 else 130)
            body_pad_y = 25 if row_step == -2 else (55 if row_step == -1 else 90)
            if cols:
                total_rows = len(rows) + (1 if show_header else 0)
                t = tbl_container.add_table(rows=total_rows, cols=len(cols))
                t.alignment = WD_TABLE_ALIGNMENT.CENTER
                t.autofit = False

                fallback_w = 100.0 / max(1, len(cols))
                weights: list[float] = []
                for col in cols:
                    try:
                        w = float(col.get("width") or fallback_w)
                    except (TypeError, ValueError):
                        w = fallback_w
                    weights.append(w if w > 0 else fallback_w)
                total_weight = sum(weights) or 100.0
                total_table_inches = 6.5

                if in_box and not is_lukb_design:
                    t._tbl.tblPr.append(
                        parse_xml(
                            f'<w:tblBorders {nsdecls("w")}>'
                            f'<w:top w:val="single" w:sz="6" w:space="0" w:color="002855"/>'
                            f'<w:left w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
                            f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="002855"/>'
                            f'<w:right w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
                            f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="94A3B8"/>'
                            f'<w:insideV w:val="none"/>'
                            f"</w:tblBorders>"
                        )
                    )
                if show_header:
                    hdr_cells = t.rows[0].cells
                    for c_idx, col in enumerate(cols):
                        col_w = Inches(total_table_inches * (weights[c_idx] / total_weight))
                        t.columns[c_idx].width = col_w
                        cell = hdr_cells[c_idx]
                        cell.width = col_w
                        cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
                        _set_docx_cell_background(
                            cell,
                            ("BCE2FE" if (in_box and not is_white_design) else "FFFFFF") if is_lukb_design else "002855",
                        )
                        _set_docx_cell_margins(cell, top=hdr_pad_y, bottom=hdr_pad_y, left=150, right=150)
                        p = cell.paragraphs[0]
                        c_align = col.get("align")
                        p.alignment = (
                            WD_ALIGN_PARAGRAPH.RIGHT if c_align == "right"
                            else WD_ALIGN_PARAGRAPH.CENTER if c_align == "center"
                            else WD_ALIGN_PARAGRAPH.JUSTIFY if c_align == "justify"
                            else WD_ALIGN_PARAGRAPH.LEFT
                        )
                        run = p.add_run(col.get("title", ""))
                        run.bold = True
                        run.font.color.rgb = RGBColor(0x1A, 0x24, 0x33) if is_lukb_design else RGBColor(0xFF, 0xFF, 0xFF)
                        run.font.size = Pt(table_font_pt)

                src = blk.get("source", "").strip()
                row_offset = 1 if show_header else 0
                for r_idx, row in enumerate(rows):
                    is_total = blk.get("highlight_last_row") and (r_idx == len(rows) - 1)
                    is_last_row = (r_idx == len(rows) - 1)
                    row_cells = t.rows[r_idx + row_offset].cells
                    if is_lukb_design:
                        if in_box and not is_white_design:
                            bg_hex = "E4F4FE" if is_total else "BCE2FE"
                        else:
                            bg_hex = "BCE2FE" if is_total else "FFFFFF"
                    else:
                        if in_box:
                            bg_hex = "9FD3FC" if is_total else ("E4F4FE" if r_idx % 2 == 1 else "BCE2FE")
                        else:
                            bg_hex = "E6EEF7" if is_total else ("F4F7FA" if r_idx % 2 == 1 else "FFFFFF")
                    for c_idx, col in enumerate(cols):
                        col_w = Inches(total_table_inches * (weights[c_idx] / total_weight))
                        if not show_header:
                            t.columns[c_idx].width = col_w
                        cell = row_cells[c_idx]
                        cell.width = col_w
                        cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
                        _set_docx_cell_background(cell, bg_hex)
                        _set_docx_cell_margins(cell, top=body_pad_y, bottom=body_pad_y, left=150, right=150)
                        p = cell.paragraphs[0]
                        c_align = col.get("align")
                        p.alignment = (
                            WD_ALIGN_PARAGRAPH.RIGHT if c_align == "right"
                            else WD_ALIGN_PARAGRAPH.CENTER if c_align == "center"
                            else WD_ALIGN_PARAGRAPH.JUSTIFY if c_align == "justify"
                            else WD_ALIGN_PARAGRAPH.LEFT
                        )
                        if is_last_row and src:
                            p.paragraph_format.keep_with_next = True
                        val = str(row.get(col.get("field", ""), ""))
                        cell_color = (
                            RGBColor(0x1A, 0x24, 0x33) if is_lukb_design
                            else (RGBColor(0x00, 0x28, 0x55) if is_total else RGBColor(0x1A, 0x24, 0x33))
                        )
                        if re.search(r"</?(?:b|strong|i|em|u|sub|sup|a|br|p|div|span)\b", val, re.IGNORECASE):
                            norm_val = val.replace("\r\n", "\n").replace("\n", "<br>")
                            norm_val = re.sub(r"</(?:p|div)>\s*<(?:p|div)\b[^>]*>", "<br>", norm_val, flags=re.IGNORECASE)
                            norm_val = re.sub(r"</?(?:p|div)\b[^>]*>", "", norm_val, flags=re.IGNORECASE)
                            _add_html_runs_to_paragraph(p, norm_val, footnote_collector=docx_inline_footnotes)
                            for run in p.runs:
                                run.font.size = Pt(table_font_pt)
                                if is_total:
                                    run.bold = True
                                if run.font.color.rgb is None:
                                    run.font.color.rgb = cell_color
                        else:
                            run = p.add_run(val)
                            run.bold = is_total
                            run.font.color.rgb = cell_color
                            run.font.size = Pt(table_font_pt)

                for m in blk.get("merges") or []:
                    try:
                        r0 = int(m.get("row", 0))
                        c0 = int(m.get("col", 0))
                        rspan = int(m.get("rowspan", 1))
                        cspan = int(m.get("colspan", 1))
                    except (TypeError, ValueError):
                        continue
                    if r0 < 0 or c0 < 0 or r0 >= len(rows) or c0 >= len(cols):
                        continue
                    r1 = min(len(rows) - 1, r0 + max(1, rspan) - 1)
                    c1 = min(len(cols) - 1, c0 + max(1, cspan) - 1)
                    if r1 == r0 and c1 == c0:
                        continue
                    for rr in range(r0, r1 + 1):
                        for cc in range(c0, c1 + 1):
                            if rr != r0 or cc != c0:
                                t.cell(rr + row_offset, cc).text = ""
                    t.cell(r0 + row_offset, c0).merge(t.cell(r1 + row_offset, c1))

            if src:
                psrc = tbl_container.add_paragraph()
                psrc.paragraph_format.space_before = Pt(3)
                psrc.paragraph_format.space_after = Pt(8)
                r = psrc.add_run(src)
                r.font.size = Pt(8.0)
                r.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)
                r.italic = True

        elif btype == "media_text":
            mt_title = blk.get("title", "").strip()
            if mt_title:
                pt = container.add_paragraph()
                pt.paragraph_format.space_before = Pt(10)
                pt.paragraph_format.space_after = Pt(4)
                r = pt.add_run(mt_title)
                r.bold = True
                r.font.size = Pt(10.5)
                r.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

            media = blk.get("media") if isinstance(blk.get("media"), dict) else {}
            mtype = blk.get("media_type") or media.get("type") or "figure"
            media_copy = dict(media)
            media_copy["type"] = mtype
            pos = blk.get("media_position", "auto")
            aside_html = (blk.get("aside_html") or "").strip()
            style_preset = blk.get("style_preset", "plain")

            def _render_mt_media(target_container: Any, img_width_in: float) -> None:
                if mtype == "table":
                    _render_block(target_container, media_copy)
                else:
                    img_bytes = None
                    if mtype in ("db_chart", "custom_chart"):
                        svg_code = render_block_chart_svg(
                            media_copy,
                            embed_fonts=False,
                            max_date=doc_model.metadata.publication_date,
                        )
                        img_bytes = _svg_to_png_bytes(svg_code, ppi=144.0)
                    else:
                        aid = media_copy.get("asset_id", "")
                        if aid:
                            rec = docx_asset_records.get(aid)
                            if rec and rec.get("data"):
                                data = rec["data"]
                                mime = rec.get("mime_type", "")
                                if "svg" in mime.lower() or rec.get("filename", "").lower().endswith(".svg"):
                                    img_bytes = _svg_to_png_bytes(data.decode("utf-8", errors="ignore"), ppi=144.0)
                                else:
                                    img_bytes = data
                    if img_bytes:
                        try:
                            p_pic = target_container.add_paragraph()
                            p_pic.paragraph_format.space_before = Pt(2)
                            p_pic.paragraph_format.space_after = Pt(2)
                            p_pic.add_run().add_picture(io.BytesIO(img_bytes), width=Inches(img_width_in))
                        except Exception as exc:
                            logger.warning("Media-Text-Bildeinbettung in DOCX fehlgeschlagen (%s): %s", mtype, exc)

            if pos in ("top", "bottom"):
                if pos == "top":
                    _render_mt_media(container, 5.8)
                    _render_richtext_into_docx(container, blk.get("html", ""), footnote_collector=docx_inline_footnotes)
                else:
                    _render_richtext_into_docx(container, blk.get("html", ""), footnote_collector=docx_inline_footnotes)
                    _render_mt_media(container, 5.8)
                if aside_html:
                    _render_richtext_into_docx(container, aside_html, footnote_collector=docx_inline_footnotes)
            else:
                num_cols = 3 if aside_html else 2
                tbl = container.add_table(rows=1, cols=num_cols)
                tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                tbl.autofit = False
                total_w = 6.5
                m_pct = float(blk.get("media_width_pct") or 30) / 100.0
                a_pct = float(blk.get("aside_width_pct") or 26) / 100.0 if aside_html else 0.0
                t_pct = max(0.2, 1.0 - m_pct - a_pct)
                if pos == "right":
                    col_specs = [("text", t_pct), ("media", m_pct)]
                else:
                    col_specs = [("media", m_pct), ("text", t_pct)]
                if aside_html:
                    col_specs.append(("aside", a_pct))

                bg_hex = None
                if style_preset == "zebra" and (blk.get("_zebra_index", 0) % 2 == 0):
                    bg_hex = "F4F7FA"
                elif style_preset == "card":
                    bg_hex = "FFFFFF"

                for c_idx, (kind, pct) in enumerate(col_specs):
                    cw = Inches(total_w * pct)
                    tbl.columns[c_idx].width = cw
                    cell = tbl.rows[0].cells[c_idx]
                    cell.width = cw
                    cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
                    if bg_hex:
                        _set_docx_cell_background(cell, bg_hex)
                    _set_docx_cell_margins(cell, top=110, bottom=110, left=120, right=120)
                    tcPr = cell._tc.get_or_add_tcPr()
                    border_col = "D6DEE8" if style_preset == "card" else "FFFFFF"
                    border_val = "single" if style_preset == "card" else "none"
                    tcPr.append(
                        parse_xml(
                            f'<w:tcBorders {nsdecls("w")}>'
                            f'<w:top w:val="{border_val}" w:sz="4" w:space="0" w:color="{border_col}"/>'
                            f'<w:left w:val="{border_val}" w:sz="4" w:space="0" w:color="{border_col}"/>'
                            f'<w:bottom w:val="{border_val}" w:sz="4" w:space="0" w:color="{border_col}"/>'
                            f'<w:right w:val="{border_val}" w:sz="4" w:space="0" w:color="{border_col}"/>'
                            f"</w:tcBorders>"
                        )
                    )
                    if kind == "media":
                        _render_mt_media(cell, max(1.2, total_w * pct - 0.25))
                    elif kind == "text":
                        _render_richtext_into_docx(cell, blk.get("html", ""), footnote_collector=docx_inline_footnotes)
                    else:
                        _render_richtext_into_docx(cell, aside_html, footnote_collector=docx_inline_footnotes)
                container.add_paragraph().paragraph_format.space_after = Pt(2)

        elif btype == "spacer":
            h_mm = blk.get("height_mm", 8)
            p = container.add_paragraph()
            p.paragraph_format.space_after = Pt(round(h_mm * 2.83465))

        elif btype == "colbreak":
            if blk.get("mode", "column") == "page" and hasattr(container, "add_page_break"):
                container.add_page_break()
            else:
                p = container.add_paragraph()
                p.paragraph_format.space_before = Pt(10)
                p.paragraph_format.space_after = Pt(10)

        elif btype == "kpi_cards":
            kpi_title = str(blk.get("title", "") or "").strip()
            kpi_sub = str(blk.get("subtitle", "") or "").strip()
            if kpi_title:
                pt = container.add_paragraph()
                pt.paragraph_format.space_before = Pt(10)
                pt.paragraph_format.space_after = Pt(2 if kpi_sub else 5)
                r = pt.add_run(kpi_title)
                r.bold = True
                r.font.size = Pt(10.5)
                r.font.color.rgb = RGBColor(0x00, 0x28, 0x55)
            if kpi_sub:
                ps = container.add_paragraph()
                ps.paragraph_format.space_before = Pt(0)
                ps.paragraph_format.space_after = Pt(5)
                r = ps.add_run(kpi_sub)
                r.font.size = Pt(8.5)
                r.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)

            cards = [c for c in (blk.get("cards") or []) if isinstance(c, dict)]
            if cards:
                req_cols = int(blk.get("columns_count") or 0)
                is_col = blk.get("layout", "full") == "column"
                max_cols = 2 if is_col else 4
                n_cols = min(len(cards), req_cols if req_cols > 0 else max_cols, max_cols)
                n_cols = max(1, n_cols)
                n_rows = (len(cards) + n_cols - 1) // n_cols
                style_preset = blk.get("style_preset", "tint")

                tbl = container.add_table(rows=n_rows, cols=n_cols)
                tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                tbl.autofit = False
                col_w = Inches(6.5 / n_cols)

                for r_idx in range(n_rows):
                    for c_idx in range(n_cols):
                        card_idx = r_idx * n_cols + c_idx
                        cell = tbl.rows[r_idx].cells[c_idx]
                        cell.width = col_w
                        cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
                        if card_idx >= len(cards):
                            tcPr = cell._tc.get_or_add_tcPr()
                            tcPr.append(
                                parse_xml(
                                    f'<w:tcBorders {nsdecls("w")}>'
                                    f'<w:top w:val="none"/><w:left w:val="none"/>'
                                    f'<w:bottom w:val="none"/><w:right w:val="none"/>'
                                    f"</w:tcBorders>"
                                )
                            )
                            continue

                        card = cards[card_idx]
                        pal = get_kpi_tone_palette(card.get("tone"))
                        accent_hex = pal["accent"].lstrip("#")
                        tint_hex = pal["tint"].lstrip("#")
                        border_hex = pal["border"].lstrip("#")

                        if style_preset == "tint":
                            bg_hex = tint_hex
                            top_b = left_b = bot_b = right_b = f'w:val="single" w:sz="6" w:color="{border_hex}"'
                        elif style_preset == "card_accent_top":
                            bg_hex = "FFFFFF"
                            top_b = f'w:val="single" w:sz="16" w:color="{accent_hex}"'
                            left_b = right_b = bot_b = 'w:val="single" w:sz="4" w:color="D6DEE8"'
                        elif style_preset == "card_accent_left":
                            bg_hex = "FAFBFD"
                            left_b = f'w:val="single" w:sz="20" w:color="{accent_hex}"'
                            top_b = right_b = bot_b = 'w:val="single" w:sz="4" w:color="D6DEE8"'
                        else:
                            bg_hex = "FFFFFF"
                            top_b = left_b = right_b = bot_b = 'w:val="single" w:sz="4" w:color="D6DEE8"'

                        _set_docx_cell_background(cell, bg_hex)
                        kpi_pad_y = 110
                        _set_docx_cell_margins(cell, top=kpi_pad_y, bottom=kpi_pad_y, left=150, right=150)
                        tcPr = cell._tc.get_or_add_tcPr()
                        tcPr.append(
                            parse_xml(
                                f'<w:tcBorders {nsdecls("w")}>'
                                f"<w:top {top_b} w:space=\"0\"/>"
                                f"<w:left {left_b} w:space=\"0\"/>"
                                f"<w:bottom {bot_b} w:space=\"0\"/>"
                                f"<w:right {right_b} w:space=\"0\"/>"
                                f"</w:tcBorders>"
                            )
                        )

                        p_head = cell.paragraphs[0]
                        p_head.paragraph_format.space_before = Pt(0)
                        p_head.paragraph_format.space_after = Pt(3)
                        icon_id = str(card.get("icon", "") or "").strip()
                        if icon_id:
                            badge_svg = render_kpi_icon_svg(
                                icon_id,
                                stroke_color=pal["accent"],
                                size_px=36,
                                badge_bg=pal["badge"],
                            )
                            png_bytes = _svg_to_png_bytes(badge_svg, ppi=144.0) if badge_svg else None
                            if png_bytes:
                                try:
                                    p_head.add_run().add_picture(io.BytesIO(png_bytes), width=Inches(0.24))
                                    p_head.add_run("  ")
                                except Exception as exc:
                                    logger.warning("KPI-Icon in DOCX fehlgeschlagen (%s): %s", icon_id, exc)
                        lbl_txt = str(card.get("label", "") or "").strip()
                        if lbl_txt:
                            r_lbl = p_head.add_run(lbl_txt)
                            r_lbl.bold = True
                            r_lbl.font.size = Pt(8.0)
                            r_lbl.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)

                        val_txt = str(card.get("value", "") or "").strip()
                        if val_txt:
                            p_val = cell.add_paragraph()
                            p_val.paragraph_format.space_before = Pt(0)
                            p_val.paragraph_format.space_after = Pt(5)
                            r_val = p_val.add_run(val_txt)
                            r_val.bold = True
                            r_val.font.size = Pt(13.0)
                            r_val.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

                        sub_txt = str(card.get("subtext", "") or "").strip()
                        if sub_txt:
                            p_sub = cell.add_paragraph()
                            p_sub.paragraph_format.space_before = Pt(0)
                            p_sub.paragraph_format.space_after = Pt(0)
                            r_sub = p_sub.add_run(sub_txt)
                            r_sub.font.size = Pt(8.0)
                            r_sub.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)

            kpi_src = str(blk.get("source", "") or "").strip()
            if kpi_src:
                psrc = container.add_paragraph()
                psrc.paragraph_format.space_before = Pt(3)
                psrc.paragraph_format.space_after = Pt(6)
                r = psrc.add_run(kpi_src)
                r.font.size = Pt(8.0)
                r.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)
                r.italic = True
            else:
                container.add_paragraph().paragraph_format.space_after = Pt(4)

        elif btype == "quote":
            tbl = container.add_table(rows=1, cols=1)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            cell = tbl.rows[0].cells[0]
            _set_docx_cell_background(cell, "F8FAFC")
            _set_docx_cell_margins(cell, top=140, bottom=140, left=200, right=160)
            tcPr = cell._tc.get_or_add_tcPr()
            tcBorders = parse_xml(
                f'<w:tcBorders {nsdecls("w")}>'
                f'<w:left w:val="single" w:sz="24" w:space="0" w:color="009FE3"/>'
                f'<w:top w:val="none"/>'
                f'<w:bottom w:val="none"/>'
                f'<w:right w:val="none"/>'
                f"</w:tcBorders>"
            )
            tcPr.append(tcBorders)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(4)
            quote_text = blk.get("quote", "").strip()
            rq = p.add_run(f"«{quote_text}»" if quote_text else "")
            rq.italic = True
            rq.font.size = Pt(10.5)
            rq.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

            author = blk.get("author", "").strip()
            source = blk.get("source", "").strip()
            if author or source:
                pa = cell.add_paragraph()
                pa.paragraph_format.space_before = Pt(2)
                pa.paragraph_format.space_after = Pt(0)
                if author:
                    ra = pa.add_run(author)
                    ra.bold = True
                    ra.font.size = Pt(8.5)
                    ra.font.color.rgb = RGBColor(0x00, 0x28, 0x55)
                if author and source:
                    rm = pa.add_run(" · ")
                    rm.font.size = Pt(8.5)
                if source:
                    rs = pa.add_run(source)
                    rs.font.size = Pt(8.0)
                    rs.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)
            container.add_paragraph().paragraph_format.space_after = Pt(4)

        elif btype == "divider":
            style = blk.get("style", "solid")
            tbl = container.add_table(rows=1, cols=1)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            cell = tbl.rows[0].cells[0]
            tcPr = cell._tc.get_or_add_tcPr()
            val_border = "dashed" if style == "dashed" else ("dotted" if style == "dots" else "single")
            tcBorders = parse_xml(
                f'<w:tcBorders {nsdecls("w")}>'
                f'<w:top w:val="none"/>'
                f'<w:left w:val="none"/>'
                f'<w:bottom w:val="{val_border}" w:sz="6" w:space="0" w:color="94A3B8"/>'
                f'<w:right w:val="none"/>'
                f"</w:tcBorders>"
            )
            tcPr.append(tcBorders)
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(2)
            container.add_paragraph().paragraph_format.space_after = Pt(2)

        elif btype == "footnotes":
            docx_has_footnotes_block = True
            title = blk.get("title", "").strip() or "Anmerkungen & Quellen"
            p = container.add_paragraph()
            p.paragraph_format.space_before = Pt(12)
            p.paragraph_format.space_after = Pt(4)
            rt = p.add_run(title)
            rt.bold = True
            rt.font.size = Pt(11.5)
            rt.font.color.rgb = RGBColor(0x00, 0x5A, 0x9C)

            combined_fn = list(blk.get("items", []))
            existing_fn_texts = {str(it.get("text", "")).strip() for it in combined_fn}
            for inf in docx_inline_footnotes:
                if inf["text"] and inf["text"] not in existing_fn_texts:
                    combined_fn.append(inf)
                    existing_fn_texts.add(inf["text"])

            for item in combined_fn:
                num = str(item.get("num", "")).strip()
                text = str(item.get("text", "")).strip()
                pi = container.add_paragraph()
                pi.paragraph_format.space_before = Pt(0)
                pi.paragraph_format.space_after = Pt(2)
                if num:
                    rn = pi.add_run(f"[{num}] ")
                    rn.bold = True
                    rn.font.size = Pt(8.0)
                    rn.font.color.rgb = RGBColor(0x00, 0x9F, 0xE3)
                rtxt = pi.add_run(text)
                rtxt.font.size = Pt(8.0)
                rtxt.font.color.rgb = RGBColor(0x5A, 0x68, 0x7C)

        elif btype == "glossary":
            all_items = blk.get("all_items") or _resolve_glossary_items(blk, common_payload.get("blocks", []))
            if all_items:
                title = blk.get("title", "").strip() or "Glossar & Begriffserklärungen"
                p = container.add_paragraph()
                p.paragraph_format.space_before = Pt(12)
                p.paragraph_format.space_after = Pt(4)
                rt = p.add_run(title)
                rt.bold = True
                rt.font.size = Pt(11.5)
                rt.font.color.rgb = RGBColor(0x00, 0x5A, 0x9C)

                for item in all_items:
                    pi = container.add_paragraph()
                    pi.paragraph_format.space_before = Pt(0)
                    pi.paragraph_format.space_after = Pt(3)
                    r_term = pi.add_run(item["term"] + " — ")
                    r_term.bold = True
                    r_term.font.size = Pt(8.5)
                    r_term.font.color.rgb = RGBColor(0x00, 0x28, 0x55)
                    r_def = pi.add_run(item["definition"])
                    r_def.font.size = Pt(8.5)
                    r_def.font.color.rgb = RGBColor(0x1A, 0x24, 0x33)

        elif btype == "publications":
            title = blk.get("title", "").strip() or "Weitere Publikationen"
            p = container.add_paragraph()
            p.paragraph_format.space_before = Pt(12)
            p.paragraph_format.space_after = Pt(4)
            rt = p.add_run(title)
            rt.bold = True
            rt.font.size = Pt(11)
            rt.font.color.rgb = RGBColor(0x00, 0x5A, 0x9C)

            for item in blk.get("items", []):
                if not item.get("enabled", True):
                    continue
                pi = container.add_paragraph()
                pi.paragraph_format.space_before = Pt(1)
                pi.paragraph_format.space_after = Pt(2)
                pi.paragraph_format.left_indent = Pt(14)
                pi.paragraph_format.first_line_indent = Pt(-14)
                r_dash = pi.add_run("– ")
                r_dash.bold = False
                r_dash.font.size = Pt(8.5)
                r_dash.font.color.rgb = RGBColor(0x00, 0x5A, 0x9C)
                clean_title = item.get("clean_title") or item.get("title", "").strip().strip('"').strip("«").strip("»")
                fmt_d = item.get("formatted_date") or format_publication_date(item.get("date", "")) or item.get("date", "")
                text_content = f'"{clean_title}"'
                if fmt_d:
                    text_content += f" vom {fmt_d}"
                url = str(item.get("url", "")).strip()
                if url:
                    text_content += " ↗"
                r_item = pi.add_run(text_content)
                r_item.bold = False
                r_item.font.size = Pt(8.5)
                r_item.font.color.rgb = RGBColor(0x00, 0x28, 0x55)

        elif btype == "textbox_group":
            tbl = container.add_table(rows=1, cols=1)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            cell = tbl.rows[0].cells[0]
            _set_docx_cell_background(cell, "BCE2FE")
            _set_docx_cell_margins(cell, top=140, bottom=140, left=180, right=180)
            tcPr = cell._tc.get_or_add_tcPr()
            tcBorders = parse_xml(
                f'<w:tcBorders {nsdecls("w")}>'
                f'<w:top w:val="single" w:sz="6" w:space="0" w:color="002855"/>'
                f'<w:left w:val="single" w:sz="6" w:space="0" w:color="002855"/>'
                f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="002855"/>'
                f'<w:right w:val="single" w:sz="6" w:space="0" w:color="002855"/>'
                f"</w:tcBorders>"
            )
            tcPr.append(tcBorders)
            for child in blk.get("children", []):
                _render_block(cell, child, in_box=True)
            container.add_paragraph().paragraph_format.space_after = Pt(4)

        elif btype == "grid_group":
            cells = blk.get("cells") or [[c] for c in blk.get("children", [])]
            if cells:
                cols_n = max(1, min(3, int(blk.get("columns", 2) or 2)))
                rows_n = (len(cells) + cols_n - 1) // cols_n
                tbl = container.add_table(rows=rows_n, cols=cols_n)
                tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                tblPr = tbl._tbl.tblPr
                tblPr.append(
                    parse_xml(
                        f'<w:tblBorders {nsdecls("w")}>'
                        f'<w:top w:val="none"/><w:left w:val="none"/>'
                        f'<w:bottom w:val="none"/><w:right w:val="none"/>'
                        f'<w:insideH w:val="none"/><w:insideV w:val="none"/>'
                        f"</w:tblBorders>"
                    )
                )
                for idx, cell_items in enumerate(cells):
                    r_i = idx // cols_n
                    c_i = idx % cols_n
                    cell = tbl.rows[r_i].cells[c_i]
                    cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
                    _set_docx_cell_margins(cell, top=60, bottom=60, left=80, right=80)
                    for item in cell_items:
                        _render_block(cell, item)
                container.add_paragraph().paragraph_format.space_after = Pt(4)

    for item in grouped_blocks:
        _render_block(doc, item)

    if docx_inline_footnotes and not docx_has_footnotes_block:
        _render_block(
            doc,
            {
                "type": "footnotes",
                "title": "Anmerkungen & Quellen",
                "items": docx_inline_footnotes,
            },
        )

    out_stream = io.BytesIO()
    doc.save(out_stream)
    return out_stream.getvalue()
