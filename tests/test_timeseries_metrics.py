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
from schemas.article import ArticleDocument, ArticleMetadata, TableBlock, TableCellBinding, TableColumn
from services.renderer import render_publication_package, render_web_html
from services.table_data import resolve_blocks_table_bindings, resolve_table_cell_bindings_map
from services.timeseries_metrics import compute_metric, normalize_metric_id


def test_compute_metric_ytd_mtd_qtd_and_missing_before_period():
    pts = [
        (datetime.date(2025, 12, 30), 100.0),  # Referenz für YTD 2026
        (datetime.date(2026, 3, 31), 110.0),   # Referenz für QTD Q2 & MTD Apr
        (datetime.date(2026, 4, 15), 121.0),   # Aktueller Stand
    ]
    val_ytd, dt_ytd = compute_metric(pts, "ytd_pct")
    assert dt_ytd == datetime.date(2026, 4, 15)
    assert math.isclose(val_ytd, 21.0, rel_tol=1e-9)

    val_qtd, _ = compute_metric(pts, "qtd_pct")
    assert math.isclose(val_qtd, 10.0, rel_tol=1e-9)

    val_mtd, _ = compute_metric(pts, "mtd_pct")
    assert math.isclose(val_mtd, 10.0, rel_tol=1e-9)

    # Keine Werte vor Periodenstart -> None (#NA)
    pts_no_prior = [
        (datetime.date(2026, 4, 1), 100.0),
        (datetime.date(2026, 4, 15), 105.0),
    ]
    assert compute_metric(pts_no_prior, "ytd_pct")[0] is None
    assert compute_metric(pts_no_prior, "qtd_pct")[0] is None
    assert compute_metric(pts_no_prior, "mtd_pct")[0] is None


def test_compute_metric_52w_high_low_and_rolling_returns():
    pts = [
        (datetime.date(2025, 1, 10), 50.0),     # > 52 Wochen vor 2026-06-15 -> nicht im 52W Fenster
        (datetime.date(2025, 6, 15), 100.0),    # 1J Referenz
        (datetime.date(2025, 9, 15), 140.0),    # 52W High
        (datetime.date(2026, 3, 15), 80.0),     # 3M Referenz & 52W Low
        (datetime.date(2026, 5, 15), 100.0),    # 1M Referenz
        (datetime.date(2026, 6, 15), 120.0),    # Letzter Stand
    ]
    assert compute_metric(pts, "52w_high")[0] == 140.0
    assert compute_metric(pts, "52w_low")[0] == 80.0
    assert math.isclose(compute_metric(pts, "1m_pct")[0], 20.0, rel_tol=1e-9)
    assert math.isclose(compute_metric(pts, "3m_pct")[0], 50.0, rel_tol=1e-9)
    assert math.isclose(compute_metric(pts, "1y_pct")[0], 20.0, rel_tol=1e-9)


def test_compute_metric_moving_averages_and_insufficient_data():
    base = datetime.date(2026, 1, 1)
    pts_60 = [(base + datetime.timedelta(days=i), float(i + 1)) for i in range(60)]

    ma50, dt50 = compute_metric(pts_60, "ma_50")
    assert dt50 == base + datetime.timedelta(days=59)
    # Durchschnitt der letzten 50 Zahlen: 11..60 -> (11+60)/2 = 35.5
    assert math.isclose(ma50, 35.5, rel_tol=1e-9)

    # Weniger als 200 Werte -> None (#NA)
    ma200_missing, _ = compute_metric(pts_60, "ma_200")
    assert ma200_missing is None

    pts_200 = [(base + datetime.timedelta(days=i), float(i + 1)) for i in range(200)]
    ma200, _ = compute_metric(pts_200, "ma_200")
    assert math.isclose(ma200, 100.5, rel_tol=1e-9)


def test_normalize_metric_id_fallback():
    assert normalize_metric_id("YTD_PCT") == "ytd_pct"
    assert normalize_metric_id("invalid_metric") == "latest"
    assert normalize_metric_id(None) == "latest"


