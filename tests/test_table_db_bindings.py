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
from database.repository import init_db_and_seed, query_latest_timeseries_values
from schemas.article import ArticleDocument, ArticleMetadata, TableBlock, TableCellBinding, TableColumn
from services.renderer import render_docx_bytes, render_publication_package, render_web_html
from services.table_data import (
    format_market_value,
    get_effective_table_max_date,
    resolve_blocks_table_bindings,
)


def _seed_test_ticker(ticker: str, points: list[tuple[datetime.date, float | None]], name: str = "Test Series") -> None:
    init_db_and_seed()
    with get_db_session() as session:
        session.query(TimeSeriesModel).filter(TimeSeriesModel.ticker == ticker).delete()
        for dt, val in points:
            session.add(TimeSeriesModel(ticker=ticker, date=dt, name=name, value=val))


def test_format_market_value_swiss_thousands_and_affixes():
    assert format_market_value(12345.678) == "12'345.68"
    assert format_market_value(12345.678, decimals=1, suffix=" %") == "12'345.7 %"
    assert format_market_value(12345.6, decimals=2, prefix="CHF ") == "CHF 12'345.60"
    assert format_market_value(12345.678, decimals=2, thousands_sep=False) == "12345.68"
    assert format_market_value(-1234.5, decimals=2) == "-1'234.50"
    assert format_market_value(-0.001, decimals=2) == "0.00"
    assert format_market_value(None, prefix="CHF ", suffix=" %") == "#NA"
    assert format_market_value(math.nan) == "#NA"
    assert format_market_value(math.inf) == "#NA"


def test_query_latest_timeseries_values_with_special_chars_and_cutoff():
    ticker_special = "^TEST_SMI/CH.1"
    _seed_test_ticker(
        ticker_special,
        [
            (datetime.date(2026, 1, 15), 11500.25),
            (datetime.date(2026, 6, 30), 12345.678),
            (datetime.date(2026, 12, 1), 13000.5),
            (datetime.date(2026, 12, 2), None),  # None darf nicht den letzten gültigen Wert verdrängen
        ],
        name="Special Ticker",
    )

    latest_all = query_latest_timeseries_values([ticker_special])
    assert ticker_special in latest_all
    assert latest_all[ticker_special]["date"] == datetime.date(2026, 12, 1)
    assert latest_all[ticker_special]["value"] == 13000.5

    latest_cutoff = query_latest_timeseries_values([ticker_special], max_date="2026-07-15")
    assert ticker_special in latest_cutoff
    assert latest_cutoff[ticker_special]["date"] == datetime.date(2026, 6, 30)
    assert latest_cutoff[ticker_special]["value"] == 12345.678

    missing = query_latest_timeseries_values(["NON_EXISTENT_TICKER_XYZ"])
    assert missing == {}


def test_table_cell_binding_schema_normalization():
    blk = TableBlock(
        columns=[
            TableColumn(field="col_1", title="Index"),
            TableColumn(field="col_2", title="Stand"),
        ],
        rows=[
            {"col_1": "SMI", "col_2": ""},
        ],
        cell_bindings={
            "0:col_2": TableCellBinding(ticker="  SMI  ", decimals=2, suffix=" Pkt"),
            "5:col_2": TableCellBinding(ticker="SMI"),  # out of bounds row
            "0:col_99": TableCellBinding(ticker="SMI"),  # invalid column
        },
    )
    assert list(blk.cell_bindings.keys()) == ["0:col_2"]
    assert blk.cell_bindings["0:col_2"].ticker == "SMI"
    assert blk.cell_bindings["0:col_2"].thousands_sep is True


def test_stichtag_logic_draft_vs_published_and_outputs():
    ticker = "TBL_TEST_IDX"
    _seed_test_ticker(
        ticker,
        [
            (datetime.date(2026, 10, 15), 10123.45),
            (datetime.date(2026, 11, 20), 10999.99),
        ],
        name="Table Test Index",
    )

    tbl = TableBlock(
        columns=[
            TableColumn(field="col_1", title="Name"),
            TableColumn(field="col_2", title="Wert"),
            TableColumn(field="col_3", title="Fehlend"),
        ],
        rows=[
            {"col_1": "Normaler Text: TBL_TEST_IDX", "col_2": "0.00", "col_3": "0.00"},
        ],
        cell_bindings={
            "0:col_2": TableCellBinding(ticker=ticker, decimals=2, prefix="CHF ", thousands_sep=True),
            "0:col_3": TableCellBinding(ticker="DOES_NOT_EXIST", decimals=2, suffix=" %"),
        },
    )

    doc_draft = ArticleDocument(
        status="draft",
        metadata=ArticleMetadata(title="Test", publication_date="2026-10-31"),
        blocks=[tbl],
    )
    assert get_effective_table_max_date(doc_draft.status, doc_draft.metadata.publication_date) is None
    html_draft = render_web_html(doc_draft)
    # Draft nimmt den tatsächlich letzten Wert (2026-11-20 -> 10'999.99)
    assert "CHF\u00a010&#39;999.99" in html_draft or "CHF 10&#39;999.99" in html_draft or "10&#39;999.99" in html_draft
    # Normaler Text bleibt unverändert und wird nicht als Ticker interpretiert
    assert "Normaler Text: TBL_TEST_IDX" in html_draft
    # Fehlender Ticker -> #NA
    assert "#NA" in html_draft

    doc_pub = ArticleDocument(
        status="published",
        metadata=ArticleMetadata(title="Test", publication_date="2026-10-31"),
        blocks=[tbl],
    )
    assert get_effective_table_max_date(doc_pub.status, doc_pub.metadata.publication_date) == "2026-10-31"
    html_pub = render_web_html(doc_pub)
    # Publiziert nutzt Stichtag 2026-10-31 -> Wert vom 2026-10-15 (10'123.45)
    assert "10&#39;123.45" in html_pub
    assert "10&#39;999.99" not in html_pub

    # Auch render_publication_package bei status='review' muss Stichtag publication_date verwenden
    doc_review = ArticleDocument(
        status="review",
        metadata=ArticleMetadata(title="Test", publication_date="2026-10-31"),
        blocks=[tbl],
    )
    pdf_bytes, pkg_html = render_publication_package(doc_review, strict_pdf=True)
    assert pdf_bytes is not None and len(pdf_bytes) > 100
    assert "10&#39;123.45" in pkg_html
    assert "10&#39;999.99" not in pkg_html

    # DOCX-Export funktioniert ebenfalls ohne Fehler
    docx_bytes = render_docx_bytes(doc_pub)
    assert len(docx_bytes) > 1000

    # Direkte Block-Auflösung
    resolved = resolve_blocks_table_bindings([tbl.model_dump()], doc_status="published", publication_date="2026-10-31")
    assert resolved[0]["rows"][0]["col_2"] == "CHF 10'123.45"
    assert resolved[0]["rows"][0]["col_3"] == "#NA"
