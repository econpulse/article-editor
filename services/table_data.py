"""
services/table_data.py
======================
Datenbankgestützte Tabellenzellen (`cell_bindings` in TableBlock):
- Lädt pro Ticker den letzten verfügbaren Wert aus `ts_db` (für `metric="latest"`)
  bzw. die benötigte Zeitreihe bis `max_date` für abgeleitete Kennzahlen
  (`ytd_pct`, `mtd_pct`, `qtd_pct`, `1m_pct`, `3m_pct`, `1y_pct`, `52w_high`, `52w_low`, `ma_50`, `ma_200`).
- Stichtagslogik:
  * Publizierte Artikel (`status == "published"` oder Publikationspaket-Rendering):
    Max-Datum = `publication_date`.
  * Entwürfe / Review (`status != "published"`):
    Tatsächlich letzter verfügbarer Wert (`max_date=None`).
- Formatiert Zahlenwerte mit Schweizer Tausendertrennzeichen (`'`) als Standard,
  konfigurierbaren Nachkommastellen sowie Präfix-/Suffix-Einheiten.
- Fehlende oder nicht berechenbare Werte werden als `#NA` dargestellt.
"""

from __future__ import annotations

import contextlib
import contextvars
import math
from datetime import date
from typing import Any, Iterator

from database.repository import query_latest_timeseries_values, query_timeseries_data
from services.timeseries_metrics import compute_metric, normalize_metric_id, required_history_start_date