def test_table_integration_with_metrics_and_stichtag():
    init_db_and_seed()
    ticker = "METRIC_TEST_IDX"
    with get_db_session() as session:
        session.query(TimeSeriesModel).filter(TimeSeriesModel.ticker == ticker).delete()
        points = [
            (datetime.date(2025, 12, 30), 1000.0),
            (datetime.date(2026, 3, 31), 1050.0),
            (datetime.date(2026, 6, 15), 1200.0),  # 52W High
            (datetime.date(2026, 10, 15), 1100.0), # Stand vor Stichtag 2026-10-31
            (datetime.date(2026, 11, 20), 1250.0), # Stand nach Stichtag
        ]
        for dt, val in points:
            session.add(TimeSeriesModel(ticker=ticker, date=dt, name="Metric Test Index", value=val))

    tbl = TableBlock(
        columns=[
            TableColumn(field="col_1", title="Index"),
            TableColumn(field="col_2", title="Stand"),
            TableColumn(field="col_3", title="YTD"),
            TableColumn(field="col_4", title="52W Hoch"),
            TableColumn(field="col_5", title="MA 200"),
        ],
        rows=[{"col_1": "Test", "col_2": "", "col_3": "", "col_4": "", "col_5": ""}],
        cell_bindings={
            "0:col_2": TableCellBinding(ticker=ticker, metric="latest", decimals=2),
            "0:col_3": TableCellBinding(ticker=ticker, metric="ytd_pct", decimals=1, suffix=" %"),
            "0:col_4": TableCellBinding(ticker=ticker, metric="52w_high", decimals=0),
            "0:col_5": TableCellBinding(ticker=ticker, metric="ma_200", decimals=2),
        },
    )

    # Draft: nutzt tatsächlich letzten Punkt (2026-11-20 -> 1250 -> YTD +25.0 %, 52W Hoch 1'250, MA200 #NA)
    resolved_draft = resolve_blocks_table_bindings([tbl.model_dump()], doc_status="draft", publication_date="2026-10-31")
    r_draft = resolved_draft[0]["rows"][0]
    assert r_draft["col_2"] == "1'250.00"
    assert r_draft["col_3"] == "25.0 %"
    assert r_draft["col_4"] == "1'250"
    assert r_draft["col_5"] == "#NA"

    # Published / Stichtag 2026-10-31: nutzt Daten <= 2026-10-31 (1100 -> YTD +10.0 %, 52W Hoch 1'200)
    doc_pub = ArticleDocument(
        status="published",
        metadata=ArticleMetadata(title="Metric Test", publication_date="2026-10-31"),
        blocks=[tbl],
    )
    html_pub = render_web_html(doc_pub)
    assert "1&#39;100.00" in html_pub
    assert "10.0" in html_pub
    assert "1&#39;200" in html_pub
    assert "#NA" in html_pub

    # Publikationspaket (auch bei status='review') erzwingt Stichtag
    doc_rev = ArticleDocument(
        status="review",
        metadata=ArticleMetadata(title="Metric Test", publication_date="2026-10-31"),
        blocks=[tbl],
    )
    pdf_bytes, pkg_html = render_publication_package(doc_rev, strict_pdf=True)
    assert pdf_bytes is not None and len(pdf_bytes) > 100
    assert "1&#39;100.00" in pkg_html

    # Editor-Live-Auflösung via resolve_table_cell_bindings_map
    map_res = resolve_table_cell_bindings_map(
        {k: v.model_dump() for k, v in tbl.cell_bindings.items()},
        doc_status="draft",
        publication_date="2026-10-31",
    )
    assert map_res["0:col_3"]["formatted"] == "25.0 %"
    assert map_res["0:col_3"]["found"] is True
    assert map_res["0:col_5"]["formatted"] == "#NA"
    assert map_res["0:col_5"]["found"] is False
