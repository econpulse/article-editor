"""
services/table_data.py
======================
Datenbankgestützte Tabellenzellen (`cell_bindings` in TableBlock):
- Lädt pro Ticker ausschließlich den letzten verfügbaren Wert aus `ts_db`.
- Stichtagslogik:
  * Publizierte Artikel (`status == "published"` oder Publikationspaket-Rendering):
    Max-Datum = `publication_date`.
  * Entwürfe / Review (`status != "published"`):
    Tatsächlich letzter verfügbarer Wert (`max_date=None`).
- Formatiert Zahlenwerte mit Schweizer Tausendertrennzeichen (`'`) als Standard,
  konfigurierbaren Nachkommastellen sowie Präfix-/Suffix-Einheiten.
- Fehlende oder ungültige Werte werden als `#NA` dargestellt.
"""

from __future__ import annotations

import contextlib
import contextvars
import math
from datetime import date
from typing import Any, Iterator

from database.repository import query_latest_timeseries_values

_FORCE_PUBLICATION_CUTOFF_VAR: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "lukb_force_table_publication_cutoff", default=False
)
_LATEST_VALUES_SNAPSHOT_VAR: contextvars.ContextVar[dict[str, dict[str, Any]] | None] = contextvars.ContextVar(
    "lukb_table_latest_values_snapshot", default=None
)


@contextlib.contextmanager
def publication_table_context() -> Iterator[None]:
    """
    Aktiviert für den umschlossenen Rendering-Kontext (z.B. `render_publication_package`)
    zwingend die Stichtagsbegrenzung auf `publication_date` sowie einen gemeinsamen
    In-Memory-Snapshot der abgefragten Tabellenwerte für PDF und Web-HTML.
    """
    cutoff_token = _FORCE_PUBLICATION_CUTOFF_VAR.set(True)
    snap_token = _LATEST_VALUES_SNAPSHOT_VAR.set({})
    try:
        yield
    finally:
        _LATEST_VALUES_SNAPSHOT_VAR.reset(snap_token)
        _FORCE_PUBLICATION_CUTOFF_VAR.reset(cutoff_token)


def get_effective_table_max_date(
    doc_status: str | None,
    publication_date: str | date | None,
) -> str | date | None:
    """
    Bestimmt das effektive Max-Datum für DB-Tabellenzellen:
    - Bei publizierten Dokumenten (oder im Publikationspaket): `publication_date`
      (falls leer, `None`).
    - Bei Entwürfen / Review: `None` (tatsächlich letzter verfügbarer Wert).
    """
    is_pub = _FORCE_PUBLICATION_CUTOFF_VAR.get() or (
        str(doc_status or "").strip().lower() == "published"
    )
    if not is_pub:
        return None
    if isinstance(publication_date, date):
        return publication_date
    s = str(publication_date or "").strip()
    return s or None


def format_market_value(
    value: float | None,
    *,
    decimals: int = 2,
    prefix: str = "",
    suffix: str = "",
    thousands_sep: bool = True,
) -> str:
    """
    Formatiert einen numerischen Marktdatenwert für Tabellenzellen.
    Fehlende Werte (`None`, `NaN`, `Inf`) liefern `#NA`.
    """
    if value is None:
        return "#NA"
    try:
        fval = float(value)
    except (TypeError, ValueError):
        return "#NA"
    if math.isnan(fval) or math.isinf(fval):
        return "#NA"

    dec = max(0, min(8, int(decimals)))
    formatted = f"{fval:,.{dec}f}"

    # Verhindere "-0.00" bei Rundung auf 0
    if formatted.startswith("-"):
        digits_only = formatted[1:].replace(",", "").replace(".", "")
        if digits_only and set(digits_only) == {"0"}:
            formatted = formatted[1:]

    if thousands_sep:
        formatted = formatted.replace(",", "'")
    else:
        formatted = formatted.replace(",", "")

    pfx = str(prefix) if prefix is not None else ""
    sfx = str(suffix) if suffix is not None else ""
    return f"{pfx}{formatted}{sfx}"


def _parse_binding_key(key: str) -> tuple[int, str] | None:
    if not isinstance(key, str) or ":" not in key:
        return None
    row_part, col_field = key.split(":", 1)
    if not col_field:
        return None
    try:
        row_idx = int(row_part)
    except ValueError:
        return None
    if row_idx < 0:
        return None
    return row_idx, col_field


