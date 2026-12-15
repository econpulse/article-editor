from __future__ import annotations

import datetime
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database.connection import get_db_session
from database.models import TimeSeriesModel
from database.repository import init_db_and_seed
from schemas.article import DbChartBlock, TimeSeriesItem
from services.chart_generator import generate_db_chart_svg
from services.timeseries_metrics import (
    compute_lookback_start_date,
    detect_series_frequency,
    format_transform_suffix,
    transform_timeseries_change,
)


def test_monthly_yoy_and_mom_with_missing_october_2025():
    # US-CPI Szenario: Oktober 2025 fehlt komplett
    pts = [
        (datetime.date(2025, 9, 30), 100.0),
        # 2025-10 fehlt!
        (datetime.date(2025, 11, 30), 102.0),
        (datetime.date(2025, 12, 31), 103.0),
        (datetime.date(2026, 9, 30), 105.0),
        (datetime.date(2026, 10, 31), 106.0),
        (datetime.date(2026, 11, 30), 107.1),
    ]
    assert detect_series_frequency(pts) == "monthly"

    # % YoY (1 Y):
    # - 2026-09 gegen 2025-09: +5.0 %
    # - 2026-10: kein 2025-10 vorhanden -> darf NICHT gegen 2025-09 gerechnet werden (Lücke!)
    # - 2026-11 gegen 2025-11: (107.1 / 102.0 - 1) * 100 = +5.0 %
    yoy = transform_timeseries_change(pts, transform="pct_chg", lag_value=1, lag_unit="Y")
    yoy_map = dict(yoy)
    assert datetime.date(2026, 10, 31) not in yoy_map
    assert math.isclose(yoy_map[datetime.date(2026, 9, 30)], 5.0, rel_tol=1e-9)
    assert math.isclose(yoy_map[datetime.date(2026, 11, 30)], 5.0, rel_tol=1e-9)

    # % MoM (1 M):
    # - 2025-11: kein 2025-10 vorhanden -> entfällt!
    # - 2025-12 gegen 2025-11: (103 / 102 - 1) * 100
    # - 2026-10 gegen 2026-09: (106 / 105 - 1) * 100
    # - 2026-11 gegen 2026-10: (107.1 / 106 - 1) * 100
    mom = transform_timeseries_change(pts, transform="pct_chg", lag_value=1, lag_unit="M")
    mom_map = dict(mom)
    assert datetime.date(2025, 11, 30) not in mom_map
    assert datetime.date(2025, 12, 31) in mom_map
    assert datetime.date(2026, 10, 31) in mom_map
    assert datetime.date(2026, 11, 30) in mom_map


def test_quarterly_qoq_and_missing_quarter():
    pts = [
        (datetime.date(2024, 12, 31), 98.0),
        (datetime.date(2025, 3, 31), 100.0),
        # Q2 2025 fehlt
        (datetime.date(2025, 9, 30), 104.0),
        (datetime.date(2025, 12, 31), 106.0),
    ]
    assert detect_series_frequency(pts) == "quarterly"
    qoq = dict(transform_timeseries_change(pts, transform="pct_chg", lag_value=1, lag_unit="Q"))
    assert datetime.date(2025, 9, 30) not in qoq  # Q2 fehlt
    assert math.isclose(qoq[datetime.date(2025, 12, 31)], ((106.0 / 104.0) - 1.0) * 100.0, rel_tol=1e-9)


def test_daily_series_tolerance_matching_and_abs_chg():
    # Tägliche Daten (inkl. Wochenende-Fallback auf Freitag)
    pts = [
        (datetime.date(2025, 12, 12), 100.0),  # Freitag
        # 2025-12-13 / 14 Wochenende
        (datetime.date(2025, 12, 15), 101.0),
        (datetime.date(2025, 12, 16), 102.0),
        (datetime.date(2026, 12, 13), 110.0),  # Sonntag -> 1Y zurück ist 2025-12-13 (Sa) -> bester Punkt <= target ist Freitag 2025-12-12 (100.0)
        (datetime.date(2026, 12, 16), 112.2),  # 1Y zurück ist 2025-12-16 (102.0) -> +10.0 %
    ]
    assert detect_series_frequency(pts) == "daily"

    yoy = dict(transform_timeseries_change(pts, transform="pct_chg", lag_value=1, lag_unit="Y", tolerance_days=10))
    assert math.isclose(yoy[datetime.date(2026, 12, 13)], 10.0, rel_tol=1e-9)
    assert math.isclose(yoy[datetime.date(2026, 12, 16)], 10.0, rel_tol=1e-9)

    abs_obs = dict(transform_timeseries_change(pts, transform="abs_chg", lag_value=1, lag_unit="obs"))
    assert math.isclose(abs_obs[datetime.date(2025, 12, 16)], 1.0, rel_tol=1e-9)


def test_lookback_and_db_chart_svg_generation():
    init_db_and_seed()
    ticker = "CPI_LAG_TEST"
    with get_db_session() as session:
        session.query(TimeSeriesModel).filter(TimeSeriesModel.ticker == ticker).delete()
        # 2021 (Lookback-Jahr) + 2022 (Anzeige ab 2022-01-01)
        data = [
            (datetime.date(2021, 1, 31), 100.0),
            (datetime.date(2021, 2, 28), 100.5),
            (datetime.date(2021, 3, 31), 101.0),
            (datetime.date(2022, 1, 31), 103.0),
            (datetime.date(2022, 2, 28), 104.52),
            (datetime.date(2022, 3, 31), 106.05),
        ]
        for dt, val in data:
            session.add(TimeSeriesModel(ticker=ticker, date=dt, name="US CPI Test", value=val))

    blk = DbChartBlock(
        title="Inflation YoY",
        start_date="2022-01-01",
        series=[
            TimeSeriesItem(
                ticker=ticker,
                chart_type="bar",
                transform="pct_chg",
                lag_value=1,
                lag_unit="Y",
            )
        ],
    )
    assert blk.series[0].transform == "pct_chg"
    assert format_transform_suffix("pct_chg", 1, "Y") == " (% YoY)"
    assert format_transform_suffix("abs_chg", 3, "M") == " (Δ 3M)"

    lookback_dt = compute_lookback_start_date("2022-01-01", [s.model_dump() for s in blk.series])
    assert lookback_dt < datetime.date(2021, 1, 1)

    svg = generate_db_chart_svg(blk.model_dump(), embed_fonts=False)
    assert "<svg" in svg
    assert "US CPI Test (% YoY)" in svg


def test_auto_legend_aligns_columns_vertically():
    from services.chart_common import layout_legend_items

    labels = [
        "SNB Leitzins (CHF)",
        "EZB Einlagesatz (EUR)",
        "US Fed Funds Rate (USD)",
        "Eidgenossen 10J Rendite (%)",
        "Inflation Schweiz YoY (%)",
    ]
    layout = layout_legend_items(
        labels=labels,
        font_size=20.5,
        max_width=760.0,
        icon_area_width=34.0,
        explicit_columns=None,
    )
    assert layout.effective_columns == 2
    assert len(layout.items) == 5
    # Spalte 1 (SNB, US Fed, Inflation) startet bei x = 0.0
    assert layout.items[0].x_offset == 0.0
    assert layout.items[2].x_offset == 0.0
    assert layout.items[4].x_offset == 0.0
    # Spalte 2 (EZB, Eidgenossen) ist vertikal exakt bündig ausgerichtet
    assert layout.items[1].x_offset == layout.items[3].x_offset
    assert layout.items[1].x_offset > 0.0
