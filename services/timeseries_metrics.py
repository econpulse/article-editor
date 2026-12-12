"""
services/timeseries_metrics.py
==============================
Zentrales, reines Berechnungsmodul für Kennzahlen auf sortierten Zeitreihen
(`list[tuple[date, float]]`).

Wird von `services/table_data.py` (DB-gestützte Tabellenzellen) verwendet und kann
unabhängig auch von Chart-Modulen genutzt werden.
"""

from __future__ import annotations

import bisect
import calendar
import math
import statistics
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Sequence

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
    if isinstance(max_date, datetime):
        max_date = max_date.date()

    cleaned: list[tuple[date, float]] = []
    already_sorted = True
    prev_dt: date | None = None

    for pt in points:
        if not pt or len(pt) < 2:
            continue
        dt, raw_val = pt[0], pt[1]
        if isinstance(dt, datetime):
            dt = dt.date()
        if not isinstance(dt, date) or raw_val is None or isinstance(raw_val, bool):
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
    if (
        ref_val is None
        or not math.isfinite(ref_val)
        or not math.isfinite(current_val)
        or math.isclose(ref_val, 0.0, abs_tol=1e-12)
    ):
        return None
    pct = ((current_val / ref_val) - 1.0) * 100.0
    return pct if math.isfinite(pct) else None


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


# ============================================================================
# Zeitreihen-Transformationen (% Change & Absolute Change mit Kalender-Lags)
# ============================================================================

SUPPORTED_TRANSFORMS: tuple[str, ...] = ("none", "pct_chg", "abs_chg")
SUPPORTED_LAG_UNITS: tuple[str, ...] = ("D", "W", "M", "Q", "Y", "obs")


def normalize_transform_mode(mode: Any) -> str:
    m = str(mode or "none").strip().lower()
    return m if m in SUPPORTED_TRANSFORMS else "none"


def normalize_lag_unit(unit: Any) -> str:
    raw = str(unit or "Y").strip()
    if raw.lower() == "obs":
        return "obs"
    u = raw.upper()
    return u if u in SUPPORTED_LAG_UNITS else "Y"


def normalize_lag_value(val: Any) -> int:
    try:
        n = int(float(val))
    except (TypeError, ValueError):
        return 1
    return max(1, min(3650, n))


def detect_series_frequency(points: Sequence[tuple[date, float]]) -> str:
    """
    Erkennt anhand des Median-Abstands aufeinanderfolgender Datenpunkte die
    Frequenz einer Zeitreihe: 'daily', 'weekly', 'monthly', 'quarterly' oder 'annual'.
    """
    if len(points) < 2:
        return "daily"
    deltas = [
        (points[i][0] - points[i - 1][0]).days
        for i in range(1, len(points))
        if points[i][0] > points[i - 1][0]
    ]
    if not deltas:
        return "daily"
    med = statistics.median(deltas)
    if med <= 5:
        return "daily"
    if med <= 12:
        return "weekly"
    if med <= 45:
        return "monthly"
    if med <= 120:
        return "quarterly"
    return "annual"


def _month_key(dt: date) -> tuple[int, int]:
    return (dt.year, dt.month)