_FORCE_PUBLICATION_CUTOFF_VAR: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "lukb_force_table_publication_cutoff", default=False
)
_LATEST_VALUES_SNAPSHOT_VAR: contextvars.ContextVar[dict[str, dict[str, Any]] | None] = contextvars.ContextVar(
    "lukb_table_latest_values_snapshot", default=None
)
_SERIES_SNAPSHOT_VAR: contextvars.ContextVar[dict[str, dict[str, Any]] | None] = contextvars.ContextVar(
    "lukb_table_series_snapshot", default=None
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
    series_token = _SERIES_SNAPSHOT_VAR.set({})
    try:
        yield
    finally:
        _SERIES_SNAPSHOT_VAR.reset(series_token)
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
            snap[u] = entry if entry is not None else {}

    out: dict[str, dict[str, Any]] = {}
    for t in tickers:
        u = str(t).strip().upper()
        entry = snap.get(u)
        if entry:
            out[t] = entry
            out[u] = entry
    return out


def fetch_timeseries_with_snapshot(
    tickers: list[str],
    max_date: str | date | None = None,
    start_date: str | date | None = None,
) -> dict[str, dict[str, Any]]:
    """
    Lädt Zeitreihen (`start_date` bis `max_date`) für abgeleitete Kennzahlen und nutzt im
    Publikationspaket-Kontext einen gemeinsamen Snapshot.
    """
    if not tickers:
        return {}

    snap = _SERIES_SNAPSHOT_VAR.get()
    if snap is None:
        return query_timeseries_data(tickers, start_date=start_date, end_date=max_date)

    req_start_iso = start_date.isoformat() if isinstance(start_date, date) else (str(start_date) if start_date else "")
    missing: list[str] = []
    for t in tickers:
        u = str(t).strip().upper()
        if not u:
            continue
        existing = snap.get(u)
        if existing is None:
            missing.append(t)
        elif existing and req_start_iso == "" and existing.get("_start_date"):
            # Wenn zuvor nur ein Teilzeitraum geladen wurde, jetzt aber Vollhistorie nötig ist -> nachladen
            missing.append(t)
        elif existing and req_start_iso and existing.get("_start_date") and req_start_iso < str(existing["_start_date"]):
            missing.append(t)

    if missing:
        fetched = query_timeseries_data(missing, start_date=start_date, end_date=max_date)
        for t in missing:
            u = str(t).strip().upper()
            entry = fetched.get(t) or fetched.get(u)
            if entry is not None:
                entry = {**entry, "_start_date": req_start_iso}
            snap[u] = entry if entry is not None else {}

    out: dict[str, dict[str, Any]] = {}
    for t in tickers:
        u = str(t).strip().upper()
        entry = snap.get(u)
        if entry:
            out[t] = entry
            out[u] = entry
    return out


def _preload_data_for_bindings(
    binding_dicts: list[dict[str, Any]],
    *,
    max_date: str | date | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """
    Lädt in minimalen Batch-Queries:
    - Zeitreihen für Ticker mit abgeleiteten Kennzahlen (`metric != 'latest'`)
      nur ab dem minimal benötigten `required_history_start_date`
    - Nur den letzten Wert für Ticker, die ausschliesslich als `'latest'` genutzt werden
    """
    ticker_needs_series: dict[str, str] = {}
    ticker_metrics: dict[str, set[str]] = {}
    ticker_latest_only: dict[str, str] = {}

    for b in binding_dicts:
        if not isinstance(b, dict):
            continue
        t = str(b.get("ticker") or "").strip()
        if not t:
            continue
        u = t.upper()
        metric = normalize_metric_id(b.get("metric"))
        if metric != "latest":
            ticker_needs_series[u] = t
            ticker_metrics.setdefault(u, set()).add(metric)
            ticker_latest_only.pop(u, None)
        elif u not in ticker_needs_series:
            ticker_latest_only[u] = t

    ref_date: date | None = None
    if isinstance(max_date, date):
        ref_date = max_date
    elif isinstance(max_date, str) and max_date.strip():
        try:
            ref_date = date.fromisoformat(max_date.strip()[:10])
        except ValueError:
            ref_date = None

    series_data: dict[str, dict[str, Any]] = {}
    if ticker_needs_series:
        all_metrics = set().union(*ticker_metrics.values())
        hist_start = required_history_start_date(all_metrics, reference_date=ref_date)
        series_data = fetch_timeseries_with_snapshot(
            list(ticker_needs_series.values()),
            max_date=max_date,
            start_date=hist_start,
        )

    latest_data = (
        fetch_latest_values_with_snapshot(list(ticker_latest_only.values()), max_date=max_date)
        if ticker_latest_only
        else {}
    )
    return latest_data, series_data


def _evaluate_single_binding(
    binding: dict[str, Any],
    latest_data: dict[str, dict[str, Any]],
    series_data: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    ticker = str(binding.get("ticker") or "").strip()
    metric = normalize_metric_id(binding.get("metric"))
    u = ticker.upper()

    raw_val: float | None = None
    as_of_dt: date | None = None
    series_name = ""

    series_entry = series_data.get(ticker) or series_data.get(u)
    if isinstance(series_entry, dict) and series_entry.get("points"):
        series_name = str(series_entry.get("name") or "")
        raw_val, as_of_dt = compute_metric(series_entry["points"], metric)
    elif metric == "latest":
        latest_entry = latest_data.get(ticker) or latest_data.get(u)
        if isinstance(latest_entry, dict):
            series_name = str(latest_entry.get("name") or "")
            raw_val = latest_entry.get("value")
            as_of_dt = latest_entry.get("date")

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
    return {
        "formatted": formatted,
        "found": raw_val is not None and formatted != "#NA",
        "date": as_of_dt.isoformat() if hasattr(as_of_dt, "isoformat") else (str(as_of_dt) if as_of_dt else None),
        "name": series_name,
    }


def resolve_table_cell_bindings_map(
    bindings: dict[str, Any],
    *,
    doc_status: str | None = None,
    publication_date: str | date | None = None,
) -> dict[str, dict[str, Any]]:
    """
    Löst ein `cell_bindings`-Dictionary (z.B. aus dem Editor-Frontend) vollständig auf
    und gibt pro Zellschlüssel `{formatted, found, date, name}` zurück.
    """
    if not isinstance(bindings, dict) or not bindings:
        return {}
    max_date = get_effective_table_max_date(doc_status, publication_date)
    binding_list = [b for b in bindings.values() if isinstance(b, dict)]
    latest_data, series_data = _preload_data_for_bindings(binding_list, max_date=max_date)

    results: dict[str, dict[str, Any]] = {}
    for key, b in bindings.items():
        if not isinstance(b, dict) or not str(b.get("ticker") or "").strip():
            continue
        results[str(key)] = _evaluate_single_binding(b, latest_data, series_data)
    return results


def resolve_table_block_bindings(
    table_blk: dict[str, Any],
    *,
    max_date: str | date | None = None,
    preloaded_latest: dict[str, dict[str, Any]] | None = None,
    preloaded_series: dict[str, dict[str, Any]] | None = None,
    preloaded_values: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Löst alle `cell_bindings` eines TableBlock-Dicts auf und gibt eine Kopie mit
    aktualisierten Zellwerten in `rows` zurück.
    """
    bindings = table_blk.get("cell_bindings")
    if not isinstance(bindings, dict) or not bindings:
        return table_blk

    rows = table_blk.get("rows")
    if not isinstance(rows, list) or not rows:
        return table_blk

    if preloaded_latest is None and preloaded_series is None:
        if preloaded_values is not None:
            latest_data = preloaded_values
            series_data = {}
        else:
            latest_data, series_data = _preload_data_for_bindings(
                [b for b in bindings.values() if isinstance(b, dict)],
                max_date=max_date,
            )
    else:
        latest_data = preloaded_latest or {}
        series_data = preloaded_series or {}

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
        if not str(binding.get("ticker") or "").strip():
            continue

        eval_res = _evaluate_single_binding(binding, latest_data, series_data)
        new_rows[r_idx][col_field] = eval_res["formatted"]

    out_blk["rows"] = new_rows
    return out_blk


def resolve_blocks_table_bindings(
    blocks: list[dict[str, Any]],
    *,
    doc_status: str | None = None,
    publication_date: str | date | None = None,
) -> list[dict[str, Any]]:
    """
    Löst alle `cell_bindings` über eine Liste von Block-Dicts hinweg in minimalen
    Batch-DB-Queries auf und gibt eine aktualisierte Block-Liste zurück.
    """
    if not blocks:
        return blocks

    all_binding_dicts: list[dict[str, Any]] = []
    for tbl in _iter_table_dicts(blocks):
        bindings = tbl.get("cell_bindings")
        if isinstance(bindings, dict):
            for b in bindings.values():
                if isinstance(b, dict) and str(b.get("ticker") or "").strip():
                    all_binding_dicts.append(b)

    if not all_binding_dicts:
        return blocks

    max_date = get_effective_table_max_date(doc_status, publication_date)
    latest_data, series_data = _preload_data_for_bindings(all_binding_dicts, max_date=max_date)

    resolved_blocks: list[dict[str, Any]] = []
    for blk in blocks:
        if not isinstance(blk, dict):
            resolved_blocks.append(blk)
            continue
        btype = blk.get("type")
        if btype == "table" and blk.get("cell_bindings"):
            resolved_blocks.append(
                resolve_table_block_bindings(
                    blk,
                    max_date=max_date,
                    preloaded_latest=latest_data,
                    preloaded_series=series_data,
                )
            )
        elif btype == "media_text" and isinstance(blk.get("media"), dict):
            media = blk["media"]
            mtype = blk.get("media_type") or media.get("type")
            if mtype == "table" and media.get("cell_bindings"):
                bcopy = dict(blk)
                bcopy["media"] = resolve_table_block_bindings(
                    media,
                    max_date=max_date,
                    preloaded_latest=latest_data,
                    preloaded_series=series_data,
                )
                resolved_blocks.append(bcopy)
            else:
                resolved_blocks.append(blk)
        else:
            resolved_blocks.append(blk)
    return resolved_blocks
