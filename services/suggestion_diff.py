"""
services/suggestion_diff.py
===========================
Berechnet strukturierte Diffs (Metadaten, Blöcke, Reihenfolge, Wort-Diff) und
3-Wege-Konflikte zwischen Basis-Snapshot, Änderungsvorschlag und aktuellem Entwurf.
"""

from __future__ import annotations

import copy
import difflib
import html
import re
from typing import Any

from schemas.article import ArticleDocument


class SuggestionConflictError(Exception):
    """Wird ausgelöst, wenn der Hauptentwurf am selben Block/Feld zwischenzeitlich geändert wurde."""

    def __init__(self, target_key: str, message: str = "") -> None:
        self.target_key = target_key
        super().__init__(message or f"Konflikt bei '{target_key}': Hauptentwurf wurde zwischenzeitlich geändert.")


METADATA_FIELD_LABELS: dict[str, str] = {
    "title": "Gesamttitel",
    "subtitle": "Dachzeile / Untertitel",
    "lead": "Lead / Management Summary",
    "category": "Rubrik / Kategorie",
    "header_series": "Kopfzeile oben rechts",
    "publication_date": "Publikationsdatum",
    "authors": "Autoren",
    "tags": "Themen-Tags",
    "disclaimer": "Rechtlicher Hinweis",
}

TEXT_METADATA_FIELDS = frozenset({"title", "subtitle", "lead", "disclaimer"})

BLOCK_TYPE_LABELS: dict[str, str] = {
    "heading": "Überschrift",
    "richtext": "Text-Absatz",
    "figure": "Grafik",
    "map": "Karte",
    "db_chart": "DB-Chart",
    "custom_chart": "Daten-Chart",
    "table": "Tabelle",
    "callout": "Kernaussagen-Box",
    "box_start": "Textbox Start",
    "box_end": "Textbox Ende",
    "grid_start": "Grid Start",
    "grid_end": "Grid Ende",
    "spacer": "Abstand",
    "colbreak": "Umbruch",
    "quote": "Zitat",
    "divider": "Trennlinie",
    "footnotes": "Fussnoten",
    "glossary": "Glossar",
    "publications": "Weitere Publikationen",
    "media_text": "Media & Text",
    "kpi_cards": "KPI-Karten",
}


def _html_to_plain_text(raw_html: str) -> str:
    """Konvertiert RichText-HTML verlustarm in lesbaren Plain-Text für den Wort-Diff."""
    if not raw_html:
        return ""
    s = str(raw_html)
    s = re.sub(r"<\s*br\s*/?\s*>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"</\s*(p|li|div|h[1-6]|tr)\s*>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"<\s*li\b[^>]*>", "• ", s, flags=re.IGNORECASE)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def compute_word_diff_html(old_text: str, new_text: str, *, is_html: bool = False) -> str:
    """Erstellt einen XSS-sicheren Wort-Diff mit <del class="lukb-diff-del"> und <ins class="lukb-diff-ins">."""
    old_plain = _html_to_plain_text(old_text) if is_html else str(old_text or "")
    new_plain = _html_to_plain_text(new_text) if is_html else str(new_text or "")

    if old_plain == new_plain:
        return html.escape(new_plain).replace("\n", "<br>")

    old_tokens = re.findall(r"\S+|\s+", old_plain)
    new_tokens = re.findall(r"\S+|\s+", new_plain)
    sm = difflib.SequenceMatcher(None, old_tokens, new_tokens, autojunk=False)

    parts: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        old_chunk = html.escape("".join(old_tokens[i1:i2])).replace("\n", "<br>")
        new_chunk = html.escape("".join(new_tokens[j1:j2])).replace("\n", "<br>")
        if tag == "equal":
            parts.append(new_chunk)
        elif tag == "delete":
            if old_chunk:
                parts.append(f'<del class="lukb-diff-del">{old_chunk}</del>')
        elif tag == "insert":
            if new_chunk:
                parts.append(f'<ins class="lukb-diff-ins">{new_chunk}</ins>')
        elif tag == "replace":
            if old_chunk:
                parts.append(f'<del class="lukb-diff-del">{old_chunk}</del>')
            if new_chunk:
                parts.append(f'<ins class="lukb-diff-ins">{new_chunk}</ins>')
    return "".join(parts)


