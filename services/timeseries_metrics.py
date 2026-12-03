"""
services/timeseries_metrics.py
==============================
Zentrales, reines Berechnungsmodul für Kennzahlen auf sortierten Zeitreihen
(`list[tuple[date, float]]`).

Wird von `services/table_data.py` (DB-gestützte Tabellenzellen) verwendet und kann
unabhängig auch von Chart-Modulen genutzt werden.
"""

from __future__ import annotations

import calendar
import math
from datetime import date, timedelta
from typing import Iterable, Sequence

METRIC_LABELS: dict[str, str] = {
    "latest": "Wert (Letzter)",
    "ytd_pct": "YTD (%)",
    "mtd_pct": "MTD (%)",
    "qtd_pct": "QTD (%)",
    "1m_pct": "1M (%)",
    "3m_pct": "3M (%)",
    "1y_pct": "1J (%)",
    "52w_high": "52W Hoch",
    "52w_low": "52W Tief",
    "ma_50": "MA 50",
    "ma_200": "MA 200",
}

SUPPORTED_METRICS: tuple[str, ...] = tuple(METRIC_LABELS.keys())


def normalize_metric_id(metric: str | None) -> str:
    """Normalisiert eine Kennzahl-ID auf einen gültigen Wert (Default: 'latest')."""
    m = str(metric or "latest").strip().lower()
    return m if m in METRIC_LABELS else "latest"


def _subtract_months(dt: date, months: int) -> date:
    total_months = (dt.year * 12 + (dt.month - 1)) - months
    year = total_months // 12
    month = (total_months % 12) + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(dt.day, max_day))


def _ensure_clean_sorted_points(
    points: Sequence[tuple[date, float]],
    max_date: date | None = None,
) -> list[tuple[date, float]]:
    """
    Filtert ungültige Werte (`None`, `NaN`, `Inf`) und Daten nach `max_date` heraus
    und stellt aufsteigende Datumssortierung sicher.
    """
    cleaned: list[tuple[date, float]] = []
    already_sorted = True
    prev_dt: date | None = None

    for pt in points:
        if not pt or len(pt) < 2:
            continue
        dt, raw_val = pt[0], pt[1]
        if not isinstance(dt, date) or raw_val is None:
            continue
        if max_date is not None and dt > max_date:
            continue
        try:
            fval = float(raw_val)
        except (TypeError, ValueError):
            continue
        if math.isnan(fval) or math.isinf(fval):
            continue
        if prev_dt is not None and dt < prev_dt:
            already_sorted = False
        prev_dt = dt
        cleaned.append((dt, fval))

    if not already_sorted:
        cleaned.sort(key=lambda x: x[0])
    return cleaned


def _last_point_before(points: Sequence[tuple[date, float]], cutoff_exclusive: date) -> float | None:
    """Letzter gültiger Wert strikt vor `cutoff_exclusive` (`dt < cutoff_exclusive`)."""
    ref_val: float | None = None
    for dt, val in points:
        if dt < cutoff_exclusive:
            ref_val = val
        else:
            break
    return ref_val


def _last_point_on_or_before(points: Sequence[tuple[date, float]], cutoff_inclusive: date) -> float | None:
    """Letzter gültiger Wert am oder vor `cutoff_inclusive` (`dt <= cutoff_inclusive`)."""
    ref_val: float | None = None
    for dt, val in points:
        if dt <= cutoff_inclusive:
            ref_val = val
        else:
            break
    return ref_val


def _pct_change(current_val: float, ref_val: float | None) -> float | None:
    if ref_val is None or ref_val == 0.0:
        return None
    return ((current_val / ref_val) - 1.0) * 100.0


