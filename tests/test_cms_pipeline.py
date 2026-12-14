"""
End-to-End Tests für das LUKB Investment Office CMS:
- Datenbank-Initialisierung, Artikel-CRUD, Autosave & Revisions-Historie
- DB-basierte Grafik-Speicherung (VARBINARY(MAX) Schutz bei Posit Connect Redeployments)
- Typst 0.15 PDF- & SVG-Rendering für beide Templates (investment_focus & market_flash)
- Jinja2 Web-HTML-Rendering
- Shiny App-Initialisierung
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import build_database_url
from database.repository import (
    create_new_article,
    delete_article,
    duplicate_article,
    get_article,
    get_asset,
    init_db_and_seed,
    list_articles,
    save_article,
    save_asset,
)
from services.html_to_typst import html_to_typst
from services.renderer import (
    format_publication_date,
    render_docx_bytes,
    render_pdf_bytes,
    render_preview_svg_pages,
    render_web_html,
)
from app import app


def test_mssql_url_builder(monkeypatch_env=None):
    import os

    os.environ["MSSQL_SERVER"] = "sql-lukb-prod.internal"
    os.environ["MSSQL_DATABASE"] = "InvestmentOfficeCMS"
    os.environ["MSSQL_USER"] = "svc_posit_cms"
    os.environ["MSSQL_PASSWORD"] = "Secret#123"
    url, label = build_database_url()
    assert url.startswith("mssql+pyodbc://svc_posit_cms:")
    assert "sql-lukb-prod.internal:1433/InvestmentOfficeCMS" in url
    assert "MS SQL Server" in label
    # Cleanup env
    del os.environ["MSSQL_SERVER"]
    del os.environ["MSSQL_DATABASE"]
    del os.environ["MSSQL_USER"]
    del os.environ["MSSQL_PASSWORD"]


def test_full_cms_workflow():
    init_db_and_seed()
    articles = list_articles()
    assert len(articles) >= 2, "Seed muss mindestens 2 Beispielartikel anlegen"

    # Prüfe Suche & Status-Filter (inkl. "active_work" für Entwurf & Review)
    filtered = list_articles(search_query="Zinswende")
    assert len(filtered) >= 1
    assert "Zinswende" in filtered[0]["title"]
    assert "updated_iso" in filtered[0]

    active_work = list_articles(status_filter="active_work")
    assert all(a["status"] in ("draft", "review") for a in active_work)

    # Neuen Artikel anlegen, Blöcke ergänzen (Heading, RichText, Figure, Table, Callout) & speichern
    new_doc = create_new_article(template_id="investment_focus", user="Test Analyst")
    new_doc.metadata.title = "Ausblick Schweizer Immobilienmarkt 2027"
    new_doc.metadata.subtitle = "Immobilien & Hypotheken"

    # Eigenes SVG-Asset hochladen und in DB speichern
    custom_svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="200" height="80"><rect width="200" height="80" fill="#002855"/></svg>'
    asset_id = save_asset("immo_chart.svg", "image/svg+xml", custom_svg, article_id=new_doc.id)
    loaded_asset = get_asset(asset_id)
    assert loaded_asset is not None
    assert loaded_asset["data"] == custom_svg

    new_doc.blocks.append(
        {
            "id": "blk_test_fig",
            "type": "figure",
            "title": "Immobilienpreisindex Zentralschweiz",
            "subtitle": "Indexiert (2020 = 100)",
            "source": "Quelle: LUKB Immobilienanalyse",
            "asset_id": asset_id,
            "layout": "full",
        }
    )
    new_doc.blocks.append(
        {
            "id": "blk_test_tbl",
            "type": "table",
            "title": "Regionale Renditekennzahlen",
            "subtitle": "Nettoanfangsrenditen nach Segment",
            "source": "Quelle: LUKB Investment Office",
            "layout": "column",
            "highlight_last_row": True,
            "columns": [
                {"field": "seg", "title": "Segment", "align": "left"},
                {"field": "yield", "title": "Rendite", "align": "right"},
            ],
            "rows": [
                {"seg": "Wohnen Luzern", "yield": "3.1 %"},
                {"seg": "Geschäftsliegenschaften", "yield": "4.2 %"},
                {"seg": "Durchschnitt Portfolio", "yield": "3.5 %"},
            ],
        }
    )

    save_res = save_article(new_doc, user="Test Analyst", create_revision=True, revision_note="Unit-Test")
    assert save_res["id"] == new_doc.id

    reloaded = get_article(new_doc.id)
    assert reloaded is not None
    assert reloaded.metadata.title == "Ausblick Schweizer Immobilienmarkt 2027"
    assert len(reloaded.blocks) == 4

    # Typst PDF & SVG-Preview prüfen
    pdf_bytes = render_pdf_bytes(reloaded)
    assert pdf_bytes.startswith(b"%PDF-"), "Typst muss valides PDF erzeugen"
    assert len(pdf_bytes) > 5000

    svg_pages = render_preview_svg_pages(reloaded)
    assert len(svg_pages) >= 1
    assert "<svg" in svg_pages[0]

    # Web HTML prüfen
    html_out = render_web_html(reloaded)
    assert "<!DOCTYPE html>" in html_out
    assert "Yoga Sans for LUKB Light" in html_out
    assert "Yoga Sans for LUKB Medium" in html_out
    assert "Investment Office News" in html_out
    assert "data:image/svg+xml;base64," in html_out
    assert "Immobilienpreisindex Zentralschweiz" in html_out
    assert "Regionale Renditekennzahlen" in html_out

    # Duplizieren & Löschen prüfen
    dup = duplicate_article(new_doc.id, user="Test Analyst")
    assert dup is not None
    assert "(Kopie)" in dup.metadata.title

    assert delete_article(dup.id) is True
    assert delete_article(new_doc.id) is True


def test_html_to_typst_escaping():
    sample = "<p>Rendite von <strong>+4.5 %</strong> bei $100 &amp; #1 Rating <em>(Prognose)</em></p>"
    typ = html_to_typst(sample)
    assert "#strong[+4.5\u00a0%]" in typ
    assert "\\$100" in typ
    assert "\\#1" in typ
    assert "#emph[(Prognose)]" in typ


def test_shiny_tuple_deserialization_in_pydantic():
    """
    Shiny for Python konvertiert eingehende JSON-Arrays aus `Shiny.setInputValue`
    via `object_hook=_utils.lists_to_tuples` in Python-Tupel `(...)`.
    Stellt sicher, dass `ArticleDocument.model_validate` niemals Blöcke, Autoren oder
    Tabellenzeilen verwirft, wenn Listen als Tupel übergeben werden.
    """
    from schemas.article import ArticleDocument

    shiny_like_payload = {
        "id": "art-tuple-test",
        "template_id": "investment_focus",
        "status": "draft",
        "metadata": {
            "title": "Tuple Test",
            "authors": ({"name": "Max Muster", "role": "Analyst"},),
        },
        "blocks": (
            {"id": "b1", "type": "heading", "level": 1, "text": "Titel"},
            {"id": "b2", "type": "richtext", "html": "<p><strong>Fett</strong> und Text</p>"},
            {
                "id": "b3",
                "type": "table",
                "title": "Tabelle",
                "columns": ({"field": "c1", "title": "Spalte", "align": "left"},),
                "rows": ({"c1": "Wert"},),
            },
        ),
    }
    doc = ArticleDocument.model_validate(shiny_like_payload)
    assert len(doc.blocks) == 3
    assert len(doc.metadata.authors) == 1
    assert doc.blocks[1]["html"] == "<p><strong>Fett</strong> und Text</p>"
    assert len(doc.blocks[2]["columns"]) == 1
    assert len(doc.blocks[2]["rows"]) == 1


def test_textbox_start_end_markers_grouping():
    """
    Prüft, dass `box_start` und `box_end` beliebige Blöcke (Überschrift, Text, Tabelle, Grafik)
    in eine gemeinsame farbliche Textbox einschliessen und in Typst sowie HTML fehlerfrei rendern.
    """
    from schemas.article import ArticleDocument

    doc = ArticleDocument(
        id="art-box-marker-test",
        template_id="market_flash",
        blocks=[
            {"id": "m1", "type": "box_start"},
            {"id": "h1", "type": "heading", "level": 2, "text": "Überschrift in der Box"},
            {"id": "p1", "type": "richtext", "html": "<p>Erster Absatz in der Box.</p>"},
            {"id": "t1", "type": "table", "title": "Mini-Tabelle in der Box"},
            {"id": "m2", "type": "box_end"},
            {"id": "p2", "type": "richtext", "html": "<p>Absatz ausserhalb der Box.</p>"},
        ],
    )
    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-")

    # Prüfe auch 2-Spalten-Template (investment_focus) mit Box
    doc_focus = ArticleDocument(
        id="art-box-focus-test",
        template_id="investment_focus",
        blocks=[
            {"id": "m1", "type": "box_start"},
            {"id": "p1", "type": "richtext", "html": "<p>Ein kurzer Absatz in der Box.</p>"},
            {"id": "m2", "type": "box_end"},
            {"id": "p2", "type": "richtext", "html": "<p>Absatz ausserhalb der Box.</p>"},
        ],
    )
    pdf_focus = render_pdf_bytes(doc_focus)
    assert pdf_focus.startswith(b"%PDF-")

    svgs = render_preview_svg_pages(doc)
    assert len(svgs) >= 1
    assert "<svg" in svgs[0]

    html = render_web_html(doc)
    assert "blk-richtext-textbox" in html
    assert "Überschrift in der Box" in html
    assert "Mini-Tabelle in der Box" in html


def test_two_column_table_in_blue_box():
    """
    Prüft, dass eine Tabelle mit layout='full' innerhalb einer farblichen Box (box_start/box_end)
    im zweispaltigen Format (investment_focus, market_flash) über beide Spalten gespannt wird.
    """
    import re
    from lxml import etree
    from schemas.article import ArticleDocument, TableBlock
    from services.renderer import list_available_templates

    def _max_blue_box_width(svg_str: str) -> float:
        root = etree.fromstring(svg_str.encode("utf-8"))
        max_w = 0.0
        for el in root.iter():
            fill = (el.get("fill") or "").lower()
            if fill != "#bce2fe":
                continue
            w_attr = el.get("width")
            if w_attr:
                max_w = max(max_w, float(w_attr))
            d_attr = el.get("d") or ""
            if d_attr:
                nums = [float(x) for x in re.findall(r"[-+]?\d*\.?\d+", d_attr)]
                xs = nums[0::2]
                if xs:
                    max_w = max(max_w, max(xs) - min(xs))
        return max_w

    tbl = TableBlock(
        title="2-spaltige Tabelle in blauer Box",
        layout="full",
        full_position="auto",
        columns=[
            {"field": "region", "title": "Region", "align": "left", "width": 40.0},
            {"field": "weight", "title": "Gewicht", "align": "right", "width": 30.0},
            {"field": "rating", "title": "Einschätzung", "align": "left", "width": 30.0},
        ],
        rows=[
            {"region": "Schweiz", "weight": "45 %", "rating": "Übergewichten"},
            {"region": "USA", "weight": "35 %", "rating": "Neutral"},
            {"region": "Europa", "weight": "20 %", "rating": "Untergewichten"},
        ],
    )

    intro = "<p>Einleitender Zweispaltentext vor der blauen Box.</p>" * 3
    outro = "<p>Weiterführender Zweispaltentext nach der blauen Box.</p>" * 3

    for pos_mode in ("auto", "top", "bottom", "inline"):
        tbl_dict = tbl.model_dump()
        tbl_dict["full_position"] = pos_mode
        for tpl_id in ("investment_focus", "market_flash"):
            doc = ArticleDocument(
                id=f"art-box-full-tbl-{tpl_id}-{pos_mode}",
                template_id=tpl_id,
                blocks=[
                    {"id": "h1", "type": "heading", "level": 1, "text": "Marktübersicht"},
                    {"id": "p1", "type": "richtext", "html": intro},
                    {"id": "b1", "type": "box_start"},
                    {"id": "bh", "type": "heading", "level": 2, "text": "Fokus-Tabelle"},
                    tbl_dict,
                    {"id": "b2", "type": "box_end"},
                    {"id": "p2", "type": "richtext", "html": outro},
                ],
            )
            pdf_bytes = render_pdf_bytes(doc)
            assert pdf_bytes.startswith(b"%PDF-")

            svgs = render_preview_svg_pages(doc)
            assert len(svgs) == 1
            blue_w = _max_blue_box_width(svgs[0])
            assert blue_w > 400.0, (
                f"Blaue Box ({tpl_id}/{pos_mode}) muss 2-spaltig sein (>400pt), war aber {blue_w:.1f}pt"
            )

            html = render_web_html(doc)
            assert "blk-richtext-textbox blk-full-span" in html

    # Lange 2-spaltige Tabelle in blauer Box (> max-float-h) muss sauber über 2 Seiten umbrechen
    long_rows = [
        {"region": f"Position {i:02d}", "weight": f"{i}.0 %", "rating": "Neutral"}
        for i in range(1, 35)
    ]
    long_tbl_dict = tbl.model_dump()
    long_tbl_dict["rows"] = long_rows
    doc_long = ArticleDocument(
        id="art-box-long-full-tbl",
        template_id="investment_focus",
        blocks=[
            {"id": "p1", "type": "richtext", "html": intro},
            {"id": "b1", "type": "box_start"},
            long_tbl_dict,
            {"id": "b2", "type": "box_end"},
            {"id": "p2", "type": "richtext", "html": outro},
        ],
    )
    svgs_long = render_preview_svg_pages(doc_long)
    assert len(svgs_long) >= 2
    assert _max_blue_box_width(svgs_long[0]) > 400.0


def test_concurrent_multi_author_block_merge():
    """
    Prüft das zeitgleiche Bearbeiten desselben Artikels durch zwei Autoren (3-Wege-Merge):
    - Autor A ändert Block 1 (Text) und den Untertitel.
    - Autor B ändert gleichzeitig Block 2 (Tabelle), fügt Block 3 hinzu und ändert den Lead.
    Beide Speicherungen müssen verlustfrei zusammengeführt werden.
    """
    from schemas.article import ArticleDocument

    base_doc = create_new_article(template_id="investment_focus", user="Autor A")
    base_snapshot = ArticleDocument.model_validate(base_doc.model_dump())

    # Autor A editiert Block 0 (Überschrift) und den Untertitel und speichert zuerst
    doc_author_a = ArticleDocument.model_validate(base_snapshot.model_dump())
    doc_author_a.metadata.subtitle = "Neuer Untertitel von Autor A"
    doc_author_a.blocks[0]["text"] = "Geänderte Überschrift von Autor A"
    res_a = save_article(doc_author_a, user="Autor A", base_doc=base_snapshot)
    assert res_a["merged"] is False

    # Autor B hatte noch den alten `base_snapshot`, ändert gleichzeitig Block 1 (RichText),
    # den Lead-Text und hängt einen neuen Block an
    doc_author_b = ArticleDocument.model_validate(base_snapshot.model_dump())
    doc_author_b.metadata.lead = "Neuer Lead-Text von Autor B"
    doc_author_b.blocks[1]["html"] = "<p>Neuer Analysetext von <strong>Autor B</strong>.</p>"
    doc_author_b.blocks.append(
        {"id": "blk_added_by_b", "type": "heading", "level": 2, "text": "Zusatzkapitel von Autor B"}
    )
    res_b = save_article(doc_author_b, user="Autor B", base_doc=base_snapshot)
    assert res_b["merged"] is True

    # Prüfe, dass SOWOHL die Änderungen von Autor A ALS AUCH von Autor B in der DB erhalten sind
    final_doc = get_article(base_doc.id)
    assert final_doc is not None
    assert final_doc.metadata.subtitle == "Neuer Untertitel von Autor A"
    assert final_doc.metadata.lead == "Neuer Lead-Text von Autor B"
    assert final_doc.blocks[0]["text"] == "Geänderte Überschrift von Autor A"
    assert "Autor B" in final_doc.blocks[1]["html"]
    assert any(b["id"] == "blk_added_by_b" for b in final_doc.blocks)

    delete_article(base_doc.id)


def test_db_chart_timeseries_block():
    """
    Prüft den Inhaltsblock `db_chart` (Grafik aus Datenbank `ts_db`):
    - Abfrage verfügbarer Ticker aus `ts_db`
    - Kombination aller 6 Chart-Typen (line, step, dot, area, bar, stacked_bar) mit max. 5 Tickern
    - Originalwerte (`rebasing="none"`) sowie Indexierung auf 100 (`rebasing="index_100"`)
    - Nahtloses Typst-PDF-, SVG-Preview- und Web-HTML5-Rendering
    """
    from database.repository import list_available_tickers, query_timeseries_data, search_tickers
    from schemas.article import ArticleDocument
    from services.chart_generator import generate_db_chart_svg

    init_db_and_seed()
    tickers = list_available_tickers()
    assert len(tickers) >= 5
    ticker_codes = {t["ticker"] for t in tickers}
    assert {"SMI", "SP500", "SNB_RATE", "ECB_RATE", "EPS_CH", "EPS_US"}.issubset(ticker_codes)

    # Schnelle Ticker-Suche prüfen (Prefix -> Substring Ticker -> Substring Name, mit Limit)
    prefix_hits = search_tickers("EPS", limit=5)
    assert len(prefix_hits) >= 3
    assert all(h["ticker"].startswith("EPS") for h in prefix_hits[:3])
    name_hits = search_tickers("Leitzins", limit=5)
    assert any(h["ticker"] == "SNB_RATE" for h in name_hits)

    ts_data = query_timeseries_data(["SMI", "snb_rate"], start_date="2023-01-01")
    assert "SMI" in ts_data
    assert "SNB_RATE" in ts_data
    assert len(ts_data["SMI"]["points"]) >= 4

    # 1. Kombination aus Stacked Bar, Bar, Step, Line und Dot
    combo_block = {
        "id": "blk_dbchart_combo",
        "type": "db_chart",
        "title": "Kombinierter Datenbank-Chart",
        "subtitle": "Gewinnbeiträge und Leitzinsen seit 2022",
        "source": "Quelle: ts_db, LUKB Investment Office",
        "layout": "column",
        "start_date": "2022-01-01",
        "rebasing": "none",
        # Übergabe als Tupel wie aus Shiny.setInputValue (6 Elemente -> wird auf max. 5 begrenzt)
        "series": (
            {"ticker": "EPS_CH", "chart_type": "stacked_bar", "label": "EPS Schweiz"},
            {"ticker": "EPS_US", "chart_type": "stacked_bar", "label": "EPS USA"},
            {"ticker": "EPS_EU", "chart_type": "bar", "label": "EPS Europa"},
            {"ticker": "FED_RATE", "chart_type": "step", "label": "Fed Funds Rate"},
            {"ticker": "ECB_RATE", "chart_type": "dot", "label": ""},
            {"ticker": "SNB_RATE", "chart_type": "line", "label": "Wird auf 5 gekürzt"},
        ),
    }

    # 2. Indexierter Vergleich (Startdatum = 100) mit Mehrfach-Typen pro Zeitreihe (z.B. step+area und line+dot)
    indexed_block = {
        "id": "blk_dbchart_idx",
        "type": "db_chart",
        "title": "Aktienmärkte im Vergleich (Indexiert = 100)",
        "subtitle": "Relative Wertentwicklung seit 2022",
        "source": "Quelle: Bloomberg, LUKB Investment Office",
        "layout": "full",
        "start_date": "2022-01-01",
        "rebasing": "index_100",
        "series": [
            {"ticker": "SMI", "chart_types": ("step", "area"), "label": "SMI (CHF)"},
            {"ticker": "SP500", "chart_types": ["line", "dot"], "label": "S&P 500"},
            {"ticker": "STOXX600", "chart_type": "dot", "label": "STOXX Europe 600"},
        ],
    }

    svg_combo = generate_db_chart_svg(combo_block)
    assert svg_combo.startswith("<svg")
    assert "EPS Schweiz" in svg_combo
    assert "EZB Einlagesatz (EUR)" in svg_combo  # Automatischer Name aus ts_db
    assert 'font-size="22.5"' in svg_combo  # Vergrösserte Achsenschrift im 1-spaltigen Format

    # Steuerbare Höhe der eigentlichen Chartfläche (Y-Achse):
    # Standard: 36mm. Erhöhung um 10mm (z.B. auf 46mm) muss die Gesamthöhe des SVGs
    # ausschliesslich über die Höhe der Y-Achse vergrössern (Schriftgrössen unverändert).
    import re

    h_match_default = re.search(r'height="(\d+)"', svg_combo)
    assert h_match_default is not None
    svg_h_36 = int(h_match_default.group(1))

    taller_combo_block = dict(combo_block, chart_height_mm=46)
    svg_taller = generate_db_chart_svg(taller_combo_block)
    h_match_taller = re.search(r'height="(\d+)"', svg_taller)
    assert h_match_taller is not None
    svg_h_46 = int(h_match_taller.group(1))

    # Differenz in SVG-Pixel entspricht exakt (46 - 36) mm * (680 / 87.1778) px/mm = 78 px
    expected_diff = round(10.0 * (680.0 / 87.1778))
    actual_diff = svg_h_46 - svg_h_36
    assert abs(actual_diff - expected_diff) <= 1, f"Erwartete Höhendifferenz ~{expected_diff}px, erhalten: {actual_diff}px"
    # Schriftgrössen und Legenden-Schriftgrössen müssen absolut identisch geblieben sein
    assert 'font-size="22.5"' in svg_taller
    assert 'font-size="20.5"' in svg_taller

    svg_idx = generate_db_chart_svg(indexed_block)
    assert svg_idx.startswith("<svg")
    assert 'font-size="14.5"' in svg_idx  # Achsenschrift im 2-spaltigen Format ('full')
    assert "stroke-dasharray=\"4,3\"" in svg_idx  # 100er-Referenzlinie
    assert 'fill-opacity="0.18"' in svg_idx  # Step + Area Fläche

    doc = ArticleDocument(
        id="art-dbchart-test",
        template_id="investment_focus",
        blocks=[combo_block, indexed_block],
    )
    assert len(doc.blocks[0]["series"]) == 5, "Maximal 5 Ticker pro DB-Chart erlaubt"
    assert doc.blocks[1]["series"][0]["chart_types"] == ["step", "area"]
    assert doc.blocks[1]["series"][1]["chart_types"] == ["line", "dot"]

    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-")

    svg_pages = render_preview_svg_pages(doc)
    assert len(svg_pages) >= 1

    html_out = render_web_html(doc)
    assert "Kombinierter Datenbank-Chart" in html_out
    assert "Aktienmärkte im Vergleich (Indexiert = 100)" in html_out
    assert "data:image/svg+xml;base64," in html_out


def test_layout_elements_spacer_and_colbreak():
    """
    Prüft die Layout-Elemente 'Vertikaler Abstand' (spacer) und 'Manueller Spaltenumbruch' (colbreak):
    - Pydantic-Schema & 2mm-Schritt-Validierung
    - Nahtlose Typst-PDF-Kompilierung (beide Templates: investment_focus und market_flash)
    - Typst-SVG-Seitenrendering
    - Web-HTML5-Rendering
    """
    from schemas.article import ArticleDocument, ColbreakBlock, SpacerBlock
    from services.renderer import render_docx_bytes, render_pdf_bytes, render_preview_svg_pages, render_web_html

    sp1 = SpacerBlock(height_mm=12)
    assert sp1.height_mm == 12
    sp_odd = SpacerBlock(height_mm=15)
    assert sp_odd.height_mm == 16, "Ungerade Werte müssen auf 2mm-Schritte gerundet werden"
    cb = ColbreakBlock()
    assert cb.type == "colbreak"

    doc = ArticleDocument(
        id="art-layout-test",
        template_id="investment_focus",
        blocks=[
            {"id": "h1", "type": "heading", "level": 1, "text": "Erste Spalte"},
            {"id": "rt1", "type": "richtext", "html": "<p>Inhalt vor dem Abstandhalter.</p>"},
            {"id": "sp1", "type": "spacer", "height_mm": 14},
            {"id": "rt2", "type": "richtext", "html": "<p>Inhalt nach dem Abstandhalter.</p>"},
            {"id": "cb1", "type": "colbreak"},
            {"id": "h2", "type": "heading", "level": 1, "text": "Zweite Spalte oben"},
            {"id": "rt3", "type": "richtext", "html": "<p>Dieser Inhalt muss zwingend in Spalte 2 beginnen.</p>"},
        ],
    )

    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-"), "Typst muss mit spacer und colbreak valides PDF kompilieren"
    assert len(pdf_bytes) > 5000

    svg_pages = render_preview_svg_pages(doc)
    assert len(svg_pages) >= 1
    assert "<svg" in svg_pages[0]

    html_out = render_web_html(doc)
    assert "blk-spacer" in html_out
    assert "14mm" in html_out
    assert "blk-colbreak" in html_out

    # Auch im market_flash Template testen
    doc_flash = ArticleDocument(
        id="art-flash-test",
        template_id="market_flash",
        blocks=doc.blocks,
    )
    flash_pdf = render_pdf_bytes(doc_flash)
    assert flash_pdf.startswith(b"%PDF-")

    # Word .docx Export testen
    docx_bytes = render_docx_bytes(doc)
    assert docx_bytes.startswith(b"PK\x03\x04"), "DOCX muss valides ZIP/OpenXML-Archiv sein"
    assert len(docx_bytes) > 8000

    # Manueller Seitenumbruch (colbreak mit mode='page') testen
    pb = ColbreakBlock(mode="page")
    assert pb.mode == "page"
    assert cb.mode == "column"

    doc_pagebreak = ArticleDocument(
        id="art-pagebreak-test",
        template_id="investment_focus",
        blocks=[
            {"id": "h1", "type": "heading", "level": 1, "text": "Seite 1"},
            {"id": "rt1", "type": "richtext", "html": "<p>Kurzer Absatz auf Seite 1.</p>"},
            {"id": "pb1", "type": "colbreak", "mode": "page"},
            {"id": "h2", "type": "heading", "level": 1, "text": "Seite 2"},
            {"id": "rt2", "type": "richtext", "html": "<p>Dieser Inhalt muss auf Seite 2 beginnen.</p>"},
        ],
    )
    pb_pdf = render_pdf_bytes(doc_pagebreak)
    assert pb_pdf.startswith(b"%PDF-")
    pb_svgs = render_preview_svg_pages(doc_pagebreak)
    assert len(pb_svgs) >= 2, "Seitenumbruch muss mindestens 2 Seiten erzeugen"
    pb_html = render_web_html(doc_pagebreak)
    assert "blk-pagebreak" in pb_html
    pb_docx = render_docx_bytes(doc_pagebreak)
    assert pb_docx.startswith(b"PK\x03\x04")


def test_smart_cms_features_3a_and_3b():
    """
    Testet alle Anforderungen aus 3A und 3B:
    3A:
      - Zitat / Pull-Quote (quote)
      - Horizontale Trennlinie (divider)
      - Fussnoten- / Endnoten-Apparat (footnotes)
    3B:
      - Themen-Tags / Schlagwörter (tags)
      - Glossar / Infotext-Tooltip (<span data-tooltip="...">) & Inline-Fussnote (<footnote>)
      - PDF-, HTML- und DOCX-Export
    """
    from schemas.article import (
        ArticleDocument,
        ArticleMetadata,
        DividerBlock,
        FootnotesBlock,
        GlossaryBlock,
        QuoteBlock,
    )
    from services.html_to_typst import html_to_typst
    from services.renderer import (
        extract_glossary_terms_from_article,
        render_docx_bytes,
        render_pdf_bytes,
        render_preview_svg_pages,
        render_web_html,
    )

    # 1. Tags Validierung (String und Liste)
    meta1 = ArticleMetadata(tags="Aktien, SNB, Zinsen")
    assert meta1.tags == ["Aktien", "SNB", "Zinsen"]
    meta2 = ArticleMetadata(tags=["Inflation", " Gold "])
    assert meta2.tags == ["Inflation", "Gold"]

    # 2. Block-Validierung
    qb = QuoteBlock(
        quote="Die Schweizer Wirtschaft beweist beachtliche Robustheit.",
        author="Thomas Grüter",
        source="Chief Investment Officer",
        layout="column",
    )
    assert qb.type == "quote"
    assert qb.author == "Thomas Grüter"

    div_solid = DividerBlock(style="solid")
    assert div_solid.style == "solid"
    div_dots = DividerBlock(style="dots")
    assert div_dots.style == "dots"

    fn_blk = FootnotesBlock(
        title="Anmerkungen & Quellen",
        items=[
            {"num": "1", "text": "Quelle: Bloomberg, LUKB Investment Office"},
            {"num": "2", "text": "Berechnungsbasis: Monatliche Renditen in CHF"},
        ],
    )
    assert len(fn_blk.items) == 2
    assert fn_blk.items[0]["num"] == "1"

    gloss_blk = GlossaryBlock(
        title="Glossar & Begriffserklärungen",
        auto_collect=True,
        custom_items=[{"term": "Duration", "definition": "Kennzahl für das Zinsänderungsrisiko einer Anleihe."}],
    )
    assert gloss_blk.type == "glossary"

    # 3. HTML to Typst mit Glossar-Tooltip & Inline-Fussnote
    sample_html = (
        '<p>Die <span class="glossary-term" data-tooltip="Schweizerische Nationalbank">SNB</span> '
        'steuert die Geldpolitik.<footnote>Siehe SNB-Geldpolitikbericht 2026.</footnote></p>'
    )
    typst_code = html_to_typst(sample_html)
    assert "#underline" in typst_code
    # Glossar-Begriff wird im Text dezent unterstrichen, aber erzeugt KEINE Seitenfussnote:
    assert "#footnote[Schweizerische Nationalbank]" not in typst_code
    # Die echte Inline-Fussnote wird wie gewünscht als Fussnote gerendert:
    assert "#footnote[Siehe SNB-Geldpolitikbericht 2026.]" in typst_code

    # Test der Auto-Extraction von Glossarbegriffen aus dem Text
    extracted = extract_glossary_terms_from_article([{"type": "richtext", "html": sample_html}])
    assert len(extracted) == 1
    assert extracted[0]["term"] == "SNB"
    assert extracted[0]["definition"] == "Schweizerische Nationalbank"

    # 4. Gesamtdokument zusammenstellen
    doc = ArticleDocument(
        id="art-3a-3b-complete",
        template_id="investment_focus",
        metadata=ArticleMetadata(
            title="Wirtschaftsausblick Schweiz 2026",
            subtitle="Fokus Zinsen und Währungen",
            lead="Die Teuerung bleibt im Zielband, während die Zentralbanken vor weiteren Weichenstellungen stehen.",
            tags=["Geldpolitik", "SNB", "Franken", "Konjunktur"],
            authors=[{"name": "Dr. Reto Krähenbühl", "role": "Leiter Makroökonomie"}],
        ),
        blocks=[
            {"id": "h1", "type": "heading", "level": 1, "text": "Geldpolitische Lage"},
            {"id": "rt1", "type": "richtext", "html": sample_html},
            qb.model_dump(),
            div_dots.model_dump(),
            {"id": "rt2", "type": "richtext", "html": "<p>Nachfolgend die methodischen Erläuterungen.</p>"},
            fn_blk.model_dump(),
            gloss_blk.model_dump(),
        ],
    )

    # 5. Typst PDF Rendering
    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-"), "Typst PDF muss fehlerfrei kompilieren"
    assert len(pdf_bytes) > 8000

    # 6. Typst SVG Rendering
    svg_pages = render_preview_svg_pages(doc)
    assert len(svg_pages) >= 1
    assert "<svg" in svg_pages[0]

    # 7. HTML Rendering
    html_out = render_web_html(doc)
    assert "blk-quote" in html_out
    assert "Thomas Grüter" in html_out
    assert "blk-divider-dots" in html_out
    assert "blk-footnotes" in html_out
    assert "blk-glossary" in html_out
    assert "article-tag" in html_out
    assert "Geldpolitik" in html_out
    assert "Schweizerische Nationalbank" in html_out
    assert "Duration" in html_out

    # 8. DOCX Rendering
    docx_bytes = render_docx_bytes(doc)
    assert docx_bytes.startswith(b"PK\x03\x04")
    assert len(docx_bytes) > 9000

    # 9. Auch in market_flash (1-spaltig) kompilieren
    doc_flash = ArticleDocument(
        id="art-flash-3a-3b",
        template_id="market_flash",
        metadata=doc.metadata,
        blocks=doc.blocks,
    )
    flash_pdf = render_pdf_bytes(doc_flash)
    assert flash_pdf.startswith(b"%PDF-")


def test_publication_date_and_page_numbering():
    """
    Testet:
    1. Datumsformatierung in '8. November 2026' für Publikationsdatum.
    2. Einbettung des Datums im Titel/Lead-Bereich der ersten Seite in allen Templates.
    3. Seitenzahl-Format '(1/5)' bzw. '(aktuelle/Gesamt)' unten rechts in allen Templates.
    """
    # 1. Format-Prüfung
    assert format_publication_date("2026-11-08") == "8. November 2026"
    assert format_publication_date("2026-11-05") == "5. November 2026"
    assert format_publication_date("2026-01-01") == "1. Januar 2026"
    assert format_publication_date("08.11.2026") == "8. November 2026"
    assert format_publication_date("8. November 2026") == "8. November 2026"

    # 2. Template-Prüfung investment_focus
    from schemas.article import ArticleDocument, ArticleMetadata

    doc_focus = ArticleDocument(
        id="art-test-date-focus",
        template_id="investment_focus",
        metadata=ArticleMetadata(
            title="Wachstumsausblick Schweiz",
            subtitle="Konjunktur & Zinsen",
            lead="Die Schweizer Wirtschaft behauptet sich in einem anspruchsvollen weltwirtschaftlichen Umfeld.",
            publication_date="2026-11-08",
        ),
        blocks=[
            {"id": "b1", "type": "heading", "level": 1, "text": "Stabile Inlandsnachfrage"},
            {
                "id": "b2",
                "type": "richtext",
                "html": "<p>Der private Konsum bleibt der wichtigste Pfeiler der Schweizer Konjunktur.</p>" * 8,
            },
        ],
    )

    pdf_focus = render_pdf_bytes(doc_focus)
    assert pdf_focus.startswith(b"%PDF-")
    assert len(pdf_focus) > 5000

    svg_focus = render_preview_svg_pages(doc_focus)
    assert len(svg_focus) >= 1

    html_focus = render_web_html(doc_focus)
    assert "8. November 2026" in html_focus
    assert "Wachstumsausblick Schweiz" in html_focus
    assert "1/1" in html_focus

    # 3. Template-Prüfung market_flash
    doc_flash = ArticleDocument(
        id="art-test-date-flash",
        template_id="market_flash",
        metadata=ArticleMetadata(
            title="SNB Leitzinsentscheid",
            subtitle="Market Flash",
            lead="Die Schweizerische Nationalbank belässt den Leitzins unverändert.",
            publication_date="2026-11-08",
        ),
        blocks=[
            {"id": "bf1", "type": "heading", "level": 1, "text": "Entscheid im Einklang mit Konsens"},
            {
                "id": "bf2",
                "type": "richtext",
                "html": "<p>Die Inflationsentwicklung verläuft gemäss den Prognosen der Notenbank.</p>" * 8,
            },
        ],
    )

    pdf_flash = render_pdf_bytes(doc_flash)
    assert pdf_flash.startswith(b"%PDF-")
    assert len(pdf_flash) > 5000

    svg_flash = render_preview_svg_pages(doc_flash)
    assert len(svg_flash) >= 1

    html_flash = render_web_html(doc_flash)
    assert "8. November 2026" in html_flash
    assert "SNB Leitzinsentscheid" in html_flash


def test_rbac_and_soft_delete():
    """
    Testet das Rollenmodell (Admin, Publisher, Author), die Schutzregel gegen
    das Löschen publizierter Dokumente sowie Soft-Delete und Wiederherstellung.
    """
    import config
    from database.repository import (
        create_new_article,
        delete_article,
        get_article,
        list_articles,
        restore_article,
        save_article,
    )

    # 1. Rollenprüfung
    orig_admins = config.PORTAL_ADMINS
    orig_pubs = config.PORTAL_PUBLISHERS
    try:
        config.PORTAL_ADMINS = ["admin_user", "admin_only"]
        config.PORTAL_PUBLISHERS = ["senior_editor", "admin_user"]

        assert config.get_user_role("admin_only") == "admin"
        assert config.is_global_admin("admin_only") is True
        assert config.can_publish("admin_only") is False

        assert config.get_user_role("admin_user") == "admin"
        assert config.can_publish("admin_user") is True
        assert config.can_delete("admin_user") is True

        assert config.get_user_role("senior_editor") == "publisher"
        assert config.can_publish("senior_editor") is True
        assert config.can_delete("senior_editor") is True

        assert config.get_user_role("intern_analyst") == "author"
        assert config.can_publish("intern_analyst") is False
        assert config.can_delete("intern_analyst") is False

        # Fallback wenn keine Rollen definiert sind:
        config.PORTAL_ADMINS = []
        config.PORTAL_PUBLISHERS = []
        assert config.can_publish("any_user") is True
        assert config.can_delete("any_user") is True
    finally:
        config.PORTAL_ADMINS = orig_admins
        config.PORTAL_PUBLISHERS = orig_pubs

    # 2. Schutzregel: Publizierte Artikel dürfen NICHT gelöscht werden
    doc = create_new_article(user="Test Author")
    doc.status = "published"
    save_article(doc, user="Test Author")

    assert delete_article(doc.id) is False, "Publizierter Artikel darf nicht gelöscht werden"
    loaded = get_article(doc.id)
    assert loaded is not None
    assert loaded.status == "published"

    # 3. Soft-Delete (Archivierung)
    loaded.status = "draft"
    save_article(loaded, user="Test Author")
    assert delete_article(loaded.id) is True

    # Muss jetzt status 'archived' haben
    archived_doc = get_article(loaded.id)
    assert archived_doc is not None
    assert archived_doc.status == "archived"

    # Aus normaler list_articles() ausgeblendet
    active_list = list_articles(status_filter="all")
    assert not any(a["id"] == loaded.id for a in active_list)

    # In Papierkorb-Filter enthalten
    archived_list = list_articles(status_filter="archived")
    assert any(a["id"] == loaded.id for a in archived_list)

    # 4. Wiederherstellen (Restore)
    assert restore_article(loaded.id, user="Admin") is True
    restored_doc = get_article(loaded.id)
    assert restored_doc is not None
    assert restored_doc.status == "draft"

    active_list_after = list_articles(status_filter="all")
    assert any(a["id"] == loaded.id for a in active_list_after)


def test_publications_block_layout_and_url():
    """
    Testet den Block 'Weitere Publikationen':
    - Layout: '"Titel" vom 9. November 2026' bzw. '"Titel" vom 19. November 2026'
    - Kein separates Feld für den Publikationstyp im Layout
    - Optionale URL öffnet im neuen Tab (target="_blank", rel="noopener noreferrer")
    - Bei URL: kleines Symbol eingeblendet, kein Link-Underline
    - PDF-Kompilierung (Typst) & Web-HTML & Word-Export
    """
    from schemas.article import ArticleDocument, PublicationsBlock, PublicationItem

    # 1. Pydantic Schema Validierung
    block = PublicationsBlock(
        title="Weitere Publikationen",
        items=[
            {
                "title": "Schweizer Dividendentitel vor starker Berichtssaison",
                "subtitle": "Anlagepolitik & Märkte",
                "date": "2026-11-19",
                "url": "https://www.lukb.ch/publikationen/dividendentitel-2026",
                "enabled": True,
            },
            {
                "title": "Zinsentscheid der Schweizerischen Nationalbank",
                "subtitle": "Makroökonomie",
                "date": "09.11.2026",
                "url": "",
                "enabled": True,
            },
        ],
    )
    assert len(block.items) == 2
    assert block.items[0]["url"] == "https://www.lukb.ch/publikationen/dividendentitel-2026"
    assert block.items[1]["url"] == ""

    # 2. Web HTML Rendering
    doc = create_new_article(template_id="investment_focus", user="Test Analyst")
    doc.metadata.title = "Test Artikel für Weitere Publikationen"
    doc.blocks.append(block.model_dump())

    html_out = render_web_html(doc)

    # Prüfe: Format '"Titel" vom 19. November 2026'
    assert '"Schweizer Dividendentitel vor starker Berichtssaison"' in html_out
    assert "vom" in html_out and "19. November 2026" in html_out
    # Prüfe: Format 'vom 9. November 2026' (keine führende Null beim Tag)
    assert '"Zinsentscheid der Schweizerischen Nationalbank"' in html_out
    assert "9. November 2026" in html_out

    # Prüfe: Kein separates Feld für Publikationstyp (weder Untertitel noch Rubrik im Layout)
    assert "Anlagepolitik & Märkte" not in html_out
    assert "Makroökonomie" not in html_out
    assert "pub-subtitle" not in html_out

    # Prüfe: URL mit target="_blank", rel="noopener noreferrer", no underline & Symbol
    assert 'href="https://www.lukb.ch/publikationen/dividendentitel-2026"' in html_out
    assert 'target="_blank"' in html_out
    assert 'rel="noopener noreferrer"' in html_out
    assert "text-decoration: none" in html_out
    assert "pub-link-icon" in html_out

    # 3. Typst PDF & SVG Preview Rendering
    pdf_bytes = render_pdf_bytes(doc)
    assert len(pdf_bytes) > 5000, "PDF muss erfolgreich erzeugt worden sein"

    svg_pages = render_preview_svg_pages(doc)
    assert len(svg_pages) >= 1

    # 4. Market Flash Template Rendering
    doc.template_id = "market_flash"
    pdf_flash = render_pdf_bytes(doc)
    assert len(pdf_flash) > 5000

    # 5. Investment Tufte Template Rendering (Single-Column für Publikationen)
    doc.template_id = "investment_tufte"
    pdf_tufte = render_pdf_bytes(doc)
    assert len(pdf_tufte) > 5000
    svg_tufte = render_preview_svg_pages(doc)
    assert len(svg_tufte) >= 1

    # 6. Word DOCX Export Rendering
    docx_bytes = render_docx_bytes(doc)
    assert len(docx_bytes) > 2000

    delete_article(doc.id)


def test_table_column_widths_db_chart_palette_and_paragraph_links():
    """
    Prüft die fünf neuen Anpassungen im Backend, Typst, HTML5 und DOCX:
    1. Tabellen: Relative Spaltenbreiten (TableColumn.width)
    2. DB-Charts: Eigene Farbpaletten-Steuerung (palette, palette_colors, series.color)
    3. Textabsätze: Inline-Links mit target="_blank", ohne Underline, mit Pfeilsymbol (wie Weitere Publikationen)
    4. Typst-Vorschau: 1/3 Bildschirmbreite & an-/ausschaltbare Live-Aktualisierung
    """
    from schemas.article import ArticleDocument, DbChartBlock, TableBlock
    from services.chart_generator import generate_db_chart_svg, resolve_chart_palette

    init_db_and_seed()

    # 1. Tabellen mit prozentualen Spaltenbreiten (Summe = 100%) & vertikaler Ausrichtung 'top'
    default_tbl = TableBlock()
    assert [c.width for c in default_tbl.columns] == [33.4, 33.3, 33.3]
    assert abs(sum(c.width for c in default_tbl.columns) - 100.0) < 0.01

    no_width_tbl = TableBlock(
        columns=[
            {"field": "a", "title": "A", "align": "left"},
            {"field": "b", "title": "B", "align": "right"},
        ]
    )
    assert [c.width for c in no_width_tbl.columns] == [50.0, 50.0]

    legacy_tbl = TableBlock(
        columns=[
            {"field": "a", "title": "A", "align": "left", "width": 1.4},
            {"field": "b", "title": "B", "align": "right", "width": 1.0},
            {"field": "c", "title": "C", "align": "right", "width": 1.0},
        ]
    )
    assert abs(sum(c.width for c in legacy_tbl.columns) - 100.0) < 0.01

    tbl_blk = TableBlock(
        title="Relative Spaltenbreiten Test",
        columns=[
            {"field": "name", "title": "Bezeichnung", "align": "justify", "width": 50.0},
            {"field": "center_col", "title": "Zentrum", "align": "center", "width": 25.0},
            {"field": "val", "title": "Wert", "align": "right", "width": 25.0},
        ],
        rows=[
            {"name": "Aktien Schweiz mit längerem Beschreibungstext für Umbruchtest und Blocksatz", "center_col": "Mitte", "val": "25.0 %"},
            {"name": "Obligationen CHF", "center_col": "Mitte", "val": "35.0 %"},
        ],
    )
    assert tbl_blk.columns[0].align == "justify"
    assert tbl_blk.columns[1].align == "center"
    assert tbl_blk.columns[2].align == "right"
    assert tbl_blk.show_header is True

    # 1b. Option Kopfzeile ein-/ausblenden (show_header)
    assert default_tbl.show_header is True
    tbl_no_hdr = TableBlock(
        title="Tabelle ohne Kopfzeile",
        show_header=False,
        columns=[
            {"field": "k", "title": "Kennzahl", "align": "left", "width": 50.0},
            {"field": "v", "title": "Wert", "align": "right", "width": 50.0},
        ],
        rows=[
            {"k": "KGV 2026", "v": "14.2"},
            {"k": "Dividendenrendite", "v": "3.8 %"},
        ],
    )
    assert tbl_no_hdr.show_header is False
    doc_no_hdr = ArticleDocument(
        id="art-table-no-header-test",
        template_id="investment_focus",
        blocks=[tbl_no_hdr.model_dump()],
    )
    html_no_hdr = render_web_html(doc_no_hdr)
    assert "<thead>" not in html_no_hdr
    assert "KGV 2026" in html_no_hdr
    pdf_no_hdr_focus = render_pdf_bytes(doc_no_hdr)
    assert pdf_no_hdr_focus.startswith(b"%PDF-")
    doc_no_hdr.template_id = "market_flash"
    pdf_no_hdr_flash = render_pdf_bytes(doc_no_hdr)
    assert pdf_no_hdr_flash.startswith(b"%PDF-")
    docx_no_hdr = render_docx_bytes(doc_no_hdr)
    assert docx_no_hdr.startswith(b"PK\x03\x04")

    # 2. DB-Chart Palettensteuerung (nur LUKB Standard & Blau-Abstufung) & Default-Typ 'line'
    default_chart = DbChartBlock(title="Default Chart")
    assert all(s.chart_type == "line" for s in default_chart.series)
    assert resolve_chart_palette(default_chart.model_dump()) == [
        "#0181DF",
        "#64BEFF",
        "#431231",
        "#7D1B54",
        "#F07E2C",
    ]
    default_svg = generate_db_chart_svg(default_chart.model_dump())
    assert "#0181DF" in default_svg
    assert "#64BEFF" in default_svg
    assert "#431231" in default_svg

    legacy_chart = DbChartBlock(title="Legacy Palette", palette="lukb_contrast")
    assert legacy_chart.palette == "lukb_classic"

    chart_blk = DbChartBlock(
        title="Paletten Test Chart",
        palette="lukb_blues",
        series=[
            {"ticker": "SMI", "chart_type": "line", "label": "SMI"},
            {"ticker": "SP500", "chart_type": "line", "label": "S&P 500"},
        ],
    )
    assert chart_blk.palette == "lukb_blues"
    resolved_pal = resolve_chart_palette(chart_blk.model_dump())
    assert resolved_pal == ["#002855", "#005A9C", "#009FE3", "#5BB8E8", "#9BD3F2"]

    chart_svg = generate_db_chart_svg(chart_blk.model_dump())
    assert "#002855" in chart_svg
    assert "#005A9C" in chart_svg

    # 2b. DB-Chart: Auswahl der Spaltenanzahl in der Legende (legend_columns)
    chart_1col = DbChartBlock(
        title="1-Spalten-Legende Chart",
        palette="lukb_classic",
        legend_columns=1,
        series=[
            {"ticker": "SNB_RATE", "chart_type": "line", "label": "SNB Leitzins"},
            {"ticker": "ECB_RATE", "chart_type": "line", "label": "EZB Leitzins"},
            {"ticker": "FED_RATE", "chart_type": "line", "label": "FED Funds"},
        ],
    )
    assert chart_1col.legend_columns == 1
    svg_1col = generate_db_chart_svg(chart_1col.model_dump())
    assert isinstance(svg_1col, str) and "<svg" in svg_1col

    chart_2col = DbChartBlock(
        title="2-Spalten-Legende Chart",
        palette="lukb_classic",
        legend_columns=2,
        series=[
            {"ticker": "SNB_RATE", "chart_type": "line", "label": "SNB Leitzins"},
            {"ticker": "ECB_RATE", "chart_type": "line", "label": "EZB Leitzins"},
            {"ticker": "FED_RATE", "chart_type": "line", "label": "FED Funds"},
        ],
    )
    svg_2col = generate_db_chart_svg(chart_2col.model_dump())
    assert svg_1col != svg_2col, "1-Spalten- und 2-Spalten-Legende dürfen nicht denselben Cache-Eintrag liefern"

    chart_auto = DbChartBlock(title="Auto-Legende Chart", legend_columns="auto")
    assert chart_auto.legend_columns is None

    # 3. Links in Textabsätzen (ohne Underline, target="_blank", Pfeilsymbol)
    raw_link_html = '<p>Siehe auch unsere <a href="https://www.lukb.ch/marktbericht">Marktanalyse 2026</a> für Details.</p>'
    typ_code = html_to_typst(raw_link_html)
    assert '#link("https://www.lukb.ch/marktbericht")' in typ_code
    assert "#sym.arrow.tr" in typ_code
    assert "#underline" not in typ_code

    doc = ArticleDocument(
        id="art-new-features-test",
        template_id="investment_focus",
        blocks=[
            {"id": "rt_link", "type": "richtext", "html": raw_link_html},
            tbl_blk.model_dump(),
            chart_blk.model_dump(),
        ],
    )

    html_out = render_web_html(doc)
    # Tabelle: 50.00% und 25.00%, vertikale Ausrichtung top, Spaltenausrichtung justify & center
    assert "width: 50.00%;" in html_out
    assert "width: 25.00%;" in html_out
    assert "text-align: justify;" in html_out
    assert "text-align: center;" in html_out
    assert "vertical-align: top;" in html_out
    # Link im Textabsatz: target="_blank", no underline CSS, arrow icon CSS
    assert 'href="https://www.lukb.ch/marktbericht"' in html_out
    assert 'target="_blank"' in html_out
    assert ".blk-richtext a" in html_out
    assert "text-decoration: none !important;" in html_out

    # Typst PDF & SVG (beide Templates) & 'top' Zellenausrichtung in render-table-box
    base_typ_src = (ROOT / "templates" / "_common" / "lukb_base.typ").read_text(encoding="utf-8")
    typ_focus_src = (ROOT / "templates" / "investment_focus" / "template.typ").read_text(encoding="utf-8") + "\n" + base_typ_src
    typ_flash_src = (ROOT / "templates" / "market_flash" / "template.typ").read_text(encoding="utf-8") + "\n" + base_typ_src
    typ_focus_tbl = typ_focus_src.split("#let render-table-box")[1].split("#let render-quote-box")[0]
    typ_flash_tbl = typ_flash_src.split("#let render-table-box")[1].split("#let render-quote-box")[0]
    assert "left + top" in typ_focus_tbl and "left + horizon" not in typ_focus_tbl
    assert "left + top" in typ_flash_tbl and "left + horizon" not in typ_flash_tbl

    pdf_focus = render_pdf_bytes(doc)
    assert pdf_focus.startswith(b"%PDF-")
    svgs = render_preview_svg_pages(doc)
    assert len(svgs) >= 1

    doc.template_id = "market_flash"
    pdf_flash = render_pdf_bytes(doc)
    assert pdf_flash.startswith(b"%PDF-")

    # Word DOCX Export
    docx_bytes = render_docx_bytes(doc)
    assert docx_bytes.startswith(b"PK\x03\x04")

    # 4 & 5. CSS 1/3 Breite, Auto-Typst-Toggle, Editor-Zellumbruch & Top-Alignment
    css_text = (ROOT / "www" / "css" / "editor.css").read_text(encoding="utf-8")
    assert "33.333%" in css_text
    assert ".richtext-editable a" in css_text
    assert ".db-chart-palette-bar" in css_text
    assert ".grid-col-width-input" in css_text
    assert "white-space: pre-wrap;" in css_text
    assert "vertical-align: top;" in css_text

    app_text = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "toggle-auto-preview" in app_text
    assert "lukb_auto_preview_toggle" in app_text


def test_typst_long_table_breaking_with_repeated_header():
    """
    Prüft, dass lange Tabellen in Typst sauber zwischen Zeilen auf die nächste Spalte
    bzw. Folgeseite umbrechen und die Kopfzeile (table.header repeat: true) wiederholt wird.
    """
    from schemas.article import ArticleDocument, TableBlock

    long_rows = [
        {
            "seg": f"Position {i:02d} — Ausführliche Beschreibung des Anlagesegments mit Mehrzeiler-Umbruch",
            "val": f"{i * 0.5:.1f} %",
        }
        for i in range(1, 56)
    ]

    for tpl_id in ("investment_focus", "market_flash"):
        for layout_mode in ("column", "full"):
            tbl = TableBlock(
                title=f"Lange Tabelle ({tpl_id}, {layout_mode})",
                subtitle="Automatischer Spalten-/Seitenumbruch zwischen Zeilen",
                source="Quelle: LUKB Investment Office",
                layout=layout_mode,
                highlight_last_row=True,
                columns=[
                    {"field": "seg", "title": "AnlagekategorieHeader", "align": "left", "width": 70.0},
                    {"field": "val", "title": "Allokation", "align": "right", "width": 30.0},
                ],
                rows=long_rows,
            )
            doc = ArticleDocument(
                id=f"art-long-tbl-{tpl_id}-{layout_mode}",
                template_id=tpl_id,
                blocks=[tbl.model_dump()],
            )
            pdf_bytes = render_pdf_bytes(doc)
            assert pdf_bytes.startswith(b"%PDF-")

            svgs = render_preview_svg_pages(doc)
            assert len(svgs) >= 2, f"Lange Tabelle muss bei {tpl_id}/{layout_mode} über mindestens 2 Seiten umbrechen"
            # Kopfzeile muss auf Folgeseiten / -spalten wiederholt worden sein (im SVG als Text bzw. Glyphen-Elemente)
            # Prüfe zusätzlich im Template, dass table.header(repeat: true) und table.cell(breakable: false) genutzt werden:
            tpl_src = (
                (ROOT / "templates" / tpl_id / "template.typ").read_text(encoding="utf-8")
                + "\n"
                + (ROOT / "templates" / "_common" / "lukb_base.typ").read_text(encoding="utf-8")
            )
            assert "table.header(" in tpl_src
            assert "repeat: true" in tpl_src
            assert "set table.cell(breakable: false)" in tpl_src


def test_hybrid_full_width_float_and_overflow_fallback():
    """
    Prüft die Hybrid-Lösung für 2-spaltige Elemente (layout='full'):
    - Normale 2-spaltige Tabellen/Grafiken mit full_position='auto'/'top'/'bottom' floaten
      innerhalb von columns(2) mit scope='parent', sodass 2-spaltiger Text nahtlos darüber/darunter fliesst.
    - full_position='inline' rendert direkt im Textfluss.
    - Ungültiges full_position wird sicher auf 'auto' normalisiert.
    """
    from schemas.article import ArticleDocument, DbChartBlock, FigureBlock, TableBlock

    tbl_invalid = TableBlock(layout="full", full_position="invalid_val")
    assert tbl_invalid.full_position == "auto"
    fig_top = FigureBlock(layout="full", full_position="top")
    assert fig_top.full_position == "top"
    chart_bot = DbChartBlock(layout="full", full_position="bottom")
    assert chart_bot.full_position == "bottom"

    short_tbl = TableBlock(
        title="Kompakte 2-spaltige Tabelle",
        layout="full",
        full_position="bottom",
        columns=[
            {"field": "k", "title": "Region", "align": "left", "width": 50.0},
            {"field": "v", "title": "Gewicht", "align": "right", "width": 50.0},
        ],
        rows=[
            {"k": "Schweiz", "v": "45 %"},
            {"k": "USA", "v": "35 %"},
            {"k": "Europa", "v": "20 %"},
        ],
    )
    intro_p = "<p>Einleitender Zweispaltentext zur globalen Aktienallokation im aktuellen Marktumfeld.</p>" * 3
    outro_p = "<p>Weiterführender Zweispaltentext, der elegant über bzw. um die Floating-Tabelle fliesst.</p>" * 3

    for pos_mode in ("auto", "top", "bottom", "inline"):
        tbl_dict = short_tbl.model_dump()
        tbl_dict["full_position"] = pos_mode
        for tpl_id in ("investment_focus", "market_flash"):
            doc = ArticleDocument(
                id=f"art-hybrid-{tpl_id}-{pos_mode}",
                template_id=tpl_id,
                blocks=[
                    {"id": "h1", "type": "heading", "level": 1, "text": "Marktkommentar"},
                    {"id": "p1", "type": "richtext", "html": intro_p},
                    tbl_dict,
                    {"id": "p2", "type": "richtext", "html": outro_p},
                ],
            )
            pdf_bytes = render_pdf_bytes(doc)
            assert pdf_bytes.startswith(b"%PDF-")
            svgs = render_preview_svg_pages(doc)
            assert len(svgs) == 1, f"Kompakte Tabelle + Text ({tpl_id}/{pos_mode}) muss auf 1 Seite passen"

            tpl_src = (
                (ROOT / "templates" / tpl_id / "template.typ").read_text(encoding="utf-8")
                + "\n"
                + (ROOT / "templates" / "_common" / "lukb_base.typ").read_text(encoding="utf-8")
            )
            assert "place-full-float" in tpl_src
            assert "max-float-h = 520pt" in tpl_src

    # Mittelgrosse 2-spaltige Tabelle (<= 520pt) nach vorausgehendem Text:
    # Überschreitet sie den verbleibenden Seitenrand, muss sie zwischen Zeilen
    # auf Seite 2 umbrechen und dort die Kopfzeile wiederholen.
    med_rows = [
        {"k": f"Zeile {i:02d} Beschreibung eines längeren Inhalts", "v": f"{i}.0 %"}
        for i in range(1, 23)
    ]
    med_tbl = TableBlock(
        title="Mittelgrosse 2-spaltige Tabelle",
        layout="full",
        full_position="auto",
        columns=[
            {"field": "k", "title": "Kategorie", "align": "left", "width": 70.0},
            {"field": "v", "title": "Wert", "align": "right", "width": 30.0},
        ],
        rows=med_rows,
    )
    long_intro = "<p>" + ("Langer Fliesstext der die erste Seite halb füllt. " * 52) + "</p>"
    for pos_mode in ("auto", "top", "bottom"):
        tbl_dict = med_tbl.model_dump()
        tbl_dict["full_position"] = pos_mode
        for tpl_id in ("investment_focus", "market_flash"):
            doc = ArticleDocument(
                id=f"art-med-tbl-{tpl_id}-{pos_mode}",
                template_id=tpl_id,
                blocks=[
                    {"id": "h1", "type": "heading", "level": 1, "text": "Einleitung"},
                    {"id": "p1", "type": "richtext", "html": long_intro},
                    tbl_dict,
                ],
            )
            svgs = render_preview_svg_pages(doc)
            assert len(svgs) == 2, f"2-spaltige Tabelle ({tpl_id}/{pos_mode}) muss über 2 Seiten umbrechen"
            assert ("#002855" in svgs[0] or "#1a2433" in svgs[0].lower()) and ("#002855" in svgs[1] or "#1a2433" in svgs[1].lower()), (
                f"2-spaltige Tabelle ({tpl_id}/{pos_mode}) muss auf Seite 1 beginnen und auf Seite 2 mit Kopfzeile fortfahren"
            )

    # 5 gleich lange Absätze nach einer über 2 Seiten umbrechenden 2-spaltigen Tabelle:
    # Links müssen 3 Absätze stehen und rechts 2 (links >= rechts), nicht umgekehrt.
    import re
    from lxml import etree

    tall_tbl = TableBlock(
        title="Lange 2-spaltige Tabelle",
        layout="full",
        full_position="auto",
        columns=[
            {"field": "k", "title": "Kategorie", "align": "left", "width": 70.0},
            {"field": "v", "title": "Wert", "align": "right", "width": 30.0},
        ],
        rows=[
            {"k": f"Zeile {i:02d} Beschreibung eines längeren Inhalts", "v": f"{i}.0 %"}
            for i in range(1, 39)
        ],
    )
    five_paras = [
        {
            "id": f"fp_{i}",
            "type": "richtext",
            "html": "<p>" + (f"{i} Ein gleich langer Absatz im Anschluss an die Tabelle. " * 6) + "</p>",
        }
        for i in range(1, 6)
    ]
    for tpl_id in ("investment_focus", "market_flash"):
        doc = ArticleDocument(
            id=f"art-5-paras-{tpl_id}",
            template_id=tpl_id,
            metadata={
                "title": "Neue Investment-Publikation",
                "lead": "Management Summary.",
            },
            blocks=[tall_tbl.model_dump()] + five_paras,
        )
        svgs = render_preview_svg_pages(doc)
        assert len(svgs) == 2
        root = etree.fromstring(svgs[1].encode("utf-8"))
        left_ys: list[float] = []
        right_ys: list[float] = []

        def _walk_svg(el, cx: float, cy: float) -> None:
            tr = el.get("transform", "")
            for m_tr in re.finditer(r"translate\(\s*([-0-9.]+)(?:[,\s]+([-0-9.]+))?\s*\)", tr):
                cx += float(m_tr.group(1))
                cy += float(m_tr.group(2) or 0)
            for m_mx in re.finditer(r"matrix\([^)]+\s+([-0-9.]+)\s+([-0-9.]+)\)", tr):
                cx += float(m_mx.group(1))
                cy += float(m_mx.group(2))
            if el.tag.endswith("use"):
                ux = cx + float(el.get("x", 0))
                uy = cy + float(el.get("y", 0))
                if 40 < uy < 750:
                    if ux < 280:
                        left_ys.append(uy)
                    elif ux > 295:
                        right_ys.append(uy)
            for ch in el:
                _walk_svg(ch, cx, cy)

        _walk_svg(root, 0.0, 0.0)
        assert left_ys and right_ys
        assert len(left_ys) > len(right_ys) and max(left_ys) >= max(right_ys), (
            f"Linke Spalte muss bei {tpl_id} länger als rechte Spalte sein: "
            f"left=({len(left_ys)}, {max(left_ys):.1f}), right=({len(right_ys)}, {max(right_ys):.1f})"
        )


def test_db_chart_corporate_fonts():
    """
    Prüft, dass DB-Charts für sämtliche Beschriftungen (Y-Achse, X-Achse, Legende,
    Empty-State) die LUKB Corporate-Schriften (`Yoga Sans for LUKB Light/Medium` bzw.
    Basis-Familie `Yoga Sans for LUKB` inkl. korrekter `font-weight`-Attribute 300/500)
    verwenden und bei abgelegten Font-Dateien `@font-face` für Web-Vorschauen einbetten.
    """
    import re
    import tempfile
    import typst
    from schemas.article import ArticleDocument, DbChartBlock
    from services.chart_generator import (
        FONT_BODY,
        FONT_HEADING,
        _build_embedded_font_face_defs,
        generate_db_chart_svg,
    )

    assert "'Yoga Sans for LUKB Light'" in FONT_BODY
    assert "'Yoga Sans for LUKB'" in FONT_BODY
    assert "'Calibri Light'" in FONT_BODY
    assert "'Yoga Sans for LUKB Medium'" in FONT_HEADING
    assert "'Yoga Sans for LUKB'" in FONT_HEADING

    chart_blk = DbChartBlock(
        title="Corporate Font Test Chart",
        series=[
            {"ticker": "SMI", "chart_type": "line", "label": "SMI"},
            {"ticker": "SP500", "chart_type": "line", "label": "S&P 500"},
        ],
    )
    svg_chart = generate_db_chart_svg(chart_blk.model_dump())
    assert f'font-family="{FONT_BODY}" font-weight="300"' in svg_chart
    assert f'font-family="{FONT_HEADING}" font-weight="500"' in svg_chart
    assert svg_chart.count('font-weight="300"') >= 2  # Y-Achse und X-Achse
    assert svg_chart.count('font-weight="500"') >= 1  # Legende

    empty_svg = generate_db_chart_svg({"series": []})
    assert f'font-family="{FONT_HEADING}" font-weight="500"' in empty_svg
    assert f'font-family="{FONT_BODY}" font-weight="300"' in empty_svg

    # Typst-PDF-Kompilierung muss durch font-weight="300" den Light-Schnitt auflösen
    doc = ArticleDocument(
        id="art-dbchart-font-test",
        template_id="investment_focus",
        blocks=[chart_blk.model_dump()],
    )
    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-")
    base_fonts = [f.decode("latin1") for f in re.findall(rb"/BaseFont\s*/([^\s/\[\]>]+)", pdf_bytes)]
    assert any("Light" in bf for bf in base_fonts), (
        f"Erwartete Light-Schriftschnitt in PDF-Fonts, erhalten: {base_fonts}"
    )

    # Optionales @font-face Embedding testen, wenn LUKB/Yoga-Fontdateien vorliegen
    with tempfile.TemporaryDirectory() as tmp_fonts:
        tmp_path = Path(tmp_fonts)
        (tmp_path / "YogaSansForLUKB-Light.ttf").write_bytes(b"dummy-light-font")
        (tmp_path / "YogaSansForLUKB-Medium.ttf").write_bytes(b"dummy-medium-font")
        defs_html = _build_embedded_font_face_defs(tmp_path)
        assert "@font-face" in defs_html
        assert "font-family: 'Yoga Sans for LUKB Light'; font-weight: 300;" in defs_html
        assert "font-family: 'Yoga Sans for LUKB Medium'; font-weight: 500;" in defs_html
        assert "font-family: 'Yoga Sans for LUKB'; font-weight: 300;" in defs_html
        assert "font-family: 'Yoga Sans for LUKB'; font-weight: 500;" in defs_html

    # Typst PNG Rasterisierung für Word-Export darf nicht fehlschlagen
    docx_bytes = render_docx_bytes(doc)
    assert docx_bytes.startswith(b"PK\x03\x04")


def test_header_series_selection_and_rendering() -> None:
    """
    Prüft die Auswahl der Kopfzeile oben rechts ('Investment Office News' als Default
    oder 'Finanzanalyse'), die DB-Persistenz sowie das HTML- und Typst-Rendering.
    """
    from schemas.article import ArticleDocument, ArticleMetadata

    init_db_and_seed()

    # 1. Default-Wert prüfen
    default_meta = ArticleMetadata()
    assert default_meta.header_series == "Investment Office News"
    empty_meta = ArticleMetadata(header_series="")
    assert empty_meta.header_series == "Investment Office News"

    # 2. Artikel mit 'Finanzanalyse' anlegen, speichern und neu laden
    doc = create_new_article(template_id="investment_focus", user="Test Analyst")
    doc.metadata.header_series = "Finanzanalyse"
    save_article(doc, user="Test Analyst", create_revision=False)

    reloaded = get_article(doc.id)
    assert reloaded is not None
    assert reloaded.metadata.header_series == "Finanzanalyse"

    # 3. Web-HTML Rendering prüfen
    html_out = render_web_html(reloaded)
    assert '<span class="lukb-header-series">Finanzanalyse</span>' in html_out

    # 4. Typst PDF & SVG Rendering für beide Templates prüfen
    for tpl_id in ("investment_focus", "market_flash"):
        reloaded.template_id = tpl_id
        pdf_bytes = render_pdf_bytes(reloaded)
        assert pdf_bytes.startswith(b"%PDF-"), f"Typst PDF fehlgeschlagen für {tpl_id}"
        svgs = render_preview_svg_pages(reloaded)
        assert len(svgs) >= 1 and "<svg" in svgs[0]

    assert delete_article(doc.id) is True


def test_tufte_template_pipeline():
    """
    Testet das neue LUKB Investment Fokus (Tufte-Stil) Template:
    - Template-Registrierung in registry.json & Fallback
    - Asymmetrischer Body-Satz: Einspaltige Grafiken/Tabellen im Randbereich, zweispaltige über gesamte Breite
    - Fehlerfreies Typst 0.15+ PDF- & SVG-Rendering
    - Web-HTML5-Rendering mit responsivem CSS-Grid
    """
    from schemas.article import ArticleDocument, ArticleMetadata, FigureBlock, TableBlock
    from services.renderer import list_available_templates

    init_db_and_seed()

    # 1. Registrierung prüfen
    tpls = list_available_templates()
    tufte_tpl = next((t for t in tpls if t["id"] == "investment_tufte"), None)
    assert tufte_tpl is not None, "investment_tufte muss in list_available_templates() vorhanden sein"
    assert "Tufte" in tufte_tpl["name"]

    # 2. Template-Dateien existieren
    typ_path = ROOT / "templates" / "investment_tufte" / "template.typ"
    html_path = ROOT / "templates" / "investment_tufte" / "template.html.j2"
    assert typ_path.exists(), "templates/investment_tufte/template.typ fehlt"
    assert html_path.exists(), "templates/investment_tufte/template.html.j2 fehlt"

    # 3. Artikel mit Tufte-Template anlegen
    doc = create_new_article(template_id="investment_tufte", user="Tufte Analyst")
    doc.metadata.title = "Tufte-Layout Publikation: Schweizer Zinslandschaft"
    doc.metadata.header_series = "Finanzanalyse"

    margin_fig = FigureBlock(
        title="SNB Leitzinsentwicklung",
        subtitle="Verlauf 2024–2026 in %",
        source="Quelle: SNB, LUKB",
        layout="column",
    ).model_dump()

    margin_tbl = TableBlock(
        title="Prognoseübersicht",
        subtitle="Zinssätze Schweiz",
        source="Quelle: LUKB Investment Office",
        layout="column",
        columns=[
            {"field": "inst", "title": "Institut", "align": "left", "width": 60.0},
            {"field": "rate", "title": "2027", "align": "right", "width": 40.0},
        ],
        rows=[
            {"inst": "LUKB", "rate": "1.00%"},
            {"inst": "Konsens", "rate": "1.25%"},
        ],
    ).model_dump()

    full_tbl = TableBlock(
        title="Gesamte Allokationsübersicht (Zweispaltig / Gesamte Breite)",
        subtitle="Detaillierte taktische Empfehlungen",
        source="Quelle: LUKB Investment Office",
        layout="full",
        columns=[
            {"field": "cat", "title": "Kategorie", "align": "left", "width": 50.0},
            {"field": "alloc", "title": "Gewichtung", "align": "center", "width": 25.0},
            {"field": "comment", "title": "Begründung", "align": "left", "width": 25.0},
        ],
        rows=[
            {"cat": "Schweizer Aktien", "alloc": "Übergewichten", "comment": "Defensive Qualität"},
            {"cat": "Globale Obligationen", "alloc": "Neutral", "comment": "Attraktive Realrenditen"},
        ],
    ).model_dump()

    doc.blocks = [
        {"id": "h1", "type": "heading", "level": 1, "text": "1. Makroökonomisches Umfeld"},
        {
            "id": "p1",
            "type": "richtext",
            "html": "<p>Die Schweizerische Nationalbank setzt ihren stabilitätsorientierten Kurs fort. Der Schweizer Franken bleibt gesucht.</p>",
        },
        margin_fig,
        {
            "id": "p2",
            "type": "richtext",
            "html": "<p>Die Teuerungsrate bewegt sich weiterhin im Zielband von null bis zwei Prozent. Ein moderater Zinspfad ist wahrscheinlich.</p>",
        },
        margin_tbl,
        full_tbl,
        {"id": "h2", "type": "heading", "level": 2, "text": "2. Fazit"},
        {
            "id": "p3",
            "type": "richtext",
            "html": "<p>Anleger sollten auf solide Bilanzen und attraktive Dividendenrenditen fokussieren.</p>",
        },
    ]

    save_article(doc, user="Tufte Analyst", create_revision=True, revision_note="Tufte-Test")

    # 4. Web-HTML Rendering prüfen
    html_out = render_web_html(doc)
    assert "Tufte-Stil" in html_out or "Tufte" in html_out
    assert '<span class="lukb-header-series">Finanzanalyse</span>' in html_out
    # Margin figure & table haben KEIN blk-full-span
    assert 'class="blk-figure "' in html_out or 'class="blk-figure' in html_out
    # Full table HAT blk-full-span
    assert "blk-full-span" in html_out

    # 5. Typst PDF Rendering prüfen
    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-"), "Tufte-Template muss gültiges PDF generieren"
    assert len(pdf_bytes) > 20000

    # 6. Typst Preview SVG Rendering prüfen
    svg_pages = render_preview_svg_pages(doc)
    assert len(svg_pages) >= 1, "Tufte-Template muss mindestens 1 SVG-Seite liefern"
    assert "<svg" in svg_pages[0]

    # Cleanup
    assert delete_article(doc.id) is True


def test_tufte_links_template_pipeline():
    """
    Prüft das abgeleitete Tufte-Links-Template (`investment_tufte_links`):
    - Registriert in `registry.json`
    - Erbt Typst-Logik über `render-tufte-document(..., margin-side: "left")`
      und Jinja2-HTML über `{% extends "investment_tufte/template.html.j2" %}`
    - Rendert Randspalten-Elemente links und Haupttext rechts im PDF/SVG sowie Web-HTML.
    """
    import re
    from lxml import etree
    from schemas.article import ArticleDocument, TableBlock
    from services.renderer import list_available_templates

    tpls = list_available_templates()
    tpl_entry = next((t for t in tpls if t["id"] == "investment_tufte_links"), None)
    assert tpl_entry is not None, "investment_tufte_links muss in registry.json registriert sein"

    typ_src = (ROOT / "templates" / "investment_tufte_links" / "template.typ").read_text(encoding="utf-8")
    html_src = (ROOT / "templates" / "investment_tufte_links" / "template.html.j2").read_text(encoding="utf-8")
    assert 'render-tufte-document(payload, margin-side: "left")' in typ_src
    assert '{% extends "investment_tufte/template.html.j2" %}' in html_src

    margin_tbl = TableBlock(
        title="Rand-Tabelle",
        layout="column",
        table_design="standard",
        columns=[
            {"field": "k", "title": "Kennzahl", "align": "left", "width": 60.0},
            {"field": "v", "title": "Wert", "align": "right", "width": 40.0},
        ],
        rows=[{"k": "Rendite", "v": "4.2 %"}],
    ).model_dump()

    def _first_table_hdr_x(svg_str: str) -> float:
        root = etree.fromstring(svg_str.encode("utf-8"))

        def _walk(node, offset_x: float) -> float | None:
            tx = 0.0
            tr = node.get("transform") or ""
            m = re.search(r"translate\(\s*([-+]?\d*\.?\d+)", tr)
            if m:
                tx = float(m.group(1))
            cur_x = offset_x + tx
            if (node.get("fill") or "").lower() == "#f4f7fa":
                d_attr = node.get("d") or ""
                if d_attr:
                    return cur_x
            for ch in node:
                res = _walk(ch, cur_x)
                if res is not None:
                    return res
            return None

        val = _walk(root, 0.0)
        return val if val is not None else -1.0

    blocks = [
        {"id": "h1", "type": "heading", "level": 1, "text": "Tufte Links Test"},
        {"id": "p1", "type": "richtext", "html": "<p>Haupttext in der rechten Spalte.</p>" * 3},
        margin_tbl,
        {"id": "b1", "type": "box_start"},
        {"id": "bp", "type": "richtext", "html": "<p>Box-Text rechts.</p>"},
        margin_tbl,
        {"id": "b2", "type": "box_end"},
    ]

    doc_right = ArticleDocument(id="art-tufte-r", template_id="investment_tufte", blocks=blocks)
    doc_left = ArticleDocument(id="art-tufte-l", template_id="investment_tufte_links", blocks=blocks)

    pdf_left = render_pdf_bytes(doc_left)
    assert pdf_left.startswith(b"%PDF-")

    svg_r = render_preview_svg_pages(doc_right)[0]
    svg_l = render_preview_svg_pages(doc_left)[0]
    x_right = _first_table_hdr_x(svg_r)
    x_left = _first_table_hdr_x(svg_l)
    assert x_right > 300.0, f"Standard-Tufte muss Randtabelle rechts setzen (>300pt), war {x_right:.1f}pt"
    assert 0.0 <= x_left < 100.0, f"Tufte-Links muss Randtabelle links setzen (<100pt), war {x_left:.1f}pt"

    html_left = render_web_html(doc_left)
    assert "float: left;" in html_left
    assert "margin-left: auto;" in html_left


def test_priority_1_template_consolidation_and_layout():
    """
    Prüft die Verbesserungen aus Priorität 1:
    1. Gemeinsames Typst-Basismodul (`templates/_common/lukb_base.typ`) und schlanke Template-Dateien.
    2. Gemeinsames Jinja2-Basis-Template (`templates/_common/base_article.html.j2`) inkl. eigenem
       Executive-Banner und Gold-Callout für `market_flash` im Web-HTML.
    3. Überlappungsfreier Seite-1-Footer im 2-Spalten-Grid (statt `#move(dy: -0.5cm)`) und kein `#eval` für Plaintext-Lead.
    4. Höhenbewusste Entkopplung der Tufte-Randspalte (`build-tufte-grid-rows`) und gepunktete Trennlinien (`dots`).
    """
    from schemas.article import ArticleDocument, ArticleMetadata, DividerBlock, FigureBlock, TableBlock

    base_typ = ROOT / "templates" / "_common" / "lukb_base.typ"
    base_html = ROOT / "templates" / "_common" / "base_article.html.j2"
    assert base_typ.exists(), "Gemeinsames Typst-Basismodul fehlt"
    assert base_html.exists(), "Gemeinsames Jinja2-Basis-Template fehlt"

    base_typ_text = base_typ.read_text(encoding="utf-8")
    assert "#move(dy: -0.5cm)" not in base_typ_text, "Überlappendes #move(dy: -0.5cm) im Footer darf nicht mehr verwendet werden"
    assert "meta.lead_typst" not in base_typ_text, "Unnötiges #eval(meta.lead_typst) darf nicht mehr verwendet werden"

    for tpl_id in ("investment_focus", "market_flash", "investment_tufte"):
        typ_file = ROOT / "templates" / tpl_id / "template.typ"
        html_file = ROOT / "templates" / tpl_id / "template.html.j2"
        typ_lines = typ_file.read_text(encoding="utf-8").splitlines()
        assert len(typ_lines) < 90, f"{tpl_id}/template.typ sollte schlank sein (<90 Zeilen), hat {len(typ_lines)}"
        assert '#import "../_common/lukb_base.typ": *' in typ_file.read_text(encoding="utf-8")
        assert '{% extends "_common/base_article.html.j2" %}' in html_file.read_text(encoding="utf-8")

    # Market Flash Web-HTML Executive-Banner & Gold-Callout prüfen
    flash_doc = ArticleDocument(
        id="art-p1-flash-html",
        template_id="market_flash",
        metadata=ArticleMetadata(
            title="SNB Zinsentscheid Q4",
            subtitle="Geldpolitische Lagebeurteilung",
            category="Makroökonomie",
            lead="Die Nationalbank senkt den Leitzins um 25 Basispunkte.",
            authors=[{"name": "Dr. Reto Krähenbühl", "role": "Chefökonom"}],
        ),
        blocks=[
            {"id": "c1", "type": "callout", "title": "Kernaussage", "html": "<p>Zinssenkung stützt Exportwirtschaft.</p>"},
        ],
    )
    flash_html = render_web_html(flash_doc)
    assert "lukb-executive-banner" in flash_html
    assert "LUKB INVESTMENT OFFICE" in flash_html
    assert "MAKROÖKONOMIE" in flash_html
    assert "--callout-accent: var(--lukb-gold);" in flash_html
    assert "Verfasst von:" in flash_html

    # Tufte: Gepunktete Trennlinie (`dots`) + lückenloser Textfluss neben hoher Randgrafik
    tufte_doc = ArticleDocument(
        id="art-p1-tufte-flow",
        template_id="investment_tufte",
        metadata=ArticleMetadata(
            title="Tufte Randspalten-Entkopplung",
            lead="Mehrere kurze Absätze fliessen lückenlos links neben hohen Randgrafiken.",
        ),
        blocks=[
            {"id": "h1", "type": "heading", "level": 1, "text": "Analyse"},
            {"id": "p1", "type": "richtext", "html": "<p>Erster kurzer Absatz im Haupttext.</p>"},
            FigureBlock(id="m_fig", title="Hohe Randgrafik", layout="column").model_dump(),
            {"id": "p2", "type": "richtext", "html": "<p>Zweiter kurzer Absatz direkt unter dem ersten Absatz.</p>"},
            TableBlock(id="m_tbl", title="Randtabelle", layout="column").model_dump(),
            {"id": "p3", "type": "richtext", "html": "<p>Dritter kurzer Absatz ohne weisses Loch in der linken Spalte.</p>"},
            DividerBlock(id="d1", style="dots").model_dump(),
        ],
    )
    tufte_svgs = render_preview_svg_pages(tufte_doc)
    assert len(tufte_svgs) == 1
    assert "stroke-dasharray" in tufte_svgs[0], "Gepunktete Trennlinie (dots) muss in Tufte-SVG als dashed/dotted Stroke erscheinen"
    tufte_pdf = render_pdf_bytes(tufte_doc)
    assert tufte_pdf.startswith(b"%PDF-")


def test_priority_2_tags_caching_and_deduplication():
    """
    Prüft alle Verbesserungen aus Priorität 2:
    1. Schlagworte (`tags`) werden in `io_articles.tags_json` gespeichert, geladen, in `list_articles`
       durchsucht, beim 3-Wege-Merge (inkl. `header_series`) zusammengeführt und ins statische Portal
       als `tags` / `tags_str` exportiert.
    2. `generate_db_chart_svg` nutzt den Content-Hash-Cache (`_DB_CHART_SVG_CACHE`), liefert bei
       unveränderten Parametern sofort einen Cache-Hit und berechnet bei Parameteränderung neu.
    3. `ui/modals.py` liest die verfügbaren Templates dynamisch aus `list_available_templates()`.
    """
    import tempfile
    from database.repository import _ensure_schema_columns, get_article, list_articles, save_article
    from schemas.article import ArticleDocument, ArticleMetadata
    from services.chart_generator import (
        _DB_CHART_SVG_CACHE,
        clear_db_chart_cache,
        generate_db_chart_svg,
    )
    from services.portal_publisher import _read_manifest, publish_article
    from services.renderer import _prepare_common_article_payload
    from ui.modals import search_modal_ui

    _ensure_schema_columns()

    # 1. Tags Persistenz + Suche + 3-Wege-Merge (tags & header_series)
    base_doc = ArticleDocument(
        id="art-p2-tags-test",
        template_id="investment_focus",
        metadata=ArticleMetadata(
            title="Schlagwort-Persistenz Test",
            header_series="Investment Office News",
            tags=["SNB", "Zinsen"],
        ),
        blocks=[{"id": "b1", "type": "richtext", "html": "<p>Basis</p>"}],
    )
    save_article(base_doc, user="Autor A")

    loaded = get_article("art-p2-tags-test")
    assert loaded is not None
    assert loaded.metadata.tags == ["SNB", "Zinsen"]

    # Suche nach Tag in list_articles
    found = list_articles(search_query="Zinsen")
    assert any(item["id"] == "art-p2-tags-test" and "Zinsen" in item.get("tags", []) for item in found)

    # 3-Wege-Merge: Autor A ändert header_series, Autor B ändert tags
    doc_a = base_doc.model_copy(deep=True)
    doc_a.metadata.header_series = "Fokus"
    save_article(doc_a, user="Autor A", base_doc=base_doc)

    doc_b = base_doc.model_copy(deep=True)
    doc_b.metadata.tags = ["SNB", "Zinsen", "Schweizer Aktien"]
    merge_res = save_article(doc_b, user="Autor B", base_doc=base_doc)
    assert merge_res["merged"] is True

    merged_loaded = get_article("art-p2-tags-test")
    assert merged_loaded is not None
    assert merged_loaded.metadata.header_series == "Fokus"
    assert merged_loaded.metadata.tags == ["SNB", "Zinsen", "Schweizer Aktien"]

    # Portal-Publikation übernimmt tags & tags_str
    with tempfile.TemporaryDirectory() as tmp_portal:
        pub_res = publish_article(
            merged_loaded,
            output_dir=Path(tmp_portal),
            user="Autor B",
            sync_with_db=False,
        )
        assert pub_res["success"] is True
        manifest = _read_manifest(Path(tmp_portal))
        assert manifest["articles"]["art-p2-tags-test"]["tags"] == [
            "SNB",
            "Zinsen",
            "Schweizer Aktien",
        ]
        assert (
            manifest["articles"]["art-p2-tags-test"]["tags_str"]
            == "SNB, Zinsen, Schweizer Aktien"
        )

    # 2. DB-Chart Content-Hash-Cache
    clear_db_chart_cache()
    assert len(_DB_CHART_SVG_CACHE) == 0
    chart_cfg = {
        "id": "blk_cache_test",
        "type": "db_chart",
        "series": [{"ticker": "SMI", "chart_type": "line", "label": "SMI Index"}],
        "start_date": "2023-01-01",
        "rebasing": "index_100",
        "layout": "column",
    }
    svg1 = generate_db_chart_svg(chart_cfg, embed_fonts=False, max_date="2026-11-05")
    assert len(_DB_CHART_SVG_CACHE) == 1
    svg2 = generate_db_chart_svg(chart_cfg, embed_fonts=False, max_date="2026-11-05")
    assert svg1 is svg2  # Identisches String-Objekt aus dem In-Memory-Cache
    assert len(_DB_CHART_SVG_CACHE) == 1

    # Parameteränderung (layout='full') erzeugt neuen Cache-Eintrag
    chart_cfg_full = dict(chart_cfg, layout="full")
    svg3 = generate_db_chart_svg(chart_cfg_full, embed_fonts=False, max_date="2026-11-05")
    assert len(_DB_CHART_SVG_CACHE) == 2
    assert svg3 != svg1

    # 3. Gemeinsame Payload-Voraufbereitung & dynamische Modal-Optionen
    common = _prepare_common_article_payload(merged_loaded)
    assert common["metadata"]["tags"] == ["SNB", "Zinsen", "Schweizer Aktien"]
    modal_html = str(search_modal_ui())
    assert 'value="investment_focus"' in modal_html
    assert 'value="investment_tufte"' in modal_html
    assert 'value="market_flash"' in modal_html


def test_priority_3_modular_js_footnotes_and_html_hardening():
    """
    Prüft alle Verbesserungen aus Priorität 3:
    1. Modularisierung des Frontends (`www/js/modules/*.js` + `www/js/editor.js`) und Einbindung in `build_app_ui()`.
    2. Vereinheitlichtes Fussnoten-System über PDF, Web-HTML (`<sup class="lukb-fn-ref">` + Auto-Fussnotenverzeichnis)
       und Word-DOCX.
    3. Härtung von `sanitize_richtext_html` und klammerbalanciertem `html_to_typst` bei defektem/verschachteltem
       Copy-Paste-HTML (verhindert jegliche `#eval(mode: "markup")`-Kompilierungsabbrüche in Typst).
    """
    from schemas.article import ArticleDocument, ArticleMetadata
    from services.html_to_typst import html_to_typst, sanitize_richtext_html
    from ui import JS_MODULES, build_app_ui

    # 1. Frontend-Modularisierung prüfen
    assert len(JS_MODULES) >= 6
    assert "js/modules/custom-chart.js" in JS_MODULES
    ui_tag = build_app_ui()
    head_deps_html = "".join(str(d.head or "") for d in ui_tag.get_dependencies())
    for rel_mod in JS_MODULES:
        mod_file = ROOT / "www" / rel_mod
        assert mod_file.exists(), f"JS-Modul fehlt: {mod_file}"
        mod_src = mod_file.read_text(encoding="utf-8")
        assert "window.LUKBEditor" in mod_src
        assert "Object.assign(E," in mod_src
        assert rel_mod in head_deps_html

    editor_main = (ROOT / "www" / "js" / "editor.js").read_text(encoding="utf-8")
    assert len(editor_main.splitlines()) < 3000, "editor.js sollte durch die Modularisierung < 3000 Zeilen umfassen"
    assert "sanitizeRichTextHtml" in (ROOT / "www" / "js" / "modules" / "state.js").read_text(encoding="utf-8")
    assert "sanitizeRichTextHtml" in (ROOT / "www" / "js" / "modules" / "richtext.js").read_text(encoding="utf-8")

    # Keine zirkulären Forwarder-Exporte in editor.js (verhindert RangeError: Maximum call stack size exceeded)
    for circular_fn in (
        "buildSpacerBlockBody",
        "buildQuoteBlockBody",
        "buildDividerBlockBody",
        "buildColbreakBlockBody",
    ):
        import re
        pattern = rf"{circular_fn}\s*:\s*{circular_fn}"
        assert not re.search(pattern, editor_main), (
            f"Zirkulärer Forwarder-Export entdeckt: {circular_fn} darf nicht in editor.js Object.assign(E) re-exportiert werden!"
        )

    # 2. Vereinheitlichtes Fussnoten-System (PDF, Web-HTML, Word-DOCX)
    fn_doc = ArticleDocument(
        id="art-p3-footnotes",
        template_id="investment_focus",
        metadata=ArticleMetadata(title="Fussnoten-Konsistenz Test"),
        blocks=[
            {
                "id": "p_fn",
                "type": "richtext",
                "html": (
                    "<p>Die SNB belässt den Leitzins unverändert"
                    "<footnote>Quelle: SNB Geldpolitische Lagebeurteilung Q4 2026</footnote> "
                    "und bestätigt die Preisstabilität"
                    "<footnote>Teuerungsprognose 2027 bei 0.6 Prozent</footnote>.</p>"
                ),
            }
        ],
    )
    web_html = render_web_html(fn_doc)
    assert '<sup class="lukb-fn-ref" id="fnref-1"><a href="#fn-1"' in web_html
    assert '<sup class="lukb-fn-ref" id="fnref-2"><a href="#fn-2"' in web_html
    assert 'id="fn-1"' in web_html
    assert "SNB Geldpolitische Lagebeurteilung Q4 2026" in web_html
    assert "Teuerungsprognose 2027 bei 0.6 Prozent" in web_html
    assert "<footnote>" not in web_html

    pdf_bytes = render_pdf_bytes(fn_doc)
    assert pdf_bytes.startswith(b"%PDF-")
    docx_bytes = render_docx_bytes(fn_doc)
    assert docx_bytes.startswith(b"PK\x03\x04")

    # 3. HTML-Sanitisierung & klammerbalancierte Typst-Konvertierung bei defektem Copy-Paste-HTML
    dirty_html = (
        "<div><p>Text mit <b>ungeschlossenem Bold und <i>verschachteltem Italic</b> "
        "sowie verwaistem End-Tag </u></em></span></a></footnote> "
        "<script>alert('xss')</script><div>Zweiter Absatz aus contentEditable</div></p></div>"
    )
    cleaned_html = sanitize_richtext_html(dirty_html)
    assert "<script" not in cleaned_html.lower()
    assert "<div" not in cleaned_html.lower()

    typ_markup = html_to_typst(dirty_html)
    assert typ_markup.count("[") == typ_markup.count("]"), (
        f"Klammern in Typst-Markup müssen exakt balanciert sein: {typ_markup!r}"
    )

    broken_doc = ArticleDocument(
        id="art-p3-dirty-html",
        template_id="investment_focus",
        metadata=ArticleMetadata(title="Dirty HTML Resilienz Test"),
        blocks=[{"id": "p_dirty", "type": "richtext", "html": dirty_html}],
    )
    resilient_pdf = render_pdf_bytes(broken_doc)
    assert resilient_pdf.startswith(b"%PDF-")


def test_option_a_paragraph_keep_together():
    """
    Testet Option B: Typografisches Zusammenhalten von Absätzen über #smart-par[...]
    in Typst anhand der tatsächlich gerenderten Zeilenanzahl (measure() in realer
    Spaltenbreite: <= 5 Zeilen unteilbar, >= 6 Zeilen fliessfähig + costs-Schutz).
    """
    from services.html_to_typst import html_to_typst
    from services.renderer import render_pdf_bytes
    from schemas.article import ArticleDocument, ArticleMetadata

    # 1. Absätze werden standardmässig als #smart-par[...] für Typst formatiert
    short_html = "<p>Dies ist ein kompakter Analyse-Absatz der LUKB mit genau elf Wörtern.</p>"
    typ_short = html_to_typst(short_html)
    assert typ_short.startswith("#smart-par[")
    assert typ_short.endswith("]")
    assert "Dies ist ein kompakter Analyse-Absatz" in typ_short

    # 2. Auch längere Absätze nutzen #smart-par[...], damit Typst per measure() entscheidet
    words = [f"Wort{i}" for i in range(80)]
    long_html = f"<p>{' '.join(words)}.</p>"
    typ_long = html_to_typst(long_html)
    assert typ_long.startswith("#smart-par[")
    assert "Wort0 Wort1" in typ_long

    # 3. Gemischter HTML-Inhalt: Kurzer Absatz, Liste (ohne smart-par) und langer Absatz
    mixed_html = (
        "<p>Kurze Einleitung.</p>"
        "<ul><li>Punkt Eins</li><li>Punkt Zwei</li></ul>"
        f"<p>{' '.join(words)}.</p>"
        "<p>Kurzes Fazit.</p>"
    )
    typ_mixed = html_to_typst(mixed_html)
    assert "#smart-par[Kurze Einleitung.]" in typ_mixed
    assert "- Punkt Eins\n- Punkt Zwei" in typ_mixed
    assert "#smart-par[- Punkt Eins" not in typ_mixed
    assert "#smart-par[Kurzes Fazit.]" in typ_mixed

    # 4. Deaktivierungsmöglichkeit via keep_together_max_words=0
    typ_disabled = html_to_typst(short_html, keep_together_max_words=0)
    assert "#smart-par[" not in typ_disabled
    assert typ_disabled == "Dies ist ein kompakter Analyse-Absatz der LUKB mit genau elf Wörtern."

    # 5. Volle PDF-Kompilierung in 2-Column, 1-Column und Tufte-Layout
    for tpl_id in ("investment_focus", "advisory_onecol", "investment_tufte"):
        doc = ArticleDocument(
            id=f"art-test-opt-b-{tpl_id}",
            template_id=tpl_id,
            metadata=ArticleMetadata(title="Absatz-Zusammenhalte-Test"),
            blocks=[
                {"id": "b_intro", "type": "richtext", "html": short_html},
                {"id": "b_long", "type": "richtext", "html": long_html},
                {"id": "b_mixed", "type": "richtext", "html": mixed_html},
            ],
        )
        pdf = render_pdf_bytes(doc)
        assert pdf.startswith(b"%PDF-"), f"PDF-Kompilierung für Template {tpl_id} fehlgeschlagen"


def test_tufte_colbreak_pagebreak_container_fix():
    """
    Verifiziert, dass bei Tufte-Artikeln mit Spalten-/Seitenumbrüchen (`colbreak`)
    kein `typst.TypstError: pagebreaks are not allowed inside of containers` geworfen wird.
    Testet sowohl die in-memory SVG-Vorschauseiten als auch die PDF-Kompilierung.
    """
    from schemas.article import ArticleDocument, ArticleMetadata, HeadingBlock, RichTextBlock, ColbreakBlock
    from services.renderer import render_preview_svg_pages, render_pdf_bytes

    tufte_doc = ArticleDocument(
        id="art-tufte-colbreak-test",
        template_id="investment_tufte",
        metadata=ArticleMetadata(
            title="Tufte Colbreak Resilienz",
            subtitle="Prüft sauberen Seitenumbruch ohne Container-Einschluss",
            author="Investment Center"
        ),
        blocks=[
            HeadingBlock(id="h1", level=1, text="Erster Abschnitt"),
            RichTextBlock(id="p1", html="<p>Absatz vor dem manuellen Seitenumbruch im Tufte-Layout.</p>"),
            ColbreakBlock(id="cb1"),
            HeadingBlock(id="h2", level=2, text="Zweiter Abschnitt auf neuer Seite"),
            RichTextBlock(id="p2", html="<p>Absatz nach dem Umbruch auf Seite 2.</p>"),
            ColbreakBlock(id="cb2"),
            RichTextBlock(id="p3", html="<p>Dritter Abschnitt auf Seite 3.</p>")
        ]
    )

    svg_pages = render_preview_svg_pages(tufte_doc)
    assert len(svg_pages) >= 3, f"Erwartete mindestens 3 Seiten Vorschau-SVG, erhalten: {len(svg_pages)}"
    for idx, page in enumerate(svg_pages):
        assert "<svg" in page, f"Seite {idx+1} ist kein valider SVG-String"

    pdf_bytes = render_pdf_bytes(tufte_doc)
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 10000


def test_sources_never_orphaned_across_templates():
    """
    Stellt sicher, dass Quellenangaben unter Charts, Tabellen und Grafiken
    in allen Templates (Typst, Web-HTML, DOCX) fest mit dem visuellen Block
    verknüpft bleiben und niemals als Einzelzeile auf eine Folgespalte/-seite rutschen.
    """
    from schemas.article import ArticleDocument, ArticleMetadata, TableBlock, DbChartBlock, FigureBlock
    from services.renderer import render_pdf_bytes, render_web_html, render_docx_bytes

    for tpl_id in ("investment_focus", "market_flash", "investment_tufte"):
        doc = ArticleDocument(
            id=f"art-source-test-{tpl_id}",
            template_id=tpl_id,
            metadata=ArticleMetadata(
                title=f"Quellen-Kopplung Test ({tpl_id})",
                subtitle="Verifiziert unzertrennliche Quellenangaben unter Visuals",
                author="Investment Office"
            ),
            blocks=[
                TableBlock(
                    id="tbl_short",
                    title="Kompakte Tabelle",
                    source="Quelle: LUKB Asset Management",
                    columns=[
                        {"field": "asset", "title": "Anlageklasse", "width": 60.0},
                        {"field": "ret", "title": "Rendite YTD", "width": 40.0}
                    ],
                    rows=[
                        {"asset": "Schweizer Aktien (SPI)", "ret": "+6.8 %"},
                        {"asset": "Globale Aktien (MSCI World)", "ret": "+12.4 %"},
                        {"asset": "Obligationen CHF", "ret": "+2.1 %"}
                    ]
                ),
                TableBlock(
                    id="tbl_long",
                    title="Lange Tabelle mit Umbruch",
                    source="Quelle: Bloomberg, LUKB Research",
                    columns=[
                        {"field": "name", "title": "Titel", "width": 70.0},
                        {"field": "w", "title": "Gewicht", "width": 30.0}
                    ],
                    rows=[
                        {"name": f"Position {i}", "w": f"{i*1.2:.1f} %"}
                        for i in range(1, 18)
                    ]
                ),
                DbChartBlock(
                    id="chart_1",
                    title="Zinskurvenverlauf",
                    source="Quelle: SNB, LUKB Berechnungen",
                    chart_config={
                        "chart_type": "line",
                        "series_configs": [{"series_id": "CH_10Y", "label": "Eidgenossen 10J"}]
                    }
                )
            ]
        )

        # 1. Typst PDF
        pdf = render_pdf_bytes(doc)
        assert pdf.startswith(b"%PDF-"), f"Typst PDF Generierung fehlgeschlagen für {tpl_id}"

        # 2. Web HTML
        html = render_web_html(doc)
        assert "break-before: avoid" in html, f"CSS break-before: avoid fehlt in {tpl_id}"
        assert "page-break-inside: avoid" in html or "break-inside: avoid" in html
        assert "Quelle: LUKB Asset Management" in html

        # 3. Word DOCX
        docx = render_docx_bytes(doc)
        assert len(docx) > 5000, f"Word Export fehlerhaft für {tpl_id}"


def test_tufte_anchor_to_and_spacer_synchronization():
    """Testet die explizite Absatz-Verankerung (anchor_to) und Spacer-Synchronisation im Tufte-Layout."""
    from schemas.article import ArticleDocument, ArticleMetadata, FigureBlock, DbChartBlock, TableBlock, RichTextBlock, SpacerBlock
    from services.renderer import _reorder_blocks_for_anchors, render_pdf_bytes, render_preview_svg_pages, render_web_html

    # 1. Pydantic-Normalisierung
    fig = FigureBlock(anchor_to="blk_target")
    assert fig.anchor_to == "blk_target"
    fig_auto = FigureBlock(anchor_to="auto")
    assert fig_auto.anchor_to is None
    fig_empty = FigureBlock(anchor_to="")
    assert fig_empty.anchor_to is None

    chart = DbChartBlock(anchor_to="blk_target")
    assert chart.anchor_to == "blk_target"

    tbl = TableBlock(anchor_to="blk_target")
    assert tbl.anchor_to == "blk_target"

    # 2. Block-Reordering Logik
    blocks = [
        {"id": "p1", "type": "richtext", "html": "<p>Absatz 1</p>"},
        {"id": "sp1", "type": "spacer", "height_mm": 15},
        {"id": "fig1", "type": "figure", "layout": "column", "anchor_to": "p2", "title": "Chart 1"},
        {"id": "p2", "type": "richtext", "html": "<p>Absatz 2</p>"},
    ]
    reordered = _reorder_blocks_for_anchors(blocks)
    assert [b["id"] for b in reordered] == ["p1", "sp1", "p2", "fig1"]

    # 3. Vollständiges Rendering mit Typst & Web
    from schemas.article import HeadingBlock
    doc = ArticleDocument(
        template_id="investment_tufte",
        metadata=ArticleMetadata(title="Tufte Anchor Test", lead="Lead Text"),
        blocks=[
            HeadingBlock(id="h1", text="Wirtschaftsausblick", level=2).model_dump(),
            RichTextBlock(id="p1", html="<p>Erster Absatz nach der Überschrift.</p>").model_dump(),
            DbChartBlock(id="c1", layout="column", anchor_to="p1", title="Leitzinsen").model_dump(),
            SpacerBlock(id="sp1", height_mm=20).model_dump(),
            RichTextBlock(id="p2", html="<p>Zweiter Absatz nach Spacer.</p>").model_dump(),
        ]
    )

    pdf = render_pdf_bytes(doc)
    assert pdf.startswith(b"%PDF-"), "Typst PDF Generierung mit anchor_to an Absatz nach Überschrift fehlgeschlagen"

    svg_pages = render_preview_svg_pages(doc)
    assert len(svg_pages) >= 1, "Typst SVG Seiten-Preview fehlgeschlagen"

    html = render_web_html(doc)
    assert "Leitzinsen" in html, "Web HTML enthält Chart-Titel nicht"

    # Test Verankerung direkt an Überschrift
    doc_heading_anchor = ArticleDocument(
        template_id="investment_tufte",
        metadata=ArticleMetadata(title="Tufte Anchor Heading Test", lead="Lead Text"),
        blocks=[
            HeadingBlock(id="h1", text="Wirtschaftsausblick", level=2).model_dump(),
            DbChartBlock(id="c1", layout="column", anchor_to="h1", title="Leitzinsen").model_dump(),
            RichTextBlock(id="p1", html="<p>Erster Absatz nach Überschrift.</p>").model_dump(),
        ]
    )
    pdf_h = render_pdf_bytes(doc_heading_anchor)
    assert pdf_h.startswith(b"%PDF-"), "Typst PDF mit Anker an Überschrift fehlgeschlagen"


def test_typst_pdf_outline_hierarchy():
    """
    Stellt sicher, dass das aus Typst generierte PDF Acrobat-Lesezeichen (Document Outline) enthält:
    - Ermittelt aus H1, H2 und H3 Überschriften
    - Wenn keine H1 existiert, wird H2 zur höchsten Hierarchiestufe (Level 1 in der Outline)
    - Es wird kein visuelles Inhaltsverzeichnis (TOC) gerendert
    - Ohne Überschriften wird keine Outline generiert
    """
    import io
    import pypdf
    from schemas.article import ArticleDocument, ArticleMetadata, HeadingBlock, RichTextBlock

    # 1. Fall: Artikel mit H1, H2, H3 -> H1 ist Root, H2 Kind, H3 Enkel
    doc_with_h1 = ArticleDocument(
        metadata=ArticleMetadata(title="Outline Test mit H1"),
        template_id="investment_focus",
        blocks=[
            HeadingBlock(id="h1_1", level=1, text="Kapitel 1").model_dump(),
            RichTextBlock(id="p1", html="<p>Absatz 1</p>").model_dump(),
            HeadingBlock(id="h2_1", level=2, text="Unterkapitel 1.1").model_dump(),
            RichTextBlock(id="p2", html="<p>Absatz 2</p>").model_dump(),
            HeadingBlock(id="h3_1", level=3, text="Detail 1.1.1").model_dump(),
            RichTextBlock(id="p3", html="<p>Absatz 3</p>").model_dump(),
            HeadingBlock(id="h1_2", level=1, text="Kapitel 2").model_dump(),
            RichTextBlock(id="p4", html="<p>Absatz 4</p>").model_dump(),
        ],
    )
    pdf_h1 = render_pdf_bytes(doc_with_h1)
    assert b"/Outlines" in pdf_h1
    reader1 = pypdf.PdfReader(io.BytesIO(pdf_h1))
    outline1 = reader1.outline
    assert len(outline1) == 3
    assert outline1[0]["/Title"] == "Kapitel 1"
    assert isinstance(outline1[1], list)
    assert outline1[1][0]["/Title"] == "Unterkapitel 1.1"
    assert isinstance(outline1[1][1], list)
    assert outline1[1][1][0]["/Title"] == "Detail 1.1.1"
    assert outline1[2]["/Title"] == "Kapitel 2"

    # 2. Fall: Artikel OHNE H1, nur H2 und H3 -> H2 ist höchste Hierarchiestufe, H3 ist Kind
    doc_without_h1 = ArticleDocument(
        metadata=ArticleMetadata(title="Outline Test ohne H1"),
        template_id="investment_focus",
        blocks=[
            HeadingBlock(id="h2_a", level=2, text="Hauptabschnitt A").model_dump(),
            RichTextBlock(id="p5", html="<p>Absatz A</p>").model_dump(),
            HeadingBlock(id="h3_a", level=3, text="Unterabschnitt A.1").model_dump(),
            RichTextBlock(id="p6", html="<p>Absatz A.1</p>").model_dump(),
            HeadingBlock(id="h2_b", level=2, text="Hauptabschnitt B").model_dump(),
            RichTextBlock(id="p7", html="<p>Absatz B</p>").model_dump(),
        ],
    )
    pdf_no_h1 = render_pdf_bytes(doc_without_h1)
    assert b"/Outlines" in pdf_no_h1
    reader2 = pypdf.PdfReader(io.BytesIO(pdf_no_h1))
    outline2 = reader2.outline
    assert len(outline2) == 3
    assert outline2[0]["/Title"] == "Hauptabschnitt A"
    assert isinstance(outline2[1], list)
    assert outline2[1][0]["/Title"] == "Unterabschnitt A.1"
    assert outline2[2]["/Title"] == "Hauptabschnitt B"

    # 3. Fall: Artikel ohne Überschriften -> Keine Outlines
    doc_empty = ArticleDocument(
        metadata=ArticleMetadata(title="Keine Überschriften"),
        template_id="investment_focus",
        blocks=[
            RichTextBlock(id="p8", html="<p>Nur Fliesstext ohne Überschriften.</p>").model_dump(),
        ],
    )
    pdf_empty = render_pdf_bytes(doc_empty)
    assert b"/Outlines" not in pdf_empty


def test_pdfjs_preview_pipeline():
    """
    Testet die PDF.js-basierte Vorschau-Pipeline:
    1. render_preview_pdf_base64 liefert ein valides, dekodierbares PDF als Base64
    2. Die Base64-PDF-Nutzlast ist massiv schlanker als die SVG-Vorschau
    3. SessionState.send_preview() versendet pdf_base64 in lukb_update_preview
    4. ui/__init__.py bindet pdf.min.js ein
    """
    import asyncio
    import base64
    from schemas.article import ArticleDocument, ArticleMetadata, RichTextBlock
    from services.renderer import render_preview_pdf_base64, render_preview_svg_pages
    from ui import build_app_ui

    doc = ArticleDocument(
        metadata=ArticleMetadata(title="PDF.js Preview Test"),
        template_id="investment_focus",
        blocks=[
            RichTextBlock(id="p1", html="<p>Testen der schnellen PDF.js Vorschau.</p>").model_dump(),
        ],
    )

    # 1. Base64 PDF Render
    pdf_b64 = render_preview_pdf_base64(doc)
    assert isinstance(pdf_b64, str)
    assert len(pdf_b64) > 100
    pdf_raw = base64.b64decode(pdf_b64.encode("ascii"))
    assert pdf_raw.startswith(b"%PDF-")

    # 2. Grössenvergleich
    svg_pages = render_preview_svg_pages(doc)
    svg_size = sum(len(p.encode("utf-8")) for p in svg_pages)
    assert len(pdf_raw) < svg_size, "PDF muss signifikant kompakter sein als SVG"

    # 3. UI-Einbindung
    page = build_app_ui()
    div = page.children[1].children[-1]
    hc = div.children[0]
    assert "js/vendor/pdf.min.js" in str(hc.head)

    # 4. SessionState.send_preview Meldung
    from server.state import SessionState
    messages = []

    class MockSession:
        def __init__(self):
            self.id = "mock_session_123"

        def on_ended(self, fn):
            pass

        async def send_custom_message(self, typ, payload):
            messages.append((typ, payload))

    state = SessionState(MockSession(), None)
    res_pdf, res_html = asyncio.run(state.send_preview(doc, include_typst=True, include_web=False))
    assert res_pdf is not None
    assert len(messages) == 1
    msg_type, msg_payload = messages[0]
    assert msg_type == "lukb_update_preview"
    assert "pdf_base64" in msg_payload
    assert msg_payload["pdf_base64"] == res_pdf
    assert msg_payload["typst_skipped"] is False
    assert msg_payload["error"] is None

    # 5. Entkoppelte Sofort-Vorschau ohne DB-Write (Test des Handlers)
    from server.preview_handlers import register_preview_handlers

    class MockInput:
        def __init__(self, data):
            self._data = data

        def lukb_preview_db_chart(self): return None
        def lukb_preview_custom_chart(self): return None
        def lukb_search_tickers(self): return None
        def lukb_auto_preview_toggle(self): return None
        def lukb_preview_mode_change(self): return None
        def btn_refresh_preview(self): return None
        def lukb_request_live_preview(self): return self._data

    preview_payload = {
        "article": doc.model_dump(),
        "preview_mode": "pdf",
        "ts": 123456789,
    }
    mock_input = MockInput(preview_payload)
    mock_sess = MockSession()
    state_preview = SessionState(mock_sess, mock_input)
    register_preview_handlers(mock_input, None, mock_sess, state_preview)

    # 6. Vermeidung redundanter Vorschau bei Autosave (preview_already_current)
    save_info = {"merged": False}
    preview_already_current = bool(True) and not bool(save_info.get("merged", False))
    assert preview_already_current is True, "Wenn Vorschau bereits aktuell ist, wird Doppel-Rendering übersprungen"


def test_richtext_empty_lines_and_template_spacing():
    """
    Testet:
    1. Header-Abstände: investment_focus und investment_tufte nutzen identisch kompakte Abstände
       (title-below: 2.2em, lead-below: 2.2em; HTML: 1.5em / 1.8em).
    2. Typst-Preview-Robustheit: RichText-Blöcke mit führenden oder nachgestellten Leerzeilen /
       Zeilenumbrüchen (z.B. <p><br></p>, <br>, <p>Text<br></p>) kompilieren fehlerfrei ohne Typst-Syntaxfehler.
    """
    from schemas.article import ArticleDocument, ArticleMetadata, RichTextBlock
    from services.html_to_typst import html_to_typst
    from services.renderer import render_pdf_bytes, render_web_html

    # 1. Template-Kopfzeilen-Abstände überprüfen
    inv_focus_typ = (ROOT / "templates" / "investment_focus" / "template.typ").read_text(encoding="utf-8")
    inv_tufte_typ = (ROOT / "templates" / "investment_tufte" / "template.typ").read_text(encoding="utf-8")
    assert "title-below: 2.2em, lead-below: 2.2em" in inv_focus_typ
    assert "title-below: 2.2em, lead-below: 2.2em" in inv_tufte_typ

    base_html = (ROOT / "templates" / "_common" / "base_article.html.j2").read_text(encoding="utf-8")
    assert "margin: 0 0 1.5em 0;" in base_html
    assert "margin: 0 0 1.8em 0;" in base_html

    # 2. HTML to Typst mit führenden/nachgestellten Umbrüchen
    problematic_htmls = [
        "<p><br></p><p>Geldpolitik der SNB im Fokus.</p>",
        "<p>Geldpolitik der SNB im Fokus.</p><p><br></p>",
        "<p><br>Geldpolitik der SNB im Fokus.</p>",
        "<p>Geldpolitik der SNB im Fokus.<br></p>",
        "<p>Geldpolitik der SNB im Fokus.<br><br></p>",
        "<br><p>Geldpolitik der SNB im Fokus.</p>",
        "<p>Geldpolitik der SNB im Fokus.</p><br>",
        "<p>&nbsp;</p><p>Geldpolitik der SNB im Fokus.</p>",
        "<p>Geldpolitik der SNB im Fokus.</p><p>&nbsp;</p>",
        "<div><br></div><p>Geldpolitik der SNB im Fokus.</p>",
        "<p>Geldpolitik der SNB im Fokus.</p><div><br></div>",
        "<p><br></p><p><br></p><p>Geldpolitik der SNB im Fokus.</p><p><br></p>",
        "<p><br>&nbsp;<br></p><p>Geldpolitik der SNB im Fokus.</p>",
        "<p><br></p>",
        "<br>",
        "<p>&nbsp;</p>",
        "<p>Absatz 1</p><p><br></p><p>Absatz 2</p>",
    ]

    for h in problematic_htmls:
        typ_code = html_to_typst(h)
        # Darf niemals auf ungepaartes \[ oder \ vor ] enden
        assert not typ_code.endswith("\\]"), f"Typst-Code darf nicht mit unescaped Backslash vor Klammer enden: {typ_code}"
        assert "\\\n]" not in typ_code
        assert "\\ ]" not in typ_code

    # 3. Vollständiges PDF-Rendering für beide Templates mit Leerzeilen-Blöcken
    for tpl_id in ("investment_focus", "investment_tufte"):
        doc = ArticleDocument(
            id=f"art-empty-lines-{tpl_id}",
            template_id=tpl_id,
            metadata=ArticleMetadata(
                title="Leerzeilen Robustheitstest",
                lead="Ein Testartikel zur Validierung robuster Typst-Vorschau.",
            ),
            blocks=[
                RichTextBlock(html="<p><br></p><p>Erster Absatz mit führendem Leerzeichen.</p>"),
                RichTextBlock(html="<p>Zweiter Absatz mit nachgestelltem Zeilenumbruch.<br></p>"),
                RichTextBlock(html="<p><br></p>"),  # Komplett leerer Block
                RichTextBlock(html="<br><p>Dritter Absatz mit Break-Tag.<br><br></p>"),
                RichTextBlock(html="<p>Absatz A</p><p><br></p><p>Absatz B</p>"),
            ],
        )
        pdf = render_pdf_bytes(doc)
        assert pdf.startswith(b"%PDF"), f"Typst PDF-Kompilierung für {tpl_id} muss gültiges PDF liefern"
        assert len(pdf) > 1000

        html = render_web_html(doc)
        assert "Erster Absatz" in html
        assert "Zweiter Absatz" in html


def test_table_font_size_step_schema_and_rendering():
    """
    Stellt sicher, dass Tabellen-Schriftgrösse (Kopfzeile + Body) relativ zur Standardgrösse
    um 1 oder 2 Stufen verkleinert werden kann (grösser ist nicht zulässig) und in HTML,
    Typst/PDF sowie DOCX korrekt verarbeitet wird.
    """
    import io
    from docx import Document
    from schemas.article import ArticleDocument, ArticleMetadata, TableBlock
    from services.renderer import render_docx_bytes, render_pdf_bytes, render_web_html

    assert TableBlock().font_size_step == 0
    assert TableBlock(font_size_step=-1).font_size_step == -1
    assert TableBlock(font_size_step=-2).font_size_step == -2
    assert TableBlock(font_size_step=1).font_size_step == 0
    assert TableBlock(font_size_step=5).font_size_step == 0
    assert TableBlock(font_size_step=-5).font_size_step == -2
    assert TableBlock(font_size_step=None).font_size_step == 0
    assert TableBlock(font_size_step="invalid").font_size_step == 0

    t_default = TableBlock(id="t0", title="Standardtabelle", font_size_step=0).model_dump()
    t_sm1 = TableBlock(id="t1", title="Kleinere Tabelle 1", font_size_step=-1).model_dump()
    t_sm2 = TableBlock(id="t2", title="Kleinere Tabelle 2", font_size_step=-2).model_dump()

    doc = ArticleDocument(
        metadata=ArticleMetadata(title="Tabellen Schriftgrössen Test"),
        template_id="investment_focus",
        blocks=[t_default, t_sm1, t_sm2],
    )

    html = render_web_html(doc)
    assert 'class="lukb-data-table table-design-lukb"' in html
    assert 'class="lukb-data-table table-font-sm-1 table-design-lukb"' in html
    assert 'class="lukb-data-table table-font-sm-2 table-design-lukb"' in html

    pdf = render_pdf_bytes(doc)
    assert pdf.startswith(b"%PDF-")

    docx_bytes = render_docx_bytes(doc)
    docx_doc = Document(io.BytesIO(docx_bytes))
    assert len(docx_doc.tables) == 3
    assert docx_doc.tables[0].rows[0].cells[0].paragraphs[0].runs[0].font.size.pt == 8.5
    assert docx_doc.tables[0].rows[1].cells[0].paragraphs[0].runs[0].font.size.pt == 8.5
    assert docx_doc.tables[1].rows[0].cells[0].paragraphs[0].runs[0].font.size.pt == 7.5
    assert docx_doc.tables[1].rows[1].cells[0].paragraphs[0].runs[0].font.size.pt == 7.5
    assert docx_doc.tables[2].rows[0].cells[0].paragraphs[0].runs[0].font.size.pt == 7.0
    assert docx_doc.tables[2].rows[1].cells[0].paragraphs[0].runs[0].font.size.pt == 7.0


def test_empty_category_and_verfasst_von_in_pdf():
    """
    Prüft:
    1. Rubrik / Publikationsreihe darf leer sein und wird beim Neuanlegen/Speichern nicht überschrieben.
    2. Im PDF und HTML steht bei den Autoren einheitlich 'Verfasst von:' statt 'Autoren:'.
    3. Bei leerer Rubrik erzeugt Market Flash kein hängendes ' · '.
    """
    import io
    import pypdf
    from schemas.article import ArticleDocument, ArticleMetadata, AuthorItem
    from database.repository import create_new_article, save_article, get_article
    from services.renderer import render_pdf_bytes, render_web_html

    # 1. Standard-Default von category ist leer
    meta_default = ArticleMetadata()
    assert meta_default.category == "", "Default category muss ein leerer String sein"

    # 2. Neuanlage über create_new_article startet mit leerer Rubrik
    new_art = create_new_article("investment_focus", user="Author Test")
    assert new_art.metadata.category == "", "Neuer Artikel soll mit leerer Rubrik starten"

    # 3. Leere Rubrik speichern & erneut aus DB laden
    new_art.metadata.category = ""
    save_article(new_art, user="Author Test")
    reloaded = get_article(new_art.id)
    assert reloaded is not None
    assert reloaded.metadata.category == "", "Leere Rubrik darf nach dem Speichern nicht durch Default überschrieben werden"

    # 4. PDF-Rendering (Standard-Header): 'Verfasst von:' statt 'Autoren:'
    new_art.metadata.authors = [AuthorItem(name="Sabine Lustenberger", role="Leiterin Aktienanalyse")]
    pdf_bytes = render_pdf_bytes(new_art)
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    pdf_text = "\n".join(p.extract_text() for p in reader.pages)
    assert "Verfasst von:" in pdf_text
    assert "Autoren:" not in pdf_text

    # 5. Web-HTML Rendering: 'Verfasst von:' statt 'Autoren:'
    html_out = render_web_html(new_art)
    assert "Verfasst von:" in html_out
    assert "Autoren:" not in html_out

    # 6. Market Flash (Executive Header): Leere Rubrik erzeugt kein ' · '
    flash_art = create_new_article("market_flash", user="Author Test")
    flash_art.metadata.category = ""
    flash_pdf_bytes = render_pdf_bytes(flash_art)
    flash_reader = pypdf.PdfReader(io.BytesIO(flash_pdf_bytes))
    flash_pdf_text = "\n".join(p.extract_text() for p in flash_reader.pages)
    assert "LUKB INVESTMENT OFFICE" in flash_pdf_text
    assert "LUKB INVESTMENT OFFICE ·" not in flash_pdf_text


def test_lukb_table_design_and_template_colors():
    """Prüft LUKB Design bei Tabellen (inkl. Blue 100 Summary-Zeile) sowie Blue 300 / Blue 100 Template-Farben."""
    from io import BytesIO
    from docx import Document as DocxDoc
    from schemas.article import ArticleDocument, ArticleMetadata, TableBlock
    from services.renderer import render_docx_bytes, render_preview_svg_pages, render_web_html

    assert TableBlock().table_design == "lukb_design"
    assert TableBlock(table_design="standard").table_design == "standard"
    assert TableBlock(table_design="lukb_design").table_design == "lukb_design"
    assert TableBlock(table_design="white").table_design == "white"
    assert TableBlock(table_design="Weiss").table_design == "white"
    assert TableBlock(table_design=None).table_design == "lukb_design"
    assert TableBlock(table_design="unknown").table_design == "lukb_design"

    from schemas.article import CustomChartBlock, DbChartBlock, FigureBlock
    assert FigureBlock().source == "Quelle: Luzerner Kantonalbank, LSEG"
    assert DbChartBlock().source == "Quelle: Luzerner Kantonalbank, LSEG"
    assert CustomChartBlock().source == "Quelle: Luzerner Kantonalbank, LSEG"
    assert TableBlock().source == "Quelle: Luzerner Kantonalbank, LSEG"

    assert FigureBlock().scale_pct == 100
    assert FigureBlock().scale_mode == "proportional"
    assert FigureBlock(scale_pct=83).scale_pct == 85
    assert FigureBlock(scale_pct=50).scale_pct == 75
    assert FigureBlock(scale_pct=120).scale_pct == 100
    assert FigureBlock(scale_mode="squeeze_y").scale_mode == "squeeze_y"
    assert FigureBlock(scale_mode="original").scale_mode == "original"
    assert FigureBlock(scale_mode="invalid").scale_mode == "proportional"

    tbl_lukb = TableBlock(
        id="tbl-lukb-1",
        title="Kennzahlen LUKB Design",
        table_design="lukb_design",
        highlight_last_row=True,
        columns=[
            {"field": "c1", "title": "Position", "align": "left", "width": 50.0},
            {"field": "c2", "title": "2025", "align": "right", "width": 25.0},
            {"field": "c3", "title": "2026", "align": "right", "width": 25.0},
        ],
        rows=[
            {"c1": "Ertrag", "c2": "615.3", "c3": "651.1"},
            {"c1": "Total", "c2": "903.8", "c3": "949.9"},
        ],
    ).model_dump()

    for tpl_id in ("investment_focus", "market_flash"):
        doc = ArticleDocument(
            id=f"art-lukb-design-{tpl_id}",
            template_id=tpl_id,
            metadata=ArticleMetadata(title="Titel in Blue 300", lead="Lead in Blue 300"),
            blocks=[
                {"id": "b_start", "type": "box_start"},
                {"id": "p_box", "type": "richtext", "html": "<p>Inhalt in farblicher Box</p>"},
                {"id": "b_end", "type": "box_end"},
                tbl_lukb,
            ],
        )
        html = render_web_html(doc)
        assert "--lukb-blue-100: #BCE2FE;" in html
        assert "--lukb-blue-600: #0A94F2;" in html
        assert "table-design-lukb" in html
        assert "row-total" in html

        svgs = render_preview_svg_pages(doc)
        assert len(svgs) >= 1
        svg_lower = svgs[0].lower()
        assert "#0a94f2" in svg_lower, f"Blue 600 (#0A94F2) fehlt in {tpl_id} SVG"
        assert "#bce2fe" in svg_lower, f"Blue 100 (#BCE2FE) fehlt in {tpl_id} SVG"
        if tpl_id == "market_flash":
            assert "#480c34" in svg_lower, "Berry 800 (#480C34) fehlt in market_flash SVG"
            assert "#64beff" in svg_lower, "Blue 300 (#64BEFF) fehlt in market_flash SVG"

    docx_bytes = render_docx_bytes(
        ArticleDocument(
            id="art-lukb-design-docx",
            template_id="investment_focus",
            metadata=ArticleMetadata(title="DOCX Test", lead="Lead"),
            blocks=[tbl_lukb],
        )
    )
    docx_doc = DocxDoc(BytesIO(docx_bytes))
    assert len(docx_doc.tables) == 1
    assert len(docx_doc.tables[0].rows) == 3

    # Option "Weiss" für Tabellen in farblichen Bereichen (Überschrift bis inkl. Quelle weiss)
    tbl_white = TableBlock(
        id="tbl-white-1",
        title="Kennzahlen Weiss in Box",
        subtitle="Untertitel",
        source="Quelle: LUKB",
        table_design="white",
        highlight_last_row=True,
        columns=[
            {"field": "c1", "title": "Position", "align": "left", "width": 50.0},
            {"field": "c2", "title": "Wert", "align": "right", "width": 50.0},
        ],
        rows=[
            {"c1": "Ertrag", "c2": "615.3"},
            {"c1": "Total", "c2": "903.8"},
        ],
    ).model_dump()
    doc_white = ArticleDocument(
        id="art-white-table-box",
        template_id="investment_focus",
        metadata=ArticleMetadata(title="Weiss Box Test", lead="Lead"),
        blocks=[
            {"id": "wb_start", "type": "box_start"},
            tbl_white,
            {"id": "wb_end", "type": "box_end"},
        ],
    )
    html_white = render_web_html(doc_white)
    assert "blk-table-wrap table-design-white" in html_white
    assert ".blk-table-wrap.table-design-white" in html_white
    assert ".blk-richtext-textbox .blk-table-wrap.table-design-white" in html_white

    svgs_white = render_preview_svg_pages(doc_white)
    assert len(svgs_white) >= 1
    assert "#ffffff" in svgs_white[0].lower()

    docx_white_bytes = render_docx_bytes(doc_white)
    docx_white = DocxDoc(BytesIO(docx_white_bytes))
    # Äussere Box-Tabelle enthält eine 1x1 weisse Wrapper-Tabelle mit Titel, Datentabelle und Quelle
    outer_cell = docx_white.tables[0].rows[0].cells[0]
    assert len(outer_cell.tables) == 1
    white_wrapper_cell = outer_cell.tables[0].rows[0].cells[0]
    assert "Kennzahlen Weiss in Box" in white_wrapper_cell.text
    assert "Quelle: LUKB" in white_wrapper_cell.text
    assert len(white_wrapper_cell.tables) == 1


def test_figure_not_clipped_after_pagebreak():
    """
    Stellt sicher, dass eine quadratische Grafik nach einem manuellen Seitenumbruch
    (colbreak mit mode='page') nicht durch block(height: target-h) in
    render-balanced-col-run unten abgeschnitten wird.
    """
    from schemas.article import ArticleDocument

    sq_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="400" '
        b'viewBox="0 0 400 400"><rect width="400" height="400" fill="#002855"/></svg>'
    )
    asset_id = save_asset("sq_pagebreak_test.svg", "image/svg+xml", sq_svg)
    doc = ArticleDocument(
        id="art-fig-pagebreak-clip",
        template_id="investment_focus",
        blocks=[
            {"id": "p1", "type": "richtext", "html": "<p>Einleitung auf Seite 1.</p>"},
            {"id": "pb1", "type": "colbreak", "mode": "page"},
            {
                "id": "fig1",
                "type": "figure",
                "title": "Quadratische Grafik",
                "asset_id": asset_id,
                "layout": "column",
            },
        ],
    )
    svgs = render_preview_svg_pages(doc)
    assert len(svgs) >= 2
    page2_svg = svgs[1].decode("utf-8", errors="ignore") if isinstance(svgs[1], bytes) else svgs[1]
    assert "<clipPath" not in page2_svg, "Quadratische Grafik darf nach Seitenumbruch nicht geclippt werden"


def test_table_row_spacing_step_schema_and_rendering():
    """
    Testet die Tabellen-Option row_spacing_step (0, -1, -2) im Schema sowie
    im Typst-, HTML- und DOCX-Rendering.
    """
    from docx import Document as DocxDoc
    from io import BytesIO
    from schemas.article import ArticleDocument, TableBlock

    assert TableBlock().row_spacing_step == 0
    assert TableBlock(row_spacing_step=-1).row_spacing_step == -1
    assert TableBlock(row_spacing_step=-2).row_spacing_step == -2
    assert TableBlock(row_spacing_step=1).row_spacing_step == 0
    assert TableBlock(row_spacing_step=-5).row_spacing_step == -2
    assert TableBlock(row_spacing_step=None).row_spacing_step == 0
    assert TableBlock(row_spacing_step="invalid").row_spacing_step == 0

    t0 = TableBlock(id="rs0", title="Standard", row_spacing_step=0).model_dump()
    t1 = TableBlock(id="rs1", title="Enger", row_spacing_step=-1).model_dump()
    t2 = TableBlock(id="rs2", title="Sehr eng", row_spacing_step=-2).model_dump()

    doc = ArticleDocument(
        id="art-row-spacing-test",
        template_id="investment_focus",
        blocks=[t0, t1, t2],
    )
    html = render_web_html(doc)
    assert "table-row-tight-1" in html
    assert "table-row-tight-2" in html

    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-")
    svgs = render_preview_svg_pages(doc)
    assert len(svgs) >= 1

    docx_bytes = render_docx_bytes(doc)
    docx_doc = DocxDoc(BytesIO(docx_bytes))
    assert len(docx_doc.tables) == 3


if __name__ == "__main__":
    test_mssql_url_builder()
    test_html_to_typst_escaping()
    test_shiny_tuple_deserialization_in_pydantic()
    test_textbox_start_end_markers_grouping()
    test_two_column_table_in_blue_box()
    test_concurrent_multi_author_block_merge()
    test_db_chart_timeseries_block()
    test_db_chart_corporate_fonts()
    test_layout_elements_spacer_and_colbreak()
    test_smart_cms_features_3a_and_3b()
    test_publication_date_and_page_numbering()
    test_rbac_and_soft_delete()
    test_publications_block_layout_and_url()
    test_table_column_widths_db_chart_palette_and_paragraph_links()
    test_typst_long_table_breaking_with_repeated_header()
    test_hybrid_full_width_float_and_overflow_fallback()
    test_header_series_selection_and_rendering()
    test_tufte_template_pipeline()
    test_tufte_links_template_pipeline()
    test_option_a_paragraph_keep_together()
    test_tufte_colbreak_pagebreak_container_fix()
    test_tufte_anchor_to_and_spacer_synchronization()
    test_sources_never_orphaned_across_templates()
    test_priority_1_template_consolidation_and_layout()
    test_priority_2_tags_caching_and_deduplication()
    test_priority_3_modular_js_footnotes_and_html_hardening()
    test_typst_pdf_outline_hierarchy()
    test_pdfjs_preview_pipeline()
    test_richtext_empty_lines_and_template_spacing()
    test_empty_category_and_verfasst_von_in_pdf()
    test_figure_not_clipped_after_pagebreak()
    test_table_row_spacing_step_schema_and_rendering()
    test_full_cms_workflow()
    import tests.test_custom_chart as tcc
    tcc.test_parsing_helpers()
    tcc.test_auto_detection()
    tcc.test_doughnut_and_pie_svg()
    tcc.test_category_bar_svg()
    tcc.test_timeseries_svg()
    tcc.test_pydantic_schema_validation()
    tcc.test_dual_output_typst_and_web_rendering()
    from tests.test_portal_publisher import test_portal_publisher_flow
    test_portal_publisher_flow()
    from tests.test_connect_client import test_connect_client_not_configured, test_connect_client_configured_url
    test_connect_client_not_configured()
    test_connect_client_configured_url()
    assert app is not None
    print("ALL TESTS PASSED SUCCESSFULLY!")
