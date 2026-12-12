"""
LUKB Corporate Design SVG-Generator für den Inhaltsblock `db_chart` (Grafik aus Datenbank `ts_db`).
Erzeugt verzögerungsfrei und ohne externe Plotting-Abhängigkeiten druckfertige Vektor-SVGs
mit `Yoga Sans for LUKB` für Typst-PDF und Web-HTML5.

Unterstützte Zeitreihen-Darstellungen (auch mehrfach pro Zeitreihe kombinierbar, z.B. `line` + `dot`
oder `step` + `area`, sowie über bis zu 5 Zeitreihen hinweg):
- `line`        : Klassische Linie
- `step`        : Stufenlinie (Step-After, z.B. für Leitzinsen)
- `dot`         : Datenpunkte (Dots / Scatter)
- `area`        : Gefüllte Fläche (linear oder als Stufenfläche bei Kombination mit `step`)
- `bar`         : Gruppierte Säulen / Balken
- `stacked_bar` : Gestapelte Säulen / Balken (positiv ab 0 nach oben, negativ ab 0 nach unten)
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import time
from datetime import date
from typing import Any, Iterator

logger = logging.getLogger("lukb_cms.chart_generator")

from database.repository import query_timeseries_data
from services.chart_common import (
    FONT_BODY,
    FONT_HEADING,
    ThreadSafeSvgCache,
    _build_embedded_font_face_defs,
    _estimate_label_width_px,
    _format_ch_number,
    _render_empty_state_svg,
    extract_series_chart_types as _extract_series_chart_types,
    format_axis_ticks,
    normalize_y_axis_config,
    parse_flexible_date,
    render_timeseries_svg,
    resolve_chart_palette,
    resolve_legend_columns,
    resolve_show_legend,
)
from services.timeseries_metrics import (
    compute_lookback_start_date,
    format_transform_suffix,
    normalize_lag_unit,
    normalize_lag_value,
    normalize_transform_mode,
    transform_timeseries_change,
)


_DB_CHART_SVG_CACHE = ThreadSafeSvgCache(max_size=256)
_PREVIEW_CACHE_TTL_SEC = 60
_DB_CHART_DATA_REVISION = 0
_TS_PACKAGE_CACHE_VAR: contextvars.ContextVar[dict[str, dict[str, Any]] | None] = contextvars.ContextVar(
    "_TS_PACKAGE_CACHE_VAR", default=None
)


def invalidate_db_chart_cache() -> int:
    """Erhöht die Datenrevision und leert den DB-Chart-Vorschau-Cache."""
    global _DB_CHART_DATA_REVISION
    _DB_CHART_DATA_REVISION += 1
    _DB_CHART_SVG_CACHE.clear()
    return _DB_CHART_DATA_REVISION


@contextlib.contextmanager
def publication_timeseries_snapshot() -> Iterator[dict[str, dict[str, Any]]]:
    """
    Kontextmanager für Paket-Rendering (PDF + HTML):
    Hält die frisch geladenen Zeitreihen für beide Ausgabeformate konsistent,
    sodass PDF und HTML garantiert denselben Marktdatenstand verwenden.
    """
    snapshot: dict[str, dict[str, Any]] = {}
    token = _TS_PACKAGE_CACHE_VAR.set(snapshot)
    try:
        yield snapshot
    finally:
        _TS_PACKAGE_CACHE_VAR.reset(token)


def clear_db_chart_cache() -> None:
    """Leert den In-Memory-SVG-Cache für DB-Charts."""
    _DB_CHART_SVG_CACHE.clear()


def _normalize_db_series_item(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        t_str = str(item.get("ticker") or "").strip()
        lbl = str(item.get("label") or "").strip()
        y_ax = "right" if str(item.get("y_axis") or "left").strip().lower() == "right" else "left"
        l_style = "dashed" if str(item.get("line_style") or "solid").strip().lower() == "dashed" else "solid"
        tr = normalize_transform_mode(item.get("transform"))
        lv = normalize_lag_value(item.get("lag_value", 1))
        lu = normalize_lag_unit(item.get("lag_unit", "Y"))
    else:
        t_str = str(getattr(item, "ticker", "") or "").strip()
        lbl = str(getattr(item, "label", "") or "").strip()
        y_ax = "right" if str(getattr(item, "y_axis", "left") or "left").strip().lower() == "right" else "left"
        l_style = "dashed" if str(getattr(item, "line_style", "solid") or "solid").strip().lower() == "dashed" else "solid"
        tr = normalize_transform_mode(getattr(item, "transform", "none"))
        lv = normalize_lag_value(getattr(item, "lag_value", 1))
        lu = normalize_lag_unit(getattr(item, "lag_unit", "Y"))
    return {
        "ticker": t_str,
        "label": lbl,
        "chart_types": _extract_series_chart_types(item),
        "line_style": l_style,
        "y_axis": y_ax,
        "transform": tr,
        "lag_value": lv,
        "lag_unit": lu,
    }


def _compute_db_chart_cache_key(
    block_data: dict[str, Any],
    embed_fonts: bool,
    max_date: str | date | None,
) -> str:
    raw_series = block_data.get("series") or []
    normalized_series = [_normalize_db_series_item(item) for item in list(raw_series)[:5]]

    leg_cols = resolve_legend_columns(block_data, default_columns=0)
    key_payload = {
        "series": normalized_series,
        "start_date": str(block_data.get("start_date") or "2022-01-01").strip(),
        "end_date": str(block_data.get("end_date") or "").strip(),
        "rebasing": str(block_data.get("rebasing") or "none").strip(),
        "layout": str(block_data.get("layout") or "column").strip(),
        "chart_height_mm": str(block_data.get("chart_height_mm") or "36").strip(),
        "palette": resolve_chart_palette(block_data),
        "legend_columns": str(leg_cols) if leg_cols > 0 else "auto",
        "show_legend": resolve_show_legend(block_data),
        "y_axis_left": normalize_y_axis_config(block_data.get("y_axis_left")),
        "y_axis_right": normalize_y_axis_config(block_data.get("y_axis_right")),
        "embed_fonts": bool(embed_fonts),
        "max_date": str(max_date or "").strip(),
        "data_revision": _DB_CHART_DATA_REVISION,
        "ttl_bucket": int(time.monotonic() // _PREVIEW_CACHE_TTL_SEC),
    }
    raw_json = json.dumps(key_payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw_json.encode("utf-8")).hexdigest()


def generate_db_chart_svg(
    block_data: dict[str, Any],
    embed_fonts: bool = True,
    max_date: str | date | None = None,
) -> str:
    """
    Zieht die konfigurierten Zeitreihen (bis zu 5 Ticker) ab `start_date` aus `ts_db`
    und rendert ein publikationsreifes SVG im LUKB Corporate Design.
    """
    pkg_ts_cache = _TS_PACKAGE_CACHE_VAR.get()
    cache_key = _compute_db_chart_cache_key(block_data, embed_fonts, max_date)
    if pkg_ts_cache is None:
        cached_svg = _DB_CHART_SVG_CACHE.get(cache_key)
        if cached_svg is not None:
            return cached_svg

    raw_series = block_data.get("series") or []
    start_date_str = str(block_data.get("start_date") or "2022-01-01").strip()
    rebasing = str(block_data.get("rebasing") or "none").strip()
    layout_mode = str(block_data.get("layout") or "column").strip()
    is_column_layout = layout_mode != "full"

    active_palette = resolve_chart_palette(block_data)

    configured_items: list[dict[str, Any]] = []
    for raw_idx, item in enumerate(list(raw_series)[:5]):
        norm = _normalize_db_series_item(item)
        if norm["ticker"]:
            ctypes = norm["chart_types"]
            configured_items.append(
                {
                    "ticker": norm["ticker"],
                    "chart_types": ctypes,
                    "chart_type": ctypes[0],
                    "line_style": norm["line_style"],
                    "label": norm["label"],
                    "y_axis": norm["y_axis"],
                    "transform": norm["transform"],
                    "lag_value": norm["lag_value"],
                    "lag_unit": norm["lag_unit"],
                    "color": active_palette[raw_idx % len(active_palette)],
                }
            )

    if not configured_items:
        return _render_empty_state_svg(
            "Keine Zeitreihe ausgewählt",
            "Bitte geben Sie im DB-Chart-Block mindestens einen Ticker aus ts_db ein (z.B. SMI, SNB_RATE).",
            embed_fonts=embed_fonts,
        )

    requested_tickers = [it["ticker"] for it in configured_items]
    parsed_max = parse_flexible_date(max_date)
    parsed_blk_end = parse_flexible_date(block_data.get("end_date"))
    if parsed_max is not None and parsed_blk_end is not None:
        end_date_limit: str | date | None = min(parsed_max, parsed_blk_end)
    else:
        end_date_limit = parsed_max or parsed_blk_end or max_date or block_data.get("end_date")
    query_start_date = compute_lookback_start_date(start_date_str, configured_items)
    display_start_dt = parse_flexible_date(start_date_str)
    try:
        if pkg_ts_cache is not None:
            ts_key = json.dumps(
                {
                    "tickers": [t.upper() for t in requested_tickers],
                    "start": str(query_start_date),
                    "end": str(end_date_limit or ""),
                },
                sort_keys=True,
            )
            if ts_key not in pkg_ts_cache:
                pkg_ts_cache[ts_key] = query_timeseries_data(
                    requested_tickers, start_date=query_start_date, end_date=end_date_limit
                )
            db_data = pkg_ts_cache[ts_key]
        else:
            db_data = query_timeseries_data(
                requested_tickers, start_date=query_start_date, end_date=end_date_limit
            )
    except Exception as exc:
        logger.warning(f"DB-Chart-Abfrage fehlgeschlagen ({requested_tickers}, start={start_date_str}): {exc}")
        return _render_empty_state_svg(
            "Daten konnten nicht geladen werden",
            f"Geprüfter Zeitraum ab Startdatum {start_date_str}",
            embed_fonts=embed_fonts,
        )

    resolved_series: list[dict[str, Any]] = []
    for it in configured_items:
        req_t = it["ticker"]
        entry = db_data.get(req_t) or db_data.get(req_t.upper())
        if not entry or not entry.get("points"):
            continue

        pts: list[tuple[date, float]] = list(entry["points"])
        tr_mode = it["transform"]
        if tr_mode != "none":
            pts = transform_timeseries_change(
                pts,
                transform=tr_mode,
                lag_value=it["lag_value"],
                lag_unit=it["lag_unit"],
            )
        if display_start_dt is not None:
            pts = [(d, v) for d, v in pts if d >= display_start_dt]
        if not pts:
            continue

        if rebasing == "index_100" and tr_mode == "none" and pts:
            base_val = pts[0][1]
            if abs(base_val) > 1e-12:
                pts = [(d, (v / base_val) * 100.0) for d, v in pts]

        if it["label"]:
            display_label = it["label"]
        else:
            base_name = entry.get("name") or entry.get("ticker") or req_t
            display_label = base_name + format_transform_suffix(tr_mode, it["lag_value"], it["lag_unit"])
        resolved_series.append(
            {
                "ticker": entry.get("ticker", req_t),
                "label": display_label,
                "chart_type": it["chart_types"][0],
                "chart_types": it["chart_types"],
                "chart_types_set": set(it["chart_types"]),
                "line_style": it["line_style"],
                "y_axis": it["y_axis"],
                "color": it["color"],
                "points": pts,
                "points_map": {d: v for d, v in pts},
            }
        )

    if not resolved_series:
        tickers_joined = ", ".join(requested_tickers)
        return _render_empty_state_svg(
            f"Keine Datenpunkte in ts_db gefunden ({tickers_joined})",
            f"Geprüfter Zeitraum ab Startdatum {start_date_str}",
            embed_fonts=embed_fonts,
        )

    try:
        result_svg = render_timeseries_svg(
            resolved_series,
            block_data,
            is_column_layout=is_column_layout,
            embed_fonts=embed_fonts,
            rebasing=rebasing,
        )
    except Exception as exc:
        logger.warning(f"DB-Chart-Rendering fehlgeschlagen: {exc}")
        return _render_empty_state_svg(
            "Grafik konnte nicht gerendert werden",
            f"Geprüfter Zeitraum ab Startdatum {start_date_str}",
            embed_fonts=embed_fonts,
        )
    _DB_CHART_SVG_CACHE.set(cache_key, result_svg)
    return result_svg