def _iter_table_dicts(blocks: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for blk in blocks or []:
        if not isinstance(blk, dict):
            continue
        btype = blk.get("type")
        if btype == "table":
            yield blk
        elif btype == "media_text":
            media = blk.get("media")
            mtype = blk.get("media_type") or (media.get("type") if isinstance(media, dict) else None)
            if mtype == "table" and isinstance(media, dict):
                yield media


def extract_table_binding_tickers(blocks: list[dict[str, Any]]) -> list[str]:
    """Sammelt alle eindeutigen Ticker aus `cell_bindings` über alle Tabellen-Blöcke."""
    seen_upper: set[str] = set()
    tickers: list[str] = []
    for tbl in _iter_table_dicts(blocks):
        bindings = tbl.get("cell_bindings")
        if not isinstance(bindings, dict):
            continue
        for binding in bindings.values():
            if not isinstance(binding, dict):
                continue
            t = str(binding.get("ticker") or "").strip()
            if not t:
                continue
            u = t.upper()
            if u not in seen_upper:
                seen_upper.add(u)
                tickers.append(t)
    return tickers


def fetch_latest_values_with_snapshot(
    tickers: list[str],
    max_date: str | date | None = None,
) -> dict[str, dict[str, Any]]:
    """
    Lädt die letzten Werte für `tickers` und nutzt im Publikationspaket-Kontext
    einen gemeinsamen Snapshot, sodass PDF und Web-HTML identische Werte erhalten.
    """
    if not tickers:
        return {}

    snap = _LATEST_VALUES_SNAPSHOT_VAR.get()
    if snap is None:
        return query_latest_timeseries_values(tickers, max_date=max_date)

    missing: list[str] = []
    for t in tickers:
        u = str(t).strip().upper()
        if u and u not in snap:
            missing.append(t)

    if missing:
        fetched = query_latest_timeseries_values(missing, max_date=max_date)
        for t in missing:
            u = str(t).strip().upper()
            entry = fetched.get(t) or fetched.get(u)
            # Auch fehlende Ticker im Snapshot merken (None), damit nicht erneut abgefragt wird
            snap[u] = entry if entry is not None else {}

    out: dict[str, dict[str, Any]] = {}
    for t in tickers:
        u = str(t).strip().upper()
        entry = snap.get(u)
        if entry:
            out[t] = entry
            out[u] = entry
    return out


def resolve_table_block_bindings(
    table_blk: dict[str, Any],
    *,
    max_date: str | date | None = None,
    preloaded_values: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Löst alle `cell_bindings` eines TableBlock-Dicts auf und gibt eine Kopie mit
    aktualisierten Zellwerten in `rows` zurück. Gibt Details der Auflösung in
    `_resolved_bindings` optional nicht an das Schema weiter — nur `rows` wird befüllt.
    """
    bindings = table_blk.get("cell_bindings")
    if not isinstance(bindings, dict) or not bindings:
        return table_blk

    rows = table_blk.get("rows")
    if not isinstance(rows, list) or not rows:
        return table_blk

    if preloaded_values is None:
        tickers = extract_table_binding_tickers([table_blk])
        values = fetch_latest_values_with_snapshot(tickers, max_date=max_date)
    else:
        values = preloaded_values

    out_blk = dict(table_blk)
    new_rows = [dict(r) if isinstance(r, dict) else r for r in rows]

    for key, binding in bindings.items():
        if not isinstance(binding, dict):
            continue
        parsed = _parse_binding_key(key)
        if parsed is None:
            continue
        r_idx, col_field = parsed
        if r_idx >= len(new_rows) or not isinstance(new_rows[r_idx], dict):
            continue

        ticker = str(binding.get("ticker") or "").strip()
        if not ticker:
            continue

        entry = values.get(ticker) or values.get(ticker.upper())
        raw_val = entry.get("value") if isinstance(entry, dict) else None

        try:
            decimals = int(binding.get("decimals", 2))
        except (TypeError, ValueError):
            decimals = 2
        thousands_sep = binding.get("thousands_sep", True)
        if isinstance(thousands_sep, str):
            thousands_sep = thousands_sep.strip().lower() not in ("false", "0", "no", "off")
        else:
            thousands_sep = bool(thousands_sep)

        formatted = format_market_value(
            raw_val,
            decimals=decimals,
            prefix=str(binding.get("prefix") or ""),
            suffix=str(binding.get("suffix") or ""),
            thousands_sep=thousands_sep,
        )
        new_rows[r_idx][col_field] = formatted

    out_blk["rows"] = new_rows
    return out_blk


def resolve_blocks_table_bindings(
    blocks: list[dict[str, Any]],
    *,
    doc_status: str | None = None,
    publication_date: str | date | None = None,
) -> list[dict[str, Any]]:
    """
    Löst alle `cell_bindings` über eine Liste von Block-Dicts hinweg in einem
    einzigen Batch-DB-Query auf und gibt eine aktualisierte Block-Liste zurück.
    """
    if not blocks:
        return blocks

    tickers = extract_table_binding_tickers(blocks)
    if not tickers:
        return blocks

    max_date = get_effective_table_max_date(doc_status, publication_date)
    values = fetch_latest_values_with_snapshot(tickers, max_date=max_date)

    resolved_blocks: list[dict[str, Any]] = []
    for blk in blocks:
        if not isinstance(blk, dict):
            resolved_blocks.append(blk)
            continue
        btype = blk.get("type")
        if btype == "table" and blk.get("cell_bindings"):
            resolved_blocks.append(
                resolve_table_block_bindings(blk, max_date=max_date, preloaded_values=values)
            )
        elif btype == "media_text" and isinstance(blk.get("media"), dict):
            media = blk["media"]
            mtype = blk.get("media_type") or media.get("type")
            if mtype == "table" and media.get("cell_bindings"):
                bcopy = dict(blk)
                bcopy["media"] = resolve_table_block_bindings(
                    media, max_date=max_date, preloaded_values=values
                )
                resolved_blocks.append(bcopy)
            else:
                resolved_blocks.append(blk)
        else:
            resolved_blocks.append(blk)
    return resolved_blocks