def _quarter_key(dt: date) -> tuple[int, int]:
    return (dt.year, (dt.month - 1) // 3 + 1)


def _shift_month_key(year: int, month: int, delta_months: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta_months
    return (total // 12, (total % 12) + 1)


def _shift_quarter_key(year: int, quarter: int, delta_quarters: int) -> tuple[int, int]:
    total = (year * 4 + (quarter - 1)) + delta_quarters
    return (total // 4, (total % 4) + 1)


def transform_timeseries_change(
    points: Sequence[tuple[date, float]],
    transform: str | None = "none",
    lag_value: int = 1,
    lag_unit: str = "Y",
    *,
    tolerance_days: int = 10,
) -> list[tuple[date, float]]:
    """
    Berechnet `% Chg` ('pct_chg') oder `Absolute Chg` ('abs_chg') für eine Zeitreihe.

    - Bei monatlichen / quartalsweisen / jährlichen Reihen und Kalender-Lags ('M', 'Q', 'Y')
      wird exakt auf die jeweilige Zielperiode gematcht (z.B. gleicher Monat im Vorjahr).
      Fehlt der Wert in der Zielperiode (z.B. fehlender Monat), wird kein falscher
      Vormonat verwendet, sondern der Punkt ausgelassen.
    - Bei täglichen / wöchentlichen Reihen (oder 'D'/'W'-Lags) wird der am besten
      passende Handelstag `<= target_date` innerhalb von `tolerance_days` verwendet.
    - Bei `lag_unit == 'obs'` wird direkt der Punkt `i - lag_value` verwendet.
    """
    mode = normalize_transform_mode(transform)
    clean = _ensure_clean_sorted_points(points)
    if mode == "none" or not clean:
        return clean

    lag_n = normalize_lag_value(lag_value)
    unit = normalize_lag_unit(lag_unit)
    tol = max(0, int(tolerance_days))

    def _calc(cur_val: float, ref_val: float) -> float | None:
        if mode == "pct_chg":
            if abs(ref_val) <= 1e-12:
                return None
            return ((cur_val / ref_val) - 1.0) * 100.0
        return cur_val - ref_val

    out: list[tuple[date, float]] = []

    if unit == "obs":
        for i in range(lag_n, len(clean)):
            dt, val = clean[i]
            _, ref_val = clean[i - lag_n]
            res = _calc(val, ref_val)
            if res is not None:
                out.append((dt, res))
        return out

    freq = detect_series_frequency(clean)

    # Exaktes Perioden-Matching für monatliche / quartalsweise / jährliche Daten
    if freq == "monthly" and unit in ("M", "Q", "Y"):
        delta_m = lag_n * (12 if unit == "Y" else (3 if unit == "Q" else 1))
        by_month: dict[tuple[int, int], float] = {}
        for dt, val in clean:
            by_month[_month_key(dt)] = val
        for dt, val in clean:
            target_key = _shift_month_key(dt.year, dt.month, -delta_m)
            ref_val = by_month.get(target_key)
            if ref_val is None:
                continue
            res = _calc(val, ref_val)
            if res is not None:
                out.append((dt, res))
        return out

    if freq == "quarterly" and unit in ("Q", "Y"):
        delta_q = lag_n * (4 if unit == "Y" else 1)
        by_quarter: dict[tuple[int, int], float] = {}
        for dt, val in clean:
            by_quarter[_quarter_key(dt)] = val
        for dt, val in clean:
            q_yr, q_num = _quarter_key(dt)
            target_key = _shift_quarter_key(q_yr, q_num, -delta_q)
            ref_val = by_quarter.get(target_key)
            if ref_val is None:
                continue
            res = _calc(val, ref_val)
            if res is not None:
                out.append((dt, res))
        return out

    if freq == "annual" and unit == "Y":
        by_year: dict[int, float] = {}
        for dt, val in clean:
            by_year[dt.year] = val
        for dt, val in clean:
            ref_val = by_year.get(dt.year - lag_n)
            if ref_val is None:
                continue
            res = _calc(val, ref_val)
            if res is not None:
                out.append((dt, res))
        return out

    # Tägliche / wöchentliche / unregelmässige Daten: Annäherung an besten passenden Wert <= target_dt
    dates = [dt for dt, _ in clean]
    for dt, val in clean:
        if unit == "D":
            target_dt = dt - timedelta(days=lag_n)
        elif unit == "W":
            target_dt = dt - timedelta(days=lag_n * 7)
        elif unit == "M":
            target_dt = _subtract_months(dt, lag_n)
        elif unit == "Q":
            target_dt = _subtract_months(dt, lag_n * 3)
        else:  # "Y"
            target_dt = _subtract_months(dt, lag_n * 12)

        idx = bisect.bisect_right(dates, target_dt) - 1
        if idx < 0:
            continue
        ref_dt, ref_val = clean[idx]
        if (target_dt - ref_dt).days > tol:
            continue
        res = _calc(val, ref_val)
        if res is not None:
            out.append((dt, res))

    return out


def compute_lookback_start_date(
    start_date: str | date,
    series_items: Sequence[dict[str, Any]],
) -> date | str:
    """
    Berechnet ein vorverlagertes `start_date` für die DB-Abfrage, damit auch für die
    ersten Datenpunkte im Chart genügend Vorperioden-Werte für %Chg / AbsChg geladen werden.
    """
    if isinstance(start_date, datetime):
        base_dt = start_date.date()
    elif isinstance(start_date, date):
        base_dt = start_date
    else:
        try:
            base_dt = date.fromisoformat(str(start_date).strip()[:10])
        except ValueError:
            return start_date

    extra_days = 0
    for item in series_items or []:
        if not isinstance(item, dict):
            continue
        mode = normalize_transform_mode(item.get("transform"))
        if mode == "none":
            continue
        lag_n = normalize_lag_value(item.get("lag_value", 1))
        unit = normalize_lag_unit(item.get("lag_unit", "Y"))
        if unit == "D":
            days = lag_n + 14
        elif unit == "W":
            days = lag_n * 7 + 14
        elif unit == "M":
            days = lag_n * 31 + 20
        elif unit == "Q":
            days = lag_n * 93 + 25
        elif unit == "Y":
            days = lag_n * 366 + 30
        else:  # "obs" (konservativer Puffer, auch für Monatsdaten geeignet)
            days = lag_n * 32 + 30
        if days > extra_days:
            extra_days = days

    if extra_days <= 0:
        return base_dt
    candidate = base_dt - timedelta(days=extra_days)
    # MSSQL DATETIME-Kompatibilität
    return max(candidate, date(1753, 1, 1))


def format_transform_suffix(
    transform: str | None,
    lag_value: int = 1,
    lag_unit: str = "Y",
) -> str:
    """Erzeugt ein kompaktes Legenden-Suffix für transformierte DB-Chart-Reihen."""
    mode = normalize_transform_mode(transform)
    if mode == "none":
        return ""
    lag_n = normalize_lag_value(lag_value)
    unit = normalize_lag_unit(lag_unit)

    if lag_n == 1 and unit == "Y":
        tag = "YoY"
    elif lag_n == 1 and unit == "M":
        tag = "MoM"
    elif lag_n == 1 and unit == "Q":
        tag = "QoQ"
    elif unit == "obs":
        tag = f"{lag_n} Beob."
    else:
        unit_de = "J" if unit == "Y" else unit
        tag = f"{lag_n}{unit_de}"

    return f" (% {tag})" if mode == "pct_chg" else f" (Δ {tag})"