def _format_meta_value(field: str, val: Any) -> str:
    if field == "authors" and isinstance(val, list):
        return ", ".join(
            f"{a.get('name', '')} ({a.get('role', '')})".strip(" ()")
            for a in val
            if isinstance(a, dict) and (a.get("name") or a.get("role"))
        ) or "—"
    if field == "tags" and isinstance(val, list):
        return ", ".join(str(t) for t in val if str(t).strip()) or "—"
    return str(val or "—")


def _summarize_block_changes(old_blk: dict[str, Any], new_blk: dict[str, Any]) -> tuple[str, list[str]]:
    """Erstellt für einen geänderten Block entweder ein Wort-Diff-HTML oder strukturierte Änderungshinweise."""
    btype = new_blk.get("type") or old_blk.get("type") or "richtext"
    diff_html = ""
    details: list[str] = []

    if btype == "richtext":
        diff_html = compute_word_diff_html(old_blk.get("html", ""), new_blk.get("html", ""), is_html=True)
    elif btype == "heading":
        if old_blk.get("level") != new_blk.get("level"):
            details.append(f"Ebene: H{old_blk.get('level', 2)} → H{new_blk.get('level', 2)}")
        diff_html = compute_word_diff_html(old_blk.get("text", ""), new_blk.get("text", ""), is_html=False)
    elif btype == "callout":
        if old_blk.get("title", "") != new_blk.get("title", ""):
            details.append(f"Titel: «{old_blk.get('title', '')}» → «{new_blk.get('title', '')}»")
        diff_html = compute_word_diff_html(old_blk.get("html", ""), new_blk.get("html", ""), is_html=True)
    elif btype == "quote":
        old_quote = old_blk.get("quote", old_blk.get("text", ""))
        new_quote = new_blk.get("quote", new_blk.get("text", ""))
        diff_html = compute_word_diff_html(old_quote, new_quote, is_html=False)
        if old_blk.get("author", "") != new_blk.get("author", "") or old_blk.get("source", "") != new_blk.get("source", ""):
            details.append("Autor/Quelle angepasst")
    elif btype == "media_text":
        if old_blk.get("title", "") != new_blk.get("title", ""):
            details.append(f"Titel: «{old_blk.get('title', '')}» → «{new_blk.get('title', '')}»")
        if old_blk.get("html", "") != new_blk.get("html", ""):
            diff_html = compute_word_diff_html(old_blk.get("html", ""), new_blk.get("html", ""), is_html=True)
        if old_blk.get("aside_html", "") != new_blk.get("aside_html", ""):
            details.append("Seitenspalte/Produkttext angepasst")
        if old_blk.get("media") != new_blk.get("media"):
            details.append("Medium/Chart aktualisiert")
        if old_blk.get("media_position") != new_blk.get("media_position"):
            details.append("Medien-Position geändert")
    elif btype == "table":
        if old_blk.get("title", "") != new_blk.get("title", ""):
            details.append(f"Tabellentitel: «{old_blk.get('title', '')}» → «{new_blk.get('title', '')}»")
        if old_blk.get("columns") != new_blk.get("columns"):
            details.append("Spaltenköpfe/-definition geändert")
        if old_blk.get("rows") != new_blk.get("rows"):
            old_r = len(old_blk.get("rows") or [])
            new_r = len(new_blk.get("rows") or [])
            details.append(f"Tabellenzeilen geändert ({old_r} → {new_r} Zeilen)")
        if old_blk.get("source", "") != new_blk.get("source", ""):
            details.append("Quellenangabe angepasst")
    elif btype == "kpi_cards":
        if old_blk.get("title", "") != new_blk.get("title", ""):
            details.append(f"Titel: «{old_blk.get('title', '')}» → «{new_blk.get('title', '')}»")
        old_cards = old_blk.get("cards") or []
        new_cards = new_blk.get("cards") or []
        details.append(f"KPI-Karten angepasst ({len(old_cards)} → {len(new_cards)} Karten)")
    elif btype in ("db_chart", "custom_chart"):
        for k, lbl in (("title", "Titel"), ("subtitle", "Untertitel"), ("source", "Quelle"), ("tickers", "Ticker"), ("chart_type", "Diagrammtyp"), ("series", "Datenreihen")):
            if old_blk.get(k) != new_blk.get(k):
                details.append(f"{lbl} geändert")
        if not details:
            details.append("Chart-Konfiguration angepasst")
    elif btype in ("figure", "map"):
        if old_blk.get("title", "") != new_blk.get("title", ""):
            details.append(f"Titel: «{old_blk.get('title', '')}» → «{new_blk.get('title', '')}»")
        if old_blk.get("asset_id") != new_blk.get("asset_id"):
            details.append("Grafik-Datei ausgetauscht")
        if old_blk.get("caption", "") != new_blk.get("caption", ""):
            details.append(f"Bildlegende: «{old_blk.get('caption', '')}» → «{new_blk.get('caption', '')}»")
        if old_blk.get("source", "") != new_blk.get("source", ""):
            details.append("Quelle geändert")
    else:
        for k in new_blk:
            if k in ("id", "type"):
                continue
            if old_blk.get(k) != new_blk.get(k):
                details.append(f"Feld «{k}» geändert")

    if not diff_html and not details:
        details.append("Blockeigenschaften geändert")
    return diff_html, details