def compute_metric(
    points: Sequence[tuple[date, float]],
    metric: str | None = "latest",
    *,
    max_date: date | None = None,
) -> tuple[float | None, date | None]:
    """
    Berechnet die gewünschte Kennzahl auf Basis einer (aufsteigend sortierten) Zeitreihe.

    Rückgabe: `(wert, stichtag_des_letzten_punkts)`.
    Fehlende Referenzwerte (z.B. kein Punkt vor Periodenbeginn bei YTD/MTD/QTD oder
    zu wenige Punkte für MA 50 / MA 200) liefern `(None, stichtag)`.
    """
    m = normalize_metric_id(metric)
    clean = _ensure_clean_sorted_points(points, max_date=max_date)
    if not clean:
        return None, None

    last_dt, last_val = clean[-1]

    if m == "latest":
        return last_val, last_dt

    if m == "ytd_pct":
        period_start = date(last_dt.year, 1, 1)
        ref_val = _last_point_before(clean, period_start)
        return _pct_change(last_val, ref_val), last_dt

    if m == "mtd_pct":
        period_start = date(last_dt.year, last_dt.month, 1)
        ref_val = _last_point_before(clean, period_start)
        return _pct_change(last_val, ref_val), last_dt

    if m == "qtd_pct":
        q_start_month = ((last_dt.month - 1) // 3) * 3 + 1
        period_start = date(last_dt.year, q_start_month, 1)
        ref_val = _last_point_before(clean, period_start)
        return _pct_change(last_val, ref_val), last_dt

    if m == "1m_pct":
        ref_dt = _subtract_months(last_dt, 1)
        ref_val = _last_point_on_or_before(clean, ref_dt)
        return _pct_change(last_val, ref_val), last_dt

    if m == "3m_pct":
        ref_dt = _subtract_months(last_dt, 3)
        ref_val = _last_point_on_or_before(clean, ref_dt)
        return _pct_change(last_val, ref_val), last_dt

    if m == "1y_pct":
        ref_dt = _subtract_months(last_dt, 12)
        ref_val = _last_point_on_or_before(clean, ref_dt)
        return _pct_change(last_val, ref_val), last_dt

    if m == "52w_high":
        win_start = last_dt - timedelta(days=365)
        vals = [val for dt, val in clean if dt >= win_start]
        return (max(vals) if vals else None), last_dt

    if m == "52w_low":
        win_start = last_dt - timedelta(days=365)
        vals = [val for dt, val in clean if dt >= win_start]
        return (min(vals) if vals else None), last_dt

    if m == "ma_50":
        if len(clean) < 50:
            return None, last_dt
        window = [val for _, val in clean[-50:]]
        return sum(window) / 50.0, last_dt

    if m == "ma_200":
        if len(clean) < 200:
            return None, last_dt
        window = [val for _, val in clean[-200:]]
        return sum(window) / 200.0, last_dt

    return last_val, last_dt


def required_history_start_date(
    metrics: Iterable[str | None],
    reference_date: date | None = None,
) -> date | None:
    """
    Ermittelt ein sicheres `start_date` für die DB-Abfrage anhand der angeforderten
    Kennzahlen. Gibt `None` zurück, wenn volle Historie benötigt wird (z.B. `ma_50` / `ma_200`
    bei unbekannter Datenfrequenz wie Wochen-/Monatsdaten).
    """
    ref = reference_date or date.today()
    norm_metrics = {normalize_metric_id(m) for m in metrics}
    if not norm_metrics or norm_metrics == {"latest"}:
        return None

    # Bei Moving Averages (50/200 Beobachtungen) hängt der benötigte Zeitraum von der
    # Frequenz (täglich vs. wöchentlich/monatlich) ab -> sichere Vollabfrage bis max_date.
    if "ma_200" in norm_metrics or "ma_50" in norm_metrics:
        return None

    # Kalenderbasierte Kennzahlen: mit Puffer für Feiertage/Wochenenden vor Periodenbeginn
    candidates: list[date] = []
    if "52w_high" in norm_metrics or "52w_low" in norm_metrics or "1y_pct" in norm_metrics:
        candidates.append(ref - timedelta(days=395))
    if "ytd_pct" in norm_metrics:
        candidates.append(date(ref.year - 1, 12, 1))
    if "qtd_pct" in norm_metrics:
        q_start_month = ((ref.month - 1) // 3) * 3 + 1
        candidates.append(_subtract_months(date(ref.year, q_start_month, 1), 1))
    if "3m_pct" in norm_metrics:
        candidates.append(_subtract_months(ref, 3) - timedelta(days=30))
    if "1m_pct" in norm_metrics or "mtd_pct" in norm_metrics:
        candidates.append(_subtract_months(date(ref.year, ref.month, 1), 1))

    return min(candidates) if candidates else None
