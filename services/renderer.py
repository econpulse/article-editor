"""
Dual-Output Rendering Service für das LUKB Investment Office CMS:
1. Kompiliert Artikel-JSON über das native Python-Typst-Binding (`typst`) in-memory
   zu druckfertigen PDFs oder seitenweisen SVGs für die Echtzeit-Vorschau.
2. Materialisiert in der MSSQL-Datenbank gespeicherte Grafik-Assets (`VARBINARY(MAX)`)
   automatisch in ein temporäres Render-Verzeichnis, sodass Typst sie einbetten kann.
3. Rendert Standalone-Web-Publikationen (HTML5 mit eingebetteten Data-URI-Grafiken) via Jinja2.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import html
import json
import logging
import mimetypes
import os
import re
import tempfile
import threading
import uuid
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
import jinja2
import typst
from markupsafe import escape as _markup_escape

from config import FONTS_DIR, TEMPLATES_DIR, TYPST_CACHE_DIR, WWW_DIR
from database.repository import get_assets_by_ids
from schemas.article import ArticleDocument
from services.chart_generator import generate_db_chart_svg, publication_timeseries_snapshot
from services.custom_chart_generator import generate_custom_chart_svg
from services.html_to_typst import (
    bind_number_units,
    bind_number_units_html,
    html_to_typst,
    sanitize_richtext_html,
    table_cell_html_to_typst,
)
from services.svg_sanitize import is_safe_url
from services.kpi_icons import get_kpi_tone_palette, render_kpi_icon_svg
from services.table_data import (
    publication_table_context,
    resolve_blocks_table_bindings,
)

logger = logging.getLogger("lukb_cms.renderer")

LUKB_LOGO_SVG_PATH = WWW_DIR / "img" / "LUKB-Logo.svg"
TYPST_CACHE_DIR.mkdir(parents=True, exist_ok=True)

_COMPILER_CACHE: dict[str, typst.Compiler] = {}
_COMPILER_LOCK = threading.RLock()
_TEMPLATE_LOCKS: dict[str, threading.RLock] = {}
_TEMPLATE_LOCKS_GUARD = threading.Lock()
_CACHE_MATERIALIZE_COUNT = 0
_CACHE_PRUNE_LOCK = threading.Lock()
_MAX_CACHE_FILES = 500
_MAX_CACHE_BYTES = 250 * 1024 * 1024
_LOGO_DATA_URI_CACHE: str | None = None
_LOGO_CACHE_LOCK = threading.Lock()

_jinja_env = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=jinja2.select_autoescape(["html", "xml", "j2"]),
)


def list_available_templates() -> list[dict[str, Any]]:
    registry_path = TEMPLATES_DIR / "registry.json"
    if registry_path.exists():
        data = json.loads(registry_path.read_text(encoding="utf-8"))
        return data.get("templates", [])
    return [
        {"id": "investment_focus", "name": "LUKB Investment Fokus (2-spaltiger Report)", "columns": 2},
        {"id": "investment_tufte", "name": "LUKB Investment Fokus (Tufte-Stil)", "columns": 1},
        {"id": "market_flash", "name": "LUKB Market Flash (Kompakter Fokus-Bericht)", "columns": 2},
    ]


GERMAN_MONTHS = [
    "",
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
]


def format_publication_date(val: Any) -> str:
    """
    Formatiert das Publikationsdatum für alle LUKB-Templates im offiziellen Format:
    z.B. '8. November 2026'.
    Unterstützt ISO-Strings (YYYY-MM-DD), Date-/Datetime-Objekte sowie bestehende Datumsangaben.
    """
    if not val:
        return ""
    if isinstance(val, (datetime.date, datetime.datetime)):
        return f"{val.day}. {GERMAN_MONTHS[val.month]} {val.year}"

    val_str = str(val).strip()
    if not val_str:
        return ""

    # Bereits deutsches Monatsformat vorhanden?
    for m in GERMAN_MONTHS[1:]:
        if m in val_str:
            return re.sub(r"^0(\d\.)", r"\1", val_str)

    # ISO Format: YYYY-MM-DD oder YYYY-MM-DDTHH:MM:SS
    iso_match = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", val_str)
    if iso_match:
        y, m, d = int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3))
        if 1 <= m <= 12:
            return f"{d}. {GERMAN_MONTHS[m]} {y}"

    # Schweizer/Deutsches Format: DD.MM.YYYY (z.B. 08.11.2026 oder 8.11.2026)
    ch_match = re.match(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})", val_str)
    if ch_match:
        d, m, y = int(ch_match.group(1)), int(ch_match.group(2)), int(ch_match.group(3))
        if 1 <= m <= 12:
            return f"{d}. {GERMAN_MONTHS[m]} {y}"

    try:
        dt = datetime.datetime.fromisoformat(val_str)
        return f"{dt.day}. {GERMAN_MONTHS[dt.month]} {dt.year}"
    except Exception:
        pass

    return val_str


def _extension_for_mime(mime_type: str, filename: str) -> str:
    if "svg" in mime_type.lower() or filename.lower().endswith(".svg"):
        return ".svg"
    if "png" in mime_type.lower() or filename.lower().endswith(".png"):
        return ".png"
    if "jpeg" in mime_type.lower() or "jpg" in mime_type.lower():
        return ".jpg"
    ext = Path(filename).suffix
    return ext if ext else (mimetypes.guess_extension(mime_type) or ".png")


def _group_blocks_into_render_items(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Gruppiert eine flache Liste von Inhaltsblöcken anhand von `box_start`/`box_end` sowie
    `grid_start`/`grid_end` mittels Stack:
    - Blöcke zwischen `box_start` und `box_end` -> `{"type": "textbox_group", "children": [...]}`
    - Blöcke zwischen `grid_start` und `grid_end` -> `{"type": "grid_group", "children": [...], ...}`
    Unterstützt auch Kombinationen (z. B. Grid in einer Box oder Box in einer Grid-Zelle).
    """
    grouped: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []

    def _build_grid_cells(children: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        """Fasst Überschriften (`heading`) mit dem nachfolgenden Block zu einer gemeinsamen Grid-Zelle zusammen."""
        cells: list[list[dict[str, Any]]] = []
        pending_headings: list[dict[str, Any]] = []
        for child in children:
            if child.get("type") == "heading":
                pending_headings.append(child)
            else:
                cells.append([*pending_headings, child])
                pending_headings = []
        if pending_headings:
            cells.append(pending_headings)
        return cells

    def _emit_container(container: dict[str, Any]) -> None:
        if container.get("type") == "grid_group":
            container["cells"] = _build_grid_cells(container.get("children", []))
        if stack:
            stack[-1]["children"].append(container)
        else:
            grouped.append(container)

    def _close_top_if_nonempty() -> None:
        top = stack.pop()
        if top["children"]:
            _emit_container(top)

    def _close_until(target_type: str) -> None:
        idx = next((i for i in range(len(stack) - 1, -1, -1) if stack[i]["type"] == target_type), -1)
        if idx < 0:
            return
        while len(stack) - 1 > idx:
            _close_top_if_nonempty()
        top = stack.pop()
        _emit_container(top)

    for blk in blocks:
        btype = blk.get("type")
        if btype == "box_start":
            if stack and stack[-1]["type"] == "textbox_group":
                _close_top_if_nonempty()
            stack.append({
                "type": "textbox_group",
                "id": str(blk.get("id", "") or ""),
                "children": [],
            })
        elif btype == "box_end":
            _close_until("textbox_group")
        elif btype == "grid_start":
            if stack and stack[-1]["type"] == "grid_group":
                _close_top_if_nonempty()
            stack.append({
                "type": "grid_group",
                "id": str(blk.get("id", "") or ""),
                "columns": int(blk.get("columns", 2) or 2),
                "column_ratios": str(blk.get("column_ratios", "equal") or "equal"),
                "vertical_align": str(blk.get("vertical_align", "top") or "top"),
                "gutter": str(blk.get("gutter", "normal") or "normal"),
                "layout": str(blk.get("layout", "full") or "full"),
                "full_position": str(blk.get("full_position", "inline") or "inline"),
                "children": [],
            })
        elif btype == "grid_end":
            _close_until("grid_group")
        else:
            if stack:
                stack[-1]["children"].append(blk)
            else:
                grouped.append(blk)

    while stack:
        _close_top_if_nonempty()

    return grouped


_GLOSSARY_TERM_RE = re.compile(
    r'<span[^>]*\bclass=["\'][^"\']*glossary-term[^"\']*["\'][^>]*data-tooltip=["\']([^"\']+)["\'][^>]*>(.*?)</span>',
    re.DOTALL | re.IGNORECASE,
)
_GLOSSARY_ALT_RE = re.compile(
    r'<span[^>]*\bdata-tooltip=["\']([^"\']+)["\'][^>]*\bclass=["\'][^"\']*glossary-term[^"\']*["\'][^>]*>(.*?)</span>',
    re.DOTALL | re.IGNORECASE,
)


def extract_glossary_terms_from_article(blocks: list[dict[str, Any]]) -> list[dict[str, str]]:
    """
    Sucht alle im Fließtext vorkommenden <span class="glossary-term" data-tooltip="...">Begriff</span>
    oder data-tooltip Attribute zusammen und liefert eine deduplizierte, alphabetisch sortierte Liste
    von Glossar-Einträgen: [{'term': 'SNB', 'definition': 'Schweizerische Nationalbank'}, ...]
    """
    terms_dict: dict[str, str] = {}

    def _scan_text(text: str) -> None:
        if not text or "glossary-term" not in text:
            return
        for m in _GLOSSARY_TERM_RE.finditer(text):
            tip = html.unescape(m.group(1)).strip()
            term = re.sub(r"<[^>]+>", "", m.group(2))
            term = html.unescape(term).strip()
            if term and tip and term not in terms_dict:
                terms_dict[term] = tip
        for m in _GLOSSARY_ALT_RE.finditer(text):
            tip = html.unescape(m.group(1)).strip()
            term = re.sub(r"<[^>]+>", "", m.group(2))
            term = html.unescape(term).strip()
            if term and tip and term not in terms_dict:
                terms_dict[term] = tip

    def _scan_block_list(blk_list: list[dict[str, Any]]) -> None:
        for blk in blk_list:
            if blk.get("type") in ("richtext", "callout"):
                _scan_text(blk.get("html", ""))
            elif blk.get("type") == "media_text":
                _scan_text(blk.get("html", ""))
                _scan_text(blk.get("aside_html", ""))
            elif blk.get("type") in ("textbox_group", "grid_group"):
                _scan_block_list(blk.get("children", []))

    _scan_block_list(blocks)

    items = [{"term": k, "definition": v} for k, v in terms_dict.items()]
    items.sort(key=lambda x: x["term"].lower())
    return items


def _resolve_glossary_items(blk: dict[str, Any], all_blocks: list[dict[str, Any]]) -> list[dict[str, str]]:
    auto_items = extract_glossary_terms_from_article(all_blocks) if blk.get("auto_collect", True) else []
    custom = blk.get("custom_items", [])
    combined = {item.get("term", "").strip(): item.get("definition", "").strip() for item in auto_items}
    for c in custom:
        t = c.get("term", "").strip()
        if t:
            combined[t] = c.get("definition", "").strip()
    result = [{"term": k, "definition": v} for k, v in combined.items() if k]
    result.sort(key=lambda x: x["term"].lower())
    return result


def _reorder_blocks_for_anchors(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Normalisiert die Blockreihenfolge für Randelemente mit explizitem `anchor_to`:
    Falls ein Randelement (figure, db_chart, table mit layout='column') an einen
    bestimmten Block (anchor_to) verankert ist und sich vor oder nach diesem Block
    im Daten-Array befindet, wird es unmittelbar hinter dem Anker-Block einsortiert.
    Zyklische oder verwaiste Verankerungen gehen niemals verloren.
    """
    if not blocks:
        return []

    margin_types = ("figure", "map", "db_chart", "custom_chart", "table", "media_text")
    has_anchors = any(
        isinstance(b, dict)
        and b.get("anchor_to")
        and b.get("type") in margin_types
        and b.get("layout", "column") == "column"
        for b in blocks
    )
    if not has_anchors:
        return blocks

    known_ids = {b.get("id") for b in blocks if isinstance(b, dict) and b.get("id")}
    anchored_map: dict[str, list[dict[str, Any]]] = {}
    remaining_blocks: list[dict[str, Any]] = []
    anchored_objs: list[dict[str, Any]] = []

    for blk in blocks:
        if not isinstance(blk, dict):
            remaining_blocks.append(blk)
            continue
        aid = blk.get("anchor_to")
        is_margin = blk.get("type") in margin_types and blk.get("layout", "column") == "column"
        if is_margin and aid and aid in known_ids and aid != blk.get("id"):
            anchored_map.setdefault(str(aid), []).append(blk)
            anchored_objs.append(blk)
        else:
            remaining_blocks.append(blk)

    reordered: list[dict[str, Any]] = []
    placed_obj_ids: set[int] = set()

    def _emit_with_dependents(node: Any, active_chain: set[str]) -> None:
        if isinstance(node, dict):
            if id(node) in placed_obj_ids:
                return
            placed_obj_ids.add(id(node))
            reordered.append(node)
            nid = str(node.get("id") or "")
            if nid and nid not in active_chain:
                next_chain = active_chain | {nid}
                for dep in anchored_map.get(nid, []):
                    _emit_with_dependents(dep, next_chain)
        else:
            reordered.append(node)

    for blk in remaining_blocks:
        _emit_with_dependents(blk, set())

    # Zyklisch verankerte Blöcke (ohne nicht-verankerten Wurzelblock) am Ende bewahren
    for blk in anchored_objs:
        if id(blk) not in placed_obj_ids:
            _emit_with_dependents(blk, set())

    return reordered


def _bind_block_plain_text_units(blk: dict[str, Any]) -> None:
    """Setzt geschützte Leerzeichen zwischen Zahlen und Einheiten in Plaintext-Feldern eines Blocks."""
    btype = blk.get("type")
    if btype == "heading":
        if blk.get("text"):
            blk["text"] = bind_number_units(str(blk["text"]))
    elif btype == "callout":
        if blk.get("title"):
            blk["title"] = bind_number_units(str(blk["title"]))
    elif btype in ("figure", "map", "db_chart", "custom_chart"):
        for key in ("title", "subtitle", "source"):
            if blk.get(key):
                blk[key] = bind_number_units(str(blk[key]))
    elif btype == "table":
        for key in ("title", "subtitle", "source"):
            if blk.get(key):
                blk[key] = bind_number_units(str(blk[key]))
        for col in blk.get("columns", []) or []:
            if isinstance(col, dict) and col.get("title"):
                col["title"] = bind_number_units(str(col["title"]))
    elif btype == "media_text":
        if blk.get("title"):
            blk["title"] = bind_number_units(str(blk["title"]))
        media = blk.get("media")
        if isinstance(media, dict):
            _bind_block_plain_text_units(media)
    elif btype == "quote":
        for key in ("quote", "author", "source"):
            if blk.get(key):
                blk[key] = bind_number_units(str(blk[key]))
    elif btype == "footnotes":
        if blk.get("title"):
            blk["title"] = bind_number_units(str(blk["title"]))
        for it in blk.get("items", []) or []:
            if isinstance(it, dict) and it.get("text"):
                it["text"] = bind_number_units(str(it["text"]))
    elif btype == "glossary":
        if blk.get("title"):
            blk["title"] = bind_number_units(str(blk["title"]))
        for it in blk.get("all_items", []) or []:
            if isinstance(it, dict):
                if it.get("term"):
                    it["term"] = bind_number_units(str(it["term"]))
                if it.get("definition"):
                    it["definition"] = bind_number_units(str(it["definition"]))
    elif btype == "publications":
        if blk.get("title"):
            blk["title"] = bind_number_units(str(blk["title"]))
        for it in blk.get("items", []) or []:
            if isinstance(it, dict):
                for key in ("clean_title", "subtitle", "category"):
                    if it.get(key):
                        it[key] = bind_number_units(str(it[key]))
    elif btype == "kpi_cards":
        for key in ("title", "subtitle", "source"):
            if blk.get(key):
                blk[key] = bind_number_units(str(blk[key]))
        for card in blk.get("cards", []) or []:
            if isinstance(card, dict):
                for key in ("label", "value", "subtext"):
                    if card.get(key):
                        card[key] = bind_number_units(str(card[key]))


def _prepare_common_article_payload(doc: ArticleDocument) -> dict[str, Any]:
    """
    Zentrale Voraufbereitung des Artikel-Payloads für alle Ausgabekanäle (Typst-PDF/SVG, Web-HTML, Word-DOCX):
    - Formatiert das Publikationsdatum einheitlich im LUKB-Standardformat.
    - Normalisiert die Reihenfolge verankerter Randelemente (`anchor_to`).
    - Löst Glossar-Begriffe (`all_items`) und Querverweise (`publications`) zentral einmalig auf.
    - Verbindet Zahlen und Einheiten mit geschützten Leerzeichen (U+00A0).
    """
    payload = doc.model_dump()
    raw_date = doc.metadata.publication_date
    formatted_date = format_publication_date(raw_date)
    payload["metadata"]["publication_date_raw"] = raw_date
    payload["metadata"]["publication_date_formatted"] = formatted_date
    payload["metadata"]["publication_date"] = formatted_date or raw_date
    for meta_key in ("title", "subtitle", "lead", "category", "disclaimer"):
        if payload["metadata"].get(meta_key):
            payload["metadata"][meta_key] = bind_number_units(str(payload["metadata"][meta_key]))
    payload["metadata"]["lead_typst"] = bind_number_units(str(doc.metadata.lead or ""))

    raw_blocks = _reorder_blocks_for_anchors(payload.get("blocks", []))
    raw_blocks = resolve_blocks_table_bindings(
        raw_blocks,
        doc_status=getattr(doc, "status", "draft"),
        publication_date=raw_date,
    )
    payload["blocks"] = raw_blocks
    zebra_counter = 0
    for idx, blk in enumerate(raw_blocks):
        btype = blk.get("type")
        if btype == "media_text" and blk.get("style_preset") == "zebra":
            blk["_zebra_index"] = zebra_counter
            next_blk = raw_blocks[idx + 1] if idx + 1 < len(raw_blocks) else None
            blk["_zebra_last"] = not (
                isinstance(next_blk, dict)
                and next_blk.get("type") == "media_text"
                and next_blk.get("style_preset") == "zebra"
            )
            zebra_counter += 1
        else:
            zebra_counter = 0
        if btype == "glossary":
            blk["all_items"] = _resolve_glossary_items(blk, raw_blocks)
        elif btype == "publications":
            for it in blk.get("items", []):
                raw_d = it.get("date", "")
                fmt_d = format_publication_date(raw_d)
                it["formatted_date"] = fmt_d or raw_d
                raw_t = it.get("title", "").strip()
                it["clean_title"] = raw_t.strip('"').strip('«').strip('»')
                it["url"] = str(it.get("url", "")).strip()
        _bind_block_plain_text_units(blk)
    return payload


def _fetch_doc_asset_records(
    blocks: list[dict[str, Any]],
    *,
    article_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Lädt alle in `figure`- und `media_text`-Blöcken referenzierten Asset-Datensätze gebündelt aus der DB."""
    figure_aids: set[str] = set()
    for blk in blocks:
        if blk.get("type") in ("figure", "map") and blk.get("asset_id"):
            figure_aids.add(blk["asset_id"])
        elif blk.get("type") == "media_text":
            media = blk.get("media")
            if isinstance(media, dict) and media.get("type") == "figure" and media.get("asset_id"):
                figure_aids.add(media["asset_id"])
    return get_assets_by_ids(figure_aids, article_id=article_id) if figure_aids else {}


def render_block_chart_svg(
    blk: dict[str, Any],
    *,
    embed_fonts: bool,
    max_date: str | datetime.date | None = None,
    template_id: str | None = None,
) -> str:
    """Einheitlicher Chart-SVG-Renderer für `db_chart` und `custom_chart` über alle Ausgabekanäle."""
    eff_blk = blk
    if template_id:
        eff_blk = dict(blk)
        eff_blk["_template_id"] = template_id
    if eff_blk.get("type") == "db_chart":
        return generate_db_chart_svg(eff_blk, embed_fonts=embed_fonts, max_date=max_date)
    return generate_custom_chart_svg(eff_blk, embed_fonts=embed_fonts)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Schreibt Bytes atomar via Temp-Datei und os.replace, um Race Conditions im Cache zu vermeiden."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _sanitize_asset_filename(asset_id: str, ext: str) -> str:
    """Bereinigt eine Asset-ID für die sichere Verwendung als Dateiname ohne Path-Traversal."""
    clean_id = re.sub(r"[^A-Za-z0-9._-]", "_", Path(str(asset_id or "asset")).name).lstrip(".")
    if not clean_id:
        clean_id = f"asset_{uuid.uuid4().hex[:8]}"
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    return f"{clean_id}{clean_ext}"


def _get_template_lock(tpl_key: str) -> threading.RLock:
    with _TEMPLATE_LOCKS_GUARD:
        lk = _TEMPLATE_LOCKS.get(tpl_key)
        if lk is None:
            lk = threading.RLock()
            _TEMPLATE_LOCKS[tpl_key] = lk
        return lk


def _prune_typst_cache_if_needed(work_dir: Path, force: bool = False) -> None:
    """Begrenzt das Disk-Wachstum dynamischer Chart-/Asset-Dateien in `TYPST_CACHE_DIR` per LRU."""
    global _CACHE_MATERIALIZE_COUNT
    with _CACHE_PRUNE_LOCK:
        _CACHE_MATERIALIZE_COUNT += 1
        if not force and (_CACHE_MATERIALIZE_COUNT % 50) != 0:
            return
        try:
            dynamic_files: list[tuple[float, int, Path]] = []
            total_bytes = 0
            for p in work_dir.iterdir():
                if not p.is_file():
                    continue
                name = p.name
                if name == "LUKB-Logo.svg" or name.startswith("."):
                    continue
                if not (
                    name.startswith("chart_")
                    or name.startswith("customchart_")
                    or name.startswith("kpi_icon_")
                    or name.startswith("asset_")
                ):
                    continue
                st = p.stat()
                total_bytes += st.st_size
                dynamic_files.append((st.st_mtime, st.st_size, p))
            if len(dynamic_files) <= _MAX_CACHE_FILES and total_bytes <= _MAX_CACHE_BYTES:
                return
            dynamic_files.sort(key=lambda item: item[0])  # älteste zuerst
            target_files = int(_MAX_CACHE_FILES * 0.6)
            target_bytes = int(_MAX_CACHE_BYTES * 0.6)
            cur_count = len(dynamic_files)
            cur_bytes = total_bytes
            for _mtime, sz, path in dynamic_files:
                if cur_count <= target_files and cur_bytes <= target_bytes:
                    break
                try:
                    path.unlink(missing_ok=True)
                    cur_count -= 1
                    cur_bytes -= sz
                except Exception:
                    pass
        except Exception:
            pass


def _materialize_svg_asset(work_dir: Path, svg_markup: str, prefix: str = "chart_") -> str:
    """Schreibt SVG-Markup unter deterministischem Content-Hash atomar in `work_dir` (thread-safe)."""
    svg_bytes = svg_markup.encode("utf-8")
    digest = hashlib.sha256(svg_bytes).hexdigest()[:16]
    filename = f"{prefix}{digest}.svg"
    file_path = work_dir / filename
    if not file_path.exists():
        _atomic_write_bytes(file_path, svg_bytes)
        _prune_typst_cache_if_needed(work_dir)
    return filename


def _materialize_chart_svg(work_dir: Path, svg_markup: str) -> str:
    """Schreibt Chart-SVG unter deterministischem Content-Hash in `work_dir` (thread-safe, kein Überschreiben)."""
    return _materialize_svg_asset(work_dir, svg_markup, prefix="chart_")


def _prepare_table_typst_rows(tbl_blk: dict[str, Any]) -> list[dict[str, str]]:
    """Konvertiert alle Tabellenzellen eines Table-Blocks in sicheres Typst-Markup."""
    cols = tbl_blk.get("columns", [])
    rows = tbl_blk.get("rows", [])
    col_fields = [c.get("field", "") for c in cols if isinstance(c, dict) and c.get("field")]
    typst_rows: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            typst_rows.append({})
            continue
        r_out: dict[str, str] = {}
        for field in col_fields:
            r_out[field] = table_cell_html_to_typst(str(row.get(field, "")))
        # Auch eventuelle Zusatzfelder übernehmen
        for k, v in row.items():
            if k not in r_out:
                r_out[k] = table_cell_html_to_typst(str(v))
        typst_rows.append(r_out)
    return typst_rows


def _materialize_figure_asset(
    work_dir: Path,
    asset_id: str,
    asset_cache: dict[str, dict[str, Any]],
) -> str:
    """Materialisiert ein Datenbank-Asset content-gehasht in `work_dir` und gibt den relativen Dateinamen zurück."""
    if not asset_id:
        return ""
    asset_record = asset_cache.get(asset_id)
    if not asset_record or not asset_record.get("data"):
        return ""
    ext = _extension_for_mime(
        asset_record.get("mime_type", ""),
        asset_record.get("filename", ""),
    )
    asset_bytes = asset_record["data"]
    digest = hashlib.sha256(asset_bytes).hexdigest()[:12]
    asset_filename = _sanitize_asset_filename(f"{asset_id}_{digest}", ext)
    asset_file_path = work_dir / asset_filename
    if not asset_file_path.exists():
        _atomic_write_bytes(asset_file_path, asset_bytes)
        _prune_typst_cache_if_needed(work_dir)
    return asset_filename


def _resolve_figure_data_uri(
    asset_id: str,
    asset_records: dict[str, dict[str, Any]],
    uri_cache: dict[str, str],
) -> str:
    """Erstellt und cached eine Base64-Data-URI für ein Grafik-Asset."""
    if not asset_id:
        return ""
    if asset_id not in uri_cache:
        asset_record = asset_records.get(asset_id)
        if asset_record and asset_record.get("data"):
            b64 = base64.b64encode(asset_record["data"]).decode("ascii")
            mime = asset_record.get("mime_type", "image/svg+xml")
            uri_cache[asset_id] = f"data:{mime};base64,{b64}"
        else:
            uri_cache[asset_id] = ""
    return uri_cache[asset_id]


def _render_chart_data_uri(
    blk: dict[str, Any],
    max_date: str | datetime.date | None,
    template_id: str | None = None,
) -> str:
    """Rendert einen DB-/Custom-Chart als Base64-SVG-Data-URI."""
    svg_markup = render_block_chart_svg(
        blk,
        embed_fonts=True,
        max_date=max_date,
        template_id=template_id,
    )
    b64 = base64.b64encode(svg_markup.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def _prepare_typst_payload(
    doc: ArticleDocument,
    work_dir: Path,
    interactive_links: bool = False,
    preloaded_assets: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Bereitet das Artikel-Dictionary für Typst auf:
    - Konvertiert HTML-Rich-Text-Blöcke in sicheres Typst-Markup.
    - Schreibt benötigte Grafik-Assets aus der MSSQL-Datenbank in `work_dir`
      und trägt den relativen Pfad als `resolved_image` ein.
    - Gruppiert Blöcke zwischen `box_start` und `box_end` zu einer gemeinsamen farblichen Textbox.
    """
    payload = _prepare_common_article_payload(doc)
    payload["interactive_links"] = bool(interactive_links)
    raw_blocks = payload.get("blocks", [])
    asset_cache = preloaded_assets if preloaded_assets is not None else _fetch_doc_asset_records(raw_blocks, article_id=doc.id)

    # Gliederungshierarchie für Acrobat / PDF-Bookmarks (H1, H2, H3) berechnen:
    # Falls keine H1 im Dokument existiert, wird H2 zur höchsten Ebene (Level 1 in der PDF-Outline).
    heading_lvls = [
        int(blk.get("level", 2))
        for blk in raw_blocks
        if blk.get("type") == "heading" and str(blk.get("text", "")).strip()
    ]
    min_heading_lvl = min(heading_lvls) if heading_lvls else 1
    level_offset = min_heading_lvl - 1 if min_heading_lvl > 1 else 0

    enriched_blocks: list[dict[str, Any]] = []
    for blk in raw_blocks:
        btype = blk.get("type")
        bcopy = dict(blk)

        if btype == "heading":
            lvl = int(blk.get("level", 2))
            bcopy["outline_level"] = max(1, lvl - level_offset)

        elif btype in ("richtext", "callout"):
            bcopy["typst_markup"] = html_to_typst(blk.get("html", ""))

        elif btype in ("figure", "map"):
            bcopy["resolved_image"] = _materialize_figure_asset(work_dir, blk.get("asset_id", ""), asset_cache)

        elif btype in ("db_chart", "custom_chart"):
            svg_markup = render_block_chart_svg(
                blk,
                embed_fonts=False,
                max_date=doc.metadata.publication_date,
                template_id=doc.template_id,
            )
            bcopy["resolved_image"] = _materialize_chart_svg(work_dir, svg_markup)

        elif btype == "table":
            bcopy["rows_typst"] = _prepare_table_typst_rows(bcopy)

        elif btype == "media_text":
            bcopy["title_typst"] = str(blk.get("title", "") or "")
            bcopy["typst_markup"] = html_to_typst(blk.get("html", ""))
            aside_raw = blk.get("aside_html", "")
            bcopy["aside_typst_markup"] = (
                html_to_typst(aside_raw) if aside_raw and str(aside_raw).strip() else ""
            )
            media_raw = blk.get("media") if isinstance(blk.get("media"), dict) else {}
            media_copy = dict(media_raw)
            mtype = blk.get("media_type") or media_copy.get("type") or "figure"
            media_copy["type"] = mtype
            if mtype == "figure":
                media_copy["resolved_image"] = _materialize_figure_asset(
                    work_dir, media_copy.get("asset_id", ""), asset_cache
                )
            elif mtype in ("db_chart", "custom_chart"):
                svg_markup = render_block_chart_svg(
                    media_copy,
                    embed_fonts=False,
                    max_date=doc.metadata.publication_date,
                    template_id=doc.template_id,
                )
                media_copy["resolved_image"] = _materialize_chart_svg(work_dir, svg_markup)
            elif mtype == "table":
                media_copy["rows_typst"] = _prepare_table_typst_rows(media_copy)
            bcopy["media"] = media_copy

        elif btype == "quote":
            bcopy["quote_typst"] = str(blk.get("quote", "") or "")
            bcopy["author_typst"] = str(blk.get("author", "") or "")
            bcopy["source_typst"] = str(blk.get("source", "") or "")

        elif btype == "footnotes":
            bcopy["title_typst"] = str(blk.get("title", "") or "")
            bcopy["items_typst"] = [
                {
                    "num": str(it.get("num", "") or ""),
                    "text": str(it.get("text", "") or ""),
                }
                for it in (blk.get("items") or [])
                if isinstance(it, dict)
            ]

        elif btype == "glossary":
            all_items = bcopy.get("all_items") or []
            bcopy["title_typst"] = str(blk.get("title", "Glossar & Begriffserklärungen") or "Glossar & Begriffserklärungen")
            bcopy["items_typst"] = [
                {
                    "term": str(it.get("term", "") or ""),
                    "definition": str(it.get("definition", "") or ""),
                }
                for it in all_items
                if isinstance(it, dict)
            ]

        elif btype == "publications":
            bcopy["title_typst"] = str(blk.get("title", "Weitere Publikationen") or "Weitere Publikationen")
            items_typst = []
            for it in (blk.get("items") or []):
                if not isinstance(it, dict):
                    continue
                fmt_d = it.get("formatted_date") or it.get("date", "")
                clean_t = it.get("clean_title") or str(it.get("title", "")).strip().strip('"').strip('«').strip('»')
                raw_url = str(it.get("url", "")).strip()
                items_typst.append({
                    "title": clean_t,
                    "subtitle": str(it.get("subtitle", "") or ""),
                    "date": str(fmt_d or ""),
                    "formatted_date": str(fmt_d or ""),
                    "category": str(it.get("category", "") or ""),
                    "url": raw_url if (not raw_url or is_safe_url(raw_url, allow_fragment=False, allow_relative=True)) else "",
                    "enabled": bool(it.get("enabled", True)),
                })
            bcopy["items_typst"] = items_typst

        elif btype == "kpi_cards":
            enriched_cards: list[dict[str, Any]] = []
            for card in blk.get("cards", []):
                if not isinstance(card, dict):
                    continue
                pal = get_kpi_tone_palette(card.get("tone"))
                icon_id = str(card.get("icon", "") or "").strip()
                resolved_icon = ""
                if icon_id:
                    icon_svg = render_kpi_icon_svg(icon_id, stroke_color=pal["accent"], size_px=24)
                    if icon_svg:
                        resolved_icon = _materialize_svg_asset(work_dir, icon_svg, prefix="kpi_icon_")
                enriched_cards.append({
                    "icon": icon_id,
                    "resolved_icon": resolved_icon,
                    "label": str(card.get("label", "") or ""),
                    "value": str(card.get("value", "") or ""),
                    "subtext": str(card.get("subtext", "") or ""),
                    "tone": pal["id"],
                    "accent_hex": pal["accent"],
                    "tint_hex": pal["tint"],
                    "badge_hex": pal["badge"],
                    "border_hex": pal["border"],
                })
            bcopy["cards"] = enriched_cards

        enriched_blocks.append(bcopy)

    payload["blocks"] = _group_blocks_into_render_items(enriched_blocks)
    return payload


_SAFE_TEMPLATE_ID_RE = re.compile(r"^[a-z0-9_]{1,64}$")


def _resolve_safe_template_id(template_id: str | None) -> str:
    """Validiert template_id gegen Traversal/Sonderzeichen und prüft Existenz innerhalb von TEMPLATES_DIR."""
    raw = str(template_id or "").strip()
    if raw and _SAFE_TEMPLATE_ID_RE.match(raw) and not raw.startswith("_"):
        templates_root = TEMPLATES_DIR.resolve()
        candidate = (templates_root / raw).resolve()
        if candidate.is_relative_to(templates_root) and candidate.is_dir():
            if (candidate / "template.typ").exists() or (candidate / "template.html.j2").exists():
                return raw
    return "investment_focus"


def _get_template_typ_path(template_id: str) -> Path:
    safe_tpl_id = _resolve_safe_template_id(template_id)
    candidate = TEMPLATES_DIR / safe_tpl_id / "template.typ"
    if candidate.exists():
        return candidate
    return TEMPLATES_DIR / "investment_focus" / "template.typ"


def _ensure_typst_workspace(template_id: str) -> tuple[Path, Path]:
    """
    Synchronisiert gemeinsame Typst-Basismodule (`templates/_common/*.typ`), das
    angeforderte Template sowie das LUKB-Logo in das persistente Arbeitsverzeichnis `TYPST_CACHE_DIR`.
    Kopiert Dateien nur, wenn sie nicht existieren oder sich die Quell-mtime geändert hat,
    und invalidiert bei Template-Änderungen den `typst.Compiler`-Cache.
    Gibt (work_typ, TYPST_CACHE_DIR) zurück.
    """
    safe_tpl_id = _resolve_safe_template_id(template_id)
    with _COMPILER_LOCK:
        TYPST_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        common_changed = False
        tpl_changed = False

        common_src = TEMPLATES_DIR / "_common"
        if common_src.exists():
            common_dst = TYPST_CACHE_DIR / "_common"
            common_dst.mkdir(parents=True, exist_ok=True)
            for src_file in common_src.glob("*.typ"):
                dst_file = common_dst / src_file.name
                if not dst_file.exists() or src_file.stat().st_mtime > dst_file.stat().st_mtime:
                    _atomic_write_bytes(dst_file, src_file.read_bytes())
                    common_changed = True

        template_path = _get_template_typ_path(safe_tpl_id)
        tpl_folder_name = template_path.parent.name
        tpl_dst_dir = TYPST_CACHE_DIR / tpl_folder_name
        tpl_dst_dir.mkdir(parents=True, exist_ok=True)
        work_typ = tpl_dst_dir / "document.typ"
        if not work_typ.exists() or template_path.stat().st_mtime > work_typ.stat().st_mtime:
            _atomic_write_bytes(work_typ, template_path.read_bytes())
            tpl_changed = True

        if LUKB_LOGO_SVG_PATH.exists():
            logo_dst = TYPST_CACHE_DIR / "LUKB-Logo.svg"
            if not logo_dst.exists() or LUKB_LOGO_SVG_PATH.stat().st_mtime > logo_dst.stat().st_mtime:
                _atomic_write_bytes(logo_dst, LUKB_LOGO_SVG_PATH.read_bytes())

        if common_changed:
            invalidate_compiler_cache()
        elif tpl_changed:
            invalidate_compiler_cache(tpl_folder_name)

        return work_typ, TYPST_CACHE_DIR


def _get_font_paths() -> list[Path]:
    paths: list[Path] = []
    if FONTS_DIR.exists():
        paths.append(FONTS_DIR)
    return paths


def invalidate_compiler_cache(template_id: str | None = None) -> None:
    """Invalidiert den Typst.Compiler-Cache für ein Template oder alle Templates."""
    with _COMPILER_LOCK:
        if template_id:
            _COMPILER_CACHE.pop(_resolve_safe_template_id(template_id), None)
        else:
            _COMPILER_CACHE.clear()


def _get_or_create_compiler(template_id: str, work_typ: Path, root_dir: Path) -> typst.Compiler:
    """Holt eine wiederverwendbare Typst.Compiler-Instanz aus dem Cache oder initialisiert sie."""
    cache_key = work_typ.parent.name
    with _COMPILER_LOCK:
        compiler = _COMPILER_CACHE.get(cache_key)
        if compiler is None:
            compiler = typst.Compiler(
                input=work_typ,
                root=root_dir,
                font_paths=_get_font_paths(),
            )
            _COMPILER_CACHE[cache_key] = compiler
        return compiler


def _compile_typst(
    doc: ArticleDocument,
    output_format: str,
    interactive_links: bool = False,
    preloaded_assets: dict[str, dict[str, Any]] | None = None,
) -> bytes | list[bytes]:
    """Gemeinsame Typst-Kompilierungspipeline für PDF (`pdf`) und Seiten-SVGs (`svg`)."""
    work_typ, work_dir = _ensure_typst_workspace(doc.template_id)
    tpl_key = work_typ.parent.name
    tpl_lock = _get_template_lock(tpl_key)
    payload = _prepare_typst_payload(
        doc,
        work_dir,
        interactive_links=interactive_links,
        preloaded_assets=preloaded_assets,
    )
    article_json_str = json.dumps(payload, ensure_ascii=False)

    with tpl_lock:
        try:
            compiler = _get_or_create_compiler(doc.template_id, work_typ, work_dir)
            return compiler.compile(
                format=output_format,
                sys_inputs={"article_json": article_json_str},
            )
        except Exception as exc:
            logger.warning(
                f"Fehler im Typst.Compiler-Cache für {output_format.upper()} ({exc}), Fallback auf Einmal-Kompilierung."
            )
            invalidate_compiler_cache(doc.template_id)
            return typst.compile(
                input=work_typ,
                root=work_dir,
                format=output_format,
                font_paths=_get_font_paths(),
                sys_inputs={"article_json": article_json_str},
            )


def render_pdf_bytes(
    doc: ArticleDocument,
    interactive_links: bool = False,
    preloaded_assets: dict[str, dict[str, Any]] | None = None,
) -> bytes:
    """Kompiliert ein ArticleDocument mit der aktuellsten Typst-Engine zu einem PDF (bytes)."""
    pdf_bytes = _compile_typst(
        doc,
        "pdf",
        interactive_links=interactive_links,
        preloaded_assets=preloaded_assets,
    )
    if isinstance(pdf_bytes, list):
        if not pdf_bytes:
            raise RuntimeError("Typst lieferte kein PDF-Ergebnis.")
        return pdf_bytes[0]
    return pdf_bytes


def render_publication_package(doc: ArticleDocument, *, strict_pdf: bool = True) -> tuple[bytes | None, str]:
    """
    Rendert PDF und Web-HTML für einen Publikationsauftrag unter Verwendung
    desselben Marktdatenstands und einmalig vorgeladener Grafik-Assets.
    """
    preloaded_assets = _fetch_doc_asset_records(doc.blocks or [], article_id=doc.id)
    with publication_timeseries_snapshot(), publication_table_context():
        pdf_bytes: bytes | None = None
        try:
            pdf_bytes = render_pdf_bytes(doc, preloaded_assets=preloaded_assets)
        except Exception as exc:
            logger.exception("PDF-Rendering für Publikationspaket fehlgeschlagen (%s): %s", doc.id, exc)
            if strict_pdf:
                raise
            pdf_bytes = None
        web_html = render_web_html(doc, preloaded_assets=preloaded_assets)
    return pdf_bytes, web_html


def render_preview_pdf_base64(doc: ArticleDocument) -> str:
    """Kompiliert ein ArticleDocument in-memory zu einem interaktiven Vorschau-PDF (Base64)."""
    pdf_bytes = render_pdf_bytes(doc, interactive_links=True)
    return base64.b64encode(pdf_bytes).decode("ascii")


def render_preview_svg_pages(doc: ArticleDocument) -> list[str]:
    """
    Kompiliert ein ArticleDocument in-memory zu einer Liste von SVG-Strings (eine SVG pro PDF-Seite).
    Nutzt eine langlebige `typst.Compiler`-Instanz mit persistentem Rust-Cache für maximale Geschwindigkeit.
    """
    compiled = _compile_typst(doc, "svg")
    pages_bytes = [compiled] if isinstance(compiled, bytes) else list(compiled)
    return [p.decode("utf-8") for p in pages_bytes]


_INLINE_FOOTNOTE_RE = re.compile(r"<footnote\b[^>]*>(.*?)</footnote\s*>", re.IGNORECASE | re.DOTALL)
_VOID_HTML_TAGS = frozenset({"br", "hr", "img", "input", "meta", "link"})


def _is_safe_web_url(url: str) -> bool:
    return is_safe_url(url, allow_fragment=True, allow_relative=True)


class _InlineLinkNormalizer(HTMLParser):
    """Normalisiert <a href>-Elemente via HTMLParser (ohne Tag-Regex)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.parts: list[str] = []

    def _render_start(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool = False) -> None:
        t = tag.lower()
        if t == "a":
            norm_attrs: list[str] = []
            for k, v in attrs:
                key = (k or "").strip().lower()
                if not key or key.startswith("on") or key in ("target", "rel"):
                    continue
                val = v or ""
                if key == "href":
                    decoded = html.unescape(val).strip()
                    val = decoded if _is_safe_web_url(decoded) else "#"
                norm_attrs.append(f'{key}="{html.escape(val, quote=True)}"')
            norm_attrs.append('target="_blank"')
            norm_attrs.append('rel="noopener noreferrer"')
            attr_str = (" " + " ".join(norm_attrs)) if norm_attrs else ""
            self.parts.append(f"<{tag}{attr_str}>")
            return

        out_attrs: list[str] = []
        for k, v in attrs:
            key = (k or "").strip()
            if not key:
                continue
            if v is None:
                out_attrs.append(key)
            else:
                out_attrs.append(f'{key}="{html.escape(v, quote=True)}"')
        attr_str = (" " + " ".join(out_attrs)) if out_attrs else ""
        suffix = " /" if (self_closing and t not in _VOID_HTML_TAGS) else ""
        self.parts.append(f"<{tag}{attr_str}{suffix}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._render_start(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._render_start(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if data:
            self.parts.append(data)

    def handle_entityref(self, name: str) -> None:
        self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.parts.append(f"&#{name};")


def _normalize_inline_links_html(html_str: str) -> str:
    """Stellt sicher, dass alle <a>-Links sichere URL-Schemas sowie target='_blank' und rel='noopener noreferrer' tragen."""
    if not html_str or "<a" not in html_str.lower():
        return html_str
    parser = _InlineLinkNormalizer()
    try:
        parser.feed(html_str)
        parser.close()
        return "".join(parser.parts)
    except Exception:
        return html.escape(re.sub(r"<[^>]+>", " ", html_str))


def _format_web_table_cell_html(val: str) -> str:
    """Bereinigt Tabellenzellen-Inhalt sicher für Inline-HTML-Ausgabe im Web-Template."""
    if not val:
        return ""
    if not re.search(r"</?[a-zA-Z][^>]*>", val):
        return str(_markup_escape(bind_number_units(val)))
    norm = val.replace("\r\n", "\n").replace("\n", "<br>")
    norm = re.sub(r"</(?:p|div)>\s*<(?:p|div)\b[^>]*>", "<br>", norm, flags=re.IGNORECASE)
    norm = re.sub(r"</?(?:p|div)\b[^>]*>", "", norm, flags=re.IGNORECASE)
    sanitized = sanitize_richtext_html(norm)
    return bind_number_units_html(_normalize_inline_links_html(sanitized))


def _transform_web_inline_footnotes(blocks: list[dict[str, Any]]) -> list[dict[str, str]]:
    """
    Ersetzt Inline-`<footnote>...</footnote>`-Tags in RichText- und Callout-Blöcken durch
    nummerierte, klickbare Hochzahlen (`<sup class="lukb-fn-ref" id="fnref-1"><a href="#fn-1">[1]</a></sup>`)
    und sammelt die Fussnotentexte chronologisch ein.
    Falls ein `footnotes`-Block im Artikel existiert, werden die Inline-Fussnoten dort ergänzt;
    andernfalls werden sie als `auto_footnotes` am Artikelende ausgegeben.
    """
    collected: list[dict[str, str]] = []
    counter = 0

    def _replace_in_html(raw_html: str) -> str:
        nonlocal counter
        if not raw_html or "<footnote" not in raw_html.lower():
            return raw_html

        def _fn_repl(m: re.Match[str]) -> str:
            nonlocal counter
            counter += 1
            inner_raw = m.group(1) or ""
            plain_text = html.unescape(re.sub(r"<[^>]+>", " ", inner_raw)).strip()
            num_str = str(counter)
            collected.append({"num": num_str, "text": plain_text})
            esc_title = html.escape(plain_text, quote=True)
            return (
                f'<sup class="lukb-fn-ref" id="fnref-{num_str}">'
                f'<a href="#fn-{num_str}" title="{esc_title}">[{num_str}]</a>'
                f"</sup>"
            )

        return _INLINE_FOOTNOTE_RE.sub(_fn_repl, raw_html)

    has_footnotes_block = False
    for blk in blocks:
        btype = blk.get("type")
        if btype in ("richtext", "callout"):
            blk["html"] = _replace_in_html(sanitize_richtext_html(blk.get("html", "")))
        elif btype == "media_text":
            blk["html"] = _replace_in_html(sanitize_richtext_html(blk.get("html", "")))
            if blk.get("aside_html"):
                blk["aside_html"] = _replace_in_html(sanitize_richtext_html(blk.get("aside_html", "")))
        elif btype == "footnotes":
            has_footnotes_block = True

    if not collected:
        return []

    if has_footnotes_block:
        for blk in blocks:
            if blk.get("type") == "footnotes":
                existing_items = list(blk.get("items") or [])
                existing_texts = {str(it.get("text") or "").strip() for it in existing_items}
                for fn in collected:
                    if fn["text"] and fn["text"] not in existing_texts:
                        existing_items.append(fn)
                        existing_texts.add(fn["text"])
                blk["items"] = existing_items
                break
        return []

    return collected


def render_web_html(
    doc: ArticleDocument,
    preloaded_assets: dict[str, dict[str, Any]] | None = None,
) -> str:
    """
    Rendert ein ArticleDocument als eigenständiges, responsives HTML5-Dokument
    inkl. eingebetteter Data-URI-Grafiken aus der MSSQL-Datenbank.
    """
    payload = _prepare_common_article_payload(doc)
    raw_blocks = payload.get("blocks", [])
    payload["auto_footnotes"] = _transform_web_inline_footnotes(raw_blocks)
    for fn in payload["auto_footnotes"]:
        if fn.get("text"):
            fn["text"] = bind_number_units(fn["text"])
    asset_records = preloaded_assets if preloaded_assets is not None else _fetch_doc_asset_records(raw_blocks, article_id=doc.id)
    asset_uri_cache: dict[str, str] = {}
    for blk in raw_blocks:
        if blk.get("type") in ("richtext", "callout"):
            blk["html"] = bind_number_units_html(_normalize_inline_links_html(blk.get("html", "")))
        elif blk.get("type") == "table":
            for row in blk.get("rows", []) or []:
                if isinstance(row, dict):
                    for k, v in list(row.items()):
                        if v is not None and str(v):
                            row[k] = _format_web_table_cell_html(str(v))
        elif blk.get("type") in ("figure", "map"):
            blk["data_uri"] = _resolve_figure_data_uri(blk.get("asset_id", ""), asset_records, asset_uri_cache)
        elif blk.get("type") in ("db_chart", "custom_chart"):
            blk["data_uri"] = _render_chart_data_uri(blk, doc.metadata.publication_date, template_id=doc.template_id)
        elif blk.get("type") == "media_text":
            blk["html"] = bind_number_units_html(_normalize_inline_links_html(blk.get("html", "")))
            if blk.get("aside_html"):
                blk["aside_html"] = bind_number_units_html(_normalize_inline_links_html(blk.get("aside_html", "")))
            media = blk.get("media") if isinstance(blk.get("media"), dict) else {}
            mtype = blk.get("media_type") or media.get("type") or "figure"
            media["type"] = mtype
            if mtype == "table":
                for row in media.get("rows", []) or []:
                    if isinstance(row, dict):
                        for k, v in list(row.items()):
                            if v is not None and str(v):
                                row[k] = _format_web_table_cell_html(str(v))
            if mtype == "figure":
                media["data_uri"] = _resolve_figure_data_uri(media.get("asset_id", ""), asset_records, asset_uri_cache)
            elif mtype in ("db_chart", "custom_chart"):
                media["data_uri"] = _render_chart_data_uri(media, doc.metadata.publication_date, template_id=doc.template_id)
            blk["media"] = media
        elif blk.get("type") == "kpi_cards":
            web_cards: list[dict[str, Any]] = []
            for card in blk.get("cards", []):
                if not isinstance(card, dict):
                    continue
                pal = get_kpi_tone_palette(card.get("tone"))
                icon_id = str(card.get("icon", "") or "").strip()
                icon_svg = render_kpi_icon_svg(icon_id, stroke_color=pal["accent"], size_px=20) if icon_id else ""
                web_cards.append({
                    **card,
                    "tone": pal["id"],
                    "palette": pal,
                    "icon_svg": icon_svg,
                })
            blk["cards"] = web_cards

    payload["blocks"] = _group_blocks_into_render_items(payload.get("blocks", []))

    global _LOGO_DATA_URI_CACHE
    with _LOGO_CACHE_LOCK:
        if _LOGO_DATA_URI_CACHE is None and LUKB_LOGO_SVG_PATH.exists():
            b64_logo = base64.b64encode(LUKB_LOGO_SVG_PATH.read_bytes()).decode("ascii")
            _LOGO_DATA_URI_CACHE = f"data:image/svg+xml;base64,{b64_logo}"
        logo_data_uri = _LOGO_DATA_URI_CACHE or ""

    safe_tpl_id = _resolve_safe_template_id(doc.template_id)
    tpl_name = f"{safe_tpl_id}/template.html.j2"
    try:
        tpl = _jinja_env.get_template(tpl_name)
    except jinja2.TemplateNotFound:
        safe_tpl_id = "investment_focus"
        tpl = _jinja_env.get_template("investment_focus/template.html.j2")

    return tpl.render(article=payload, template_mode=safe_tpl_id, logo_data_uri=logo_data_uri)


from services.docx_renderer import render_docx_bytes  # noqa: F401, E402