def _block_preview_text(blk: dict[str, Any]) -> str:
    btype = blk.get("type", "")
    if btype == "heading":
        return str(blk.get("text") or "").strip()
    if btype in ("richtext", "callout", "media_text"):
        txt = _html_to_plain_text(blk.get("html", ""))
        return txt[:180] + ("…" if len(txt) > 180 else "")
    if btype == "quote":
        return str(blk.get("quote") or blk.get("text") or "")[:180]
    if btype in ("table", "db_chart", "custom_chart", "figure", "map", "glossary", "footnotes", "publications", "kpi_cards"):
        return str(blk.get("title") or blk.get("caption") or BLOCK_TYPE_LABELS.get(btype, btype))
    return BLOCK_TYPE_LABELS.get(btype, btype)


def _find_anchor_prev_id(proposed_blocks: list[dict[str, Any]], idx: int, valid_ids: set[str]) -> str | None:
    """Sucht die nächstvorherige Block-ID in proposed_blocks, die im Ziel-Dokument existiert."""
    for i in range(idx - 1, -1, -1):
        bid = proposed_blocks[i].get("id")
        if bid and bid in valid_ids:
            return str(bid)
    return None


def _find_anchor_next_id(proposed_blocks: list[dict[str, Any]], idx: int, valid_ids: set[str]) -> str | None:
    """Sucht die nächstfolgende Block-ID in proposed_blocks, die im Ziel-Dokument existiert."""
    for i in range(idx + 1, len(proposed_blocks)):
        bid = proposed_blocks[i].get("id")
        if bid and bid in valid_ids:
            return str(bid)
    return None


def compute_suggestion_diff(
    base_doc: ArticleDocument,
    proposed_doc: ArticleDocument,
    current_doc: ArticleDocument,
    decisions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Erzeugt den vollständigen Diff-Bericht eines Vorschlags gegen Basis & aktuellen Entwurf.
    Bereits entschiedene oder im Hauptentwurf identisch vorliegende Punkte werden getrennt geführt.
    """
    dec_map = decisions if isinstance(decisions, dict) else {}
    base_d = base_doc.model_dump()
    prop_d = proposed_doc.model_dump()
    curr_d = current_doc.model_dump()

    items: list[dict[str, Any]] = []

    # 1. Template-Änderung
    if prop_d["template_id"] != base_d["template_id"]:
        tkey = "template_id"
        if curr_d["template_id"] != prop_d["template_id"] and tkey not in dec_map:
            has_conflict = curr_d["template_id"] != base_d["template_id"]
            items.append(
                {
                    "key": tkey,
                    "kind": "meta",
                    "field": "template_id",
                    "label": "Dokumenten-Template",
                    "action": "modified",
                    "old_text": str(curr_d["template_id"]),
                    "new_text": str(prop_d["template_id"]),
                    "diff_html": compute_word_diff_html(str(curr_d["template_id"]), str(prop_d["template_id"])),
                    "has_conflict": has_conflict,
                }
            )

    # 2. Metadaten-Felder
    base_meta = base_d.get("metadata") or {}
    prop_meta = prop_d.get("metadata") or {}
    curr_meta = curr_d.get("metadata") or {}
    for field, label in METADATA_FIELD_LABELS.items():
        if prop_meta.get(field) == base_meta.get(field):
            continue
        mkey = f"meta:{field}"
        if mkey in dec_map:
            continue
        if curr_meta.get(field) == prop_meta.get(field):
            continue
        has_conflict = curr_meta.get(field) != base_meta.get(field)
        old_str = _format_meta_value(field, curr_meta.get(field))
        new_str = _format_meta_value(field, prop_meta.get(field))
        diff_html = (
            compute_word_diff_html(old_str, new_str, is_html=False)
            if field in TEXT_METADATA_FIELDS
            else f'<del class="lukb-diff-del">{html.escape(old_str)}</del> → <ins class="lukb-diff-ins">{html.escape(new_str)}</ins>'
        )
        items.append(
            {
                "key": mkey,
                "kind": "meta",
                "field": field,
                "label": label,
                "action": "modified",
                "old_text": old_str,
                "new_text": new_str,
                "diff_html": diff_html,
                "has_conflict": has_conflict,
            }
        )

    # 3. Blöcke (ID-basiert)
    base_blocks = [b for b in (base_d.get("blocks") or []) if isinstance(b, dict) and b.get("id")]
    prop_blocks = [b for b in (prop_d.get("blocks") or []) if isinstance(b, dict) and b.get("id")]
    curr_blocks = [b for b in (curr_d.get("blocks") or []) if isinstance(b, dict) and b.get("id")]

    base_by_id = {b["id"]: b for b in base_blocks}
    prop_by_id = {b["id"]: b for b in prop_blocks}
    curr_by_id = {b["id"]: b for b in curr_blocks}
    curr_id_set = set(curr_by_id.keys())

    # 3a. Geänderte und neu hinzugefügte Blöcke in Reihenfolge des Vorschlags
    for idx, p_blk in enumerate(prop_blocks):
        bid = p_blk["id"]
        bkey = f"block:{bid}"
        if bkey in dec_map:
            continue
        btype = p_blk.get("type", "richtext")
        label = BLOCK_TYPE_LABELS.get(btype, btype)

        if bid not in base_by_id:
            # Neu eingefügter Block
            if bid in curr_by_id and curr_by_id[bid] == p_blk:
                continue
            anchor_prev_id = _find_anchor_prev_id(prop_blocks, idx, curr_id_set)
            items.append(
                {
                    "key": bkey,
                    "kind": "block",
                    "block_id": bid,
                    "block_type": btype,
                    "label": label,
                    "action": "added",
                    "anchor_prev_id": anchor_prev_id,
                    "proposed_block": p_blk,
                    "preview_text": _block_preview_text(p_blk),
                    "diff_html": "",
                    "details": [f"Neuer Block ({label})"],
                    "has_conflict": bid in curr_by_id,
                }
            )
        else:
            b_blk = base_by_id[bid]
            if p_blk == b_blk:
                continue
            c_blk = curr_by_id.get(bid)
            if c_blk == p_blk:
                continue
            has_conflict = c_blk is None or c_blk != b_blk
            ref_old = c_blk if c_blk is not None else b_blk
            diff_html, details = _summarize_block_changes(ref_old, p_blk)
            items.append(
                {
                    "key": bkey,
                    "kind": "block",
                    "block_id": bid,
                    "block_type": btype,
                    "label": label,
                    "action": "modified",
                    "proposed_block": p_blk,
                    "current_block": c_blk,
                    "preview_text": _block_preview_text(p_blk),
                    "diff_html": diff_html,
                    "details": details,
                    "has_conflict": has_conflict,
                }
            )

    # 3b. Gelöschte Blöcke
    for b_blk in base_blocks:
        bid = b_blk["id"]
        bkey = f"block:{bid}"
        if bkey in dec_map or bid in prop_by_id:
            continue
        c_blk = curr_by_id.get(bid)
        if c_blk is None:
            # Im aktuellen Entwurf bereits nicht mehr vorhanden
            continue
        has_conflict = c_blk != b_blk
        btype = c_blk.get("type", "richtext")
        items.append(
            {
                "key": bkey,
                "kind": "block",
                "block_id": bid,
                "block_type": btype,
                "label": BLOCK_TYPE_LABELS.get(btype, btype),
                "action": "deleted",
                "current_block": c_blk,
                "preview_text": _block_preview_text(c_blk),
                "diff_html": "",
                "details": ["Block zum Löschen vorgeschlagen"],
                "has_conflict": has_conflict,
            }
        )

    # 3c. Reihenfolge-Änderung gemeinsamer Blöcke
    if "order" not in dec_map:
        common_ids = (
            {b["id"] for b in base_blocks}
            & {b["id"] for b in prop_blocks}
            & {b["id"] for b in curr_blocks}
        )
        common_base_order = [b["id"] for b in base_blocks if b["id"] in common_ids]
        common_prop_order = [b["id"] for b in prop_blocks if b["id"] in common_ids]
        if common_base_order != common_prop_order:
            common_curr_order = [b["id"] for b in curr_blocks if b["id"] in common_ids]
            if common_curr_order != common_prop_order:
                items.append(
                    {
                        "key": "order",
                        "kind": "order",
                        "label": "Block-Reihenfolge",
                        "action": "moved",
                        "diff_html": "",
                        "details": ["Reihenfolge der Inhaltsblöcke wurde verschoben"],
                        "has_conflict": common_curr_order != common_base_order,
                    }
                )

    return {
        "open_count": len(items),
        "conflict_count": sum(1 for it in items if it.get("has_conflict")),
        "items": items,
    }


def apply_suggestion_item(
    current_doc: ArticleDocument,
    base_doc: ArticleDocument,
    proposed_doc: ArticleDocument,
    target_key: str,
    *,
    force_overwrite: bool = False,
) -> ArticleDocument:
    """
    Übernimmt genau eine Änderung (`meta:<field>`, `template_id`, `block:<id>`, `order`)
    in eine Kopie von `current_doc`.
    """
    curr_d = copy.deepcopy(current_doc.model_dump())
    base_d = base_doc.model_dump()
    prop_d = proposed_doc.model_dump()

    if target_key == "template_id":
        if not force_overwrite and curr_d["template_id"] != base_d["template_id"] and curr_d["template_id"] != prop_d["template_id"]:
            raise SuggestionConflictError(target_key)
        curr_d["template_id"] = prop_d["template_id"]
        return ArticleDocument.model_validate(curr_d)

    if target_key.startswith("meta:"):
        field = target_key.split(":", 1)[1]
        if field not in METADATA_FIELD_LABELS:
            raise ValueError(f"Unbekanntes Metadaten-Feld: {field}")
        curr_val = curr_d["metadata"].get(field)
        base_val = base_d["metadata"].get(field)
        prop_val = prop_d["metadata"].get(field)
        if not force_overwrite and curr_val != base_val and curr_val != prop_val:
            raise SuggestionConflictError(target_key)
        curr_d["metadata"][field] = copy.deepcopy(prop_val)
        return ArticleDocument.model_validate(curr_d)

    if target_key.startswith("block:"):
        bid = target_key.split(":", 1)[1]
        base_by_id = {b["id"]: b for b in base_d.get("blocks", []) if isinstance(b, dict) and b.get("id")}
        prop_blocks = [b for b in prop_d.get("blocks", []) if isinstance(b, dict) and b.get("id")]
        prop_by_id = {b["id"]: b for b in prop_blocks}
        curr_blocks = [b for b in curr_d.get("blocks", []) if isinstance(b, dict) and b.get("id")]
        curr_idx_by_id = {b["id"]: idx for idx, b in enumerate(curr_blocks)}

        if bid in prop_by_id and bid not in base_by_id:
            # Hinzufügen
            if bid in curr_idx_by_id:
                if not force_overwrite and curr_blocks[curr_idx_by_id[bid]] != prop_by_id[bid]:
                    raise SuggestionConflictError(target_key)
                curr_blocks[curr_idx_by_id[bid]] = copy.deepcopy(prop_by_id[bid])
            else:
                prop_idx = next(i for i, b in enumerate(prop_blocks) if b["id"] == bid)
                curr_ids_set = set(curr_idx_by_id.keys())
                anchor_prev = _find_anchor_prev_id(prop_blocks, prop_idx, curr_ids_set)
                if anchor_prev in curr_idx_by_id:
                    insert_pos = curr_idx_by_id[anchor_prev] + 1
                else:
                    anchor_next = _find_anchor_next_id(prop_blocks, prop_idx, curr_ids_set)
                    insert_pos = curr_idx_by_id[anchor_next] if anchor_next in curr_idx_by_id else len(curr_blocks)
                curr_blocks.insert(insert_pos, copy.deepcopy(prop_by_id[bid]))
        elif bid in base_by_id and bid not in prop_by_id:
            # Löschen
            if bid in curr_idx_by_id:
                c_blk = curr_blocks[curr_idx_by_id[bid]]
                if not force_overwrite and c_blk != base_by_id[bid]:
                    raise SuggestionConflictError(target_key)
                curr_blocks.pop(curr_idx_by_id[bid])
        elif bid in base_by_id and bid in prop_by_id:
            # Modifizieren
            if bid not in curr_idx_by_id:
                if not force_overwrite:
                    raise SuggestionConflictError(target_key, "Block wurde im Hauptentwurf bereits gelöscht.")
                curr_blocks.append(copy.deepcopy(prop_by_id[bid]))
            else:
                idx = curr_idx_by_id[bid]
                c_blk = curr_blocks[idx]
                if not force_overwrite and c_blk != base_by_id[bid] and c_blk != prop_by_id[bid]:
                    raise SuggestionConflictError(target_key)
                curr_blocks[idx] = copy.deepcopy(prop_by_id[bid])
        else:
            raise ValueError(f"Block '{bid}' im Vorschlag nicht gefunden.")

        curr_d["blocks"] = curr_blocks
        return ArticleDocument.model_validate(curr_d)

    if target_key == "order":
        base_ids = [b["id"] for b in base_d.get("blocks", []) if isinstance(b, dict) and b.get("id")]
        prop_ids = [b["id"] for b in prop_d.get("blocks", []) if isinstance(b, dict) and b.get("id")]
        curr_blocks = [b for b in curr_d.get("blocks", []) if isinstance(b, dict) and b.get("id")]
        curr_by_id = {b["id"]: b for b in curr_blocks}
        curr_ids = [b["id"] for b in curr_blocks]

        common_ids = set(base_ids) & set(prop_ids) & set(curr_ids)
        common_base = [bid for bid in base_ids if bid in common_ids]
        common_curr = [bid for bid in curr_ids if bid in common_ids]
        if not force_overwrite and common_curr != common_base:
            raise SuggestionConflictError(target_key, "Block-Reihenfolge wurde im Hauptentwurf ebenfalls geändert.")

        new_blocks: list[dict[str, Any]] = []
        used: set[str] = set()
        for bid in prop_ids:
            if bid in curr_by_id and bid not in used:
                new_blocks.append(curr_by_id[bid])
                used.add(bid)
        # Zusätzliche Blöcke im aktuellen Entwurf möglichst nahe am ursprünglichen Vorgänger belassen
        for idx, blk in enumerate(curr_blocks):
            bid = blk["id"]
            if bid in used:
                continue
            prev_placed_idx = None
            for p_i in range(idx - 1, -1, -1):
                prev_id = curr_blocks[p_i]["id"]
                if prev_id in used:
                    prev_placed_idx = next((n_i for n_i, nb in enumerate(new_blocks) if nb["id"] == prev_id), None)
                    break
            if prev_placed_idx is not None:
                new_blocks.insert(prev_placed_idx + 1, blk)
            else:
                new_blocks.append(blk)
            used.add(bid)
        curr_d["blocks"] = new_blocks
        return ArticleDocument.model_validate(curr_d)

    raise ValueError(f"Unbekannter Änderungsschlüssel: {target_key}")


def build_preview_doc_with_suggestion(
    current_doc: ArticleDocument,
    base_doc: ArticleDocument,
    proposed_doc: ArticleDocument,
    decisions: dict[str, Any] | None = None,
) -> ArticleDocument:
    """
    Erzeugt ein temporäres ArticleDocument mit allen noch offenen Änderungspunkten des Vorschlags
    für den Vorschau-Toggle (PDF/HTML-Testrender vor Annahme).
    """
    diff = compute_suggestion_diff(base_doc, proposed_doc, current_doc, decisions=decisions)
    working = current_doc
    for it in diff["items"]:
        try:
            working = apply_suggestion_item(
                working,
                base_doc,
                proposed_doc,
                it["key"],
                force_overwrite=True,
            )
        except Exception:
            continue
    return working
