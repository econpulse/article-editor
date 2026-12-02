"""
Tests für den flexiblen Grid-Bereich (`grid_start` / `grid_end` -> `grid_group`)
über Schema, Gruppierung (inkl. Verschachtelung mit `box_start`/`box_end`),
alle 5 Typst-Templates, Web-HTML, DOCX und Editor-Toolbar.
"""

from __future__ import annotations

import pytest

from schemas.article import (
    ArticleDocument,
    ArticleMetadata,
    GridEndBlock,
    GridStartBlock,
    parse_block,
)
from services.renderer import (
    _group_blocks_into_render_items,
    extract_glossary_terms_from_article,
    render_docx_bytes,
    render_pdf_bytes,
    render_preview_svg_pages,
    render_web_html,
)
from ui.editor import TOOLBAR_BLOCKS


def test_grid_block_schema_and_toolbar():
    blk_start = parse_block({
        "type": "grid_start",
        "columns": 3,
        "column_ratios": "1:2:1",
        "vertical_align": "horizon",
        "gutter": "compact",
        "layout": "full",
    })
    assert isinstance(blk_start, GridStartBlock)
    assert blk_start.columns == 3
    assert blk_start.column_ratios == "1:2:1"
    assert blk_start.vertical_align == "horizon"
    assert blk_start.gutter == "compact"
    assert blk_start.layout == "full"
    assert blk_start.full_position == "inline"

    blk_clamped = parse_block({"type": "grid_start", "columns": 99, "column_ratios": "invalid"})
    assert isinstance(blk_clamped, GridStartBlock)
    assert blk_clamped.columns == 3
    assert blk_clamped.column_ratios == "equal"

    blk_end = parse_block({"type": "grid_end"})
    assert isinstance(blk_end, GridEndBlock)

    toolbar_types = [b.type_id for b in TOOLBAR_BLOCKS]
    assert "grid_pair" in toolbar_types


def test_grid_grouping_and_nesting_with_boxes():
    flat = [
        {"type": "box_start", "id": "b1"},
        {"type": "heading", "level": 2, "text": "Übersicht"},
        {"type": "grid_start", "id": "g1", "columns": 2, "column_ratios": "1:2"},
        {"type": "richtext", "html": "<p>Links</p>"},
        {"type": "richtext", "html": "<p>Rechts</p>"},
        {"type": "grid_end", "id": "g2"},
        {"type": "box_end", "id": "b2"},
        {"type": "grid_start", "id": "g3", "columns": 3},
        {"type": "box_start", "id": "b3"},
        {"type": "richtext", "html": '<p><span class="glossary-term" data-tooltip="Swiss Market Index">SMI</span>-Box</p>'},
        {"type": "box_end", "id": "b4"},
        {"type": "richtext", "html": "<p>Mitte</p>"},
        {"type": "richtext", "html": "<p>Rechts</p>"},
        {"type": "grid_end", "id": "g4"},
    ]
    grouped = _group_blocks_into_render_items(flat)
    assert len(grouped) == 2

    assert grouped[0]["type"] == "textbox_group"
    assert grouped[0]["children"][0]["type"] == "heading"
    assert grouped[0]["children"][1]["type"] == "grid_group"
    assert grouped[0]["children"][1]["columns"] == 2
    assert len(grouped[0]["children"][1]["children"]) == 2

    assert grouped[1]["type"] == "grid_group"
    assert grouped[1]["columns"] == 3
    assert grouped[1]["children"][0]["type"] == "textbox_group"

    terms = extract_glossary_terms_from_article(grouped)
    assert {t["term"] for t in terms} == {"SMI"}


def test_grid_headings_stay_with_following_block():
    flat = [
        {"type": "grid_start", "columns": 2},
        {"type": "heading", "level": 2, "text": "Spalte 1 Titel"},
        {"type": "richtext", "html": "<p>Spalte 1 Text</p>"},
        {"type": "heading", "level": 2, "text": "Spalte 2 Ober"},
        {"type": "heading", "level": 3, "text": "Spalte 2 Unter"},
        {"type": "richtext", "html": "<p>Spalte 2 Text</p>"},
        {"type": "grid_end"},
    ]
    grouped = _group_blocks_into_render_items(flat)
    assert len(grouped) == 1
    cells = grouped[0]["cells"]
    assert len(cells) == 2
    assert [b["type"] for b in cells[0]] == ["heading", "richtext"]
    assert [b["type"] for b in cells[1]] == ["heading", "heading", "richtext"]

    doc = ArticleDocument(
        template_id="advisory_onecol",
        metadata=ArticleMetadata(title="Heading in Grid", publication_date="2026-12-02"),
        blocks=flat,
    )
    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-")
    html_out = render_web_html(doc)
    assert html_out.count('class="blk-grid-cell"') == 2


def _build_grid_sample_doc(template_id: str) -> ArticleDocument:
    return ArticleDocument(
        template_id=template_id,
        metadata=ArticleMetadata(
            title="Grid-Layout Test",
            subtitle="Multi-Template-Check",
            lead="Einleitungstext über dem Grid-Bereich.",
            publication_date="2026-12-02",
        ),
        blocks=[
            {"type": "richtext", "html": "<p>Einleitender Absatz vor dem 3-spaltigen Raster.</p>"},
            {
                "type": "grid_start",
                "columns": 3,
                "column_ratios": "1:2:1",
                "vertical_align": "top",
                "gutter": "normal",
                "layout": "full",
            },
            {
                "type": "custom_chart",
                "chart_type": "pie",
                "title": "Allokation",
                "subtitle": "in %",
                "source": "LUKB",
                "series": [
                    {
                        "name": "Anteil",
                        "data": [
                            {"label": "Aktien", "value": 60.0},
                            {"label": "Obligationen", "value": 40.0},
                        ],
                    }
                ],
            },
            {
                "type": "richtext",
                "html": "<p><strong>Kommentar:</strong> Ausgewogene Positionierung mit Fokus auf Qualität.</p>",
            },
            {
                "type": "table",
                "title": "Kennzahlen",
                "columns": [
                    {"field": "col_1", "title": "Asset", "align": "left"},
                    {"field": "col_2", "title": "Gewicht", "align": "right"},
                ],
                "rows": [
                    {"col_1": "Aktien", "col_2": "60 %"},
                    {"col_1": "Obligationen", "col_2": "40 %"},
                ],
                "layout": "full",
            },
            {"type": "richtext", "html": "<p>Zweite Zeile Zelle 1.</p>"},
            {"type": "richtext", "html": "<p>Zweite Zeile Zelle 2.</p>"},
            {"type": "grid_end"},
            {"type": "richtext", "html": "<p>Abschliessender Text nach dem Grid-Bereich.</p>"},
        ],
    )


@pytest.mark.parametrize(
    "template_id",
    [
        "advisory_onecol",
        "investment_focus",
        "market_flash",
        "investment_tufte",
        "factsheet",
    ],
)
def test_grid_renders_typst_pdf_and_svg_all_templates(template_id: str):
    doc = _build_grid_sample_doc(template_id)
    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 2000

    svgs = render_preview_svg_pages(doc)
    assert len(svgs) >= 1
    assert "<svg" in svgs[0]


@pytest.mark.parametrize("template_id", ["advisory_onecol", "investment_tufte", "factsheet"])
def test_grid_renders_web_html(template_id: str):
    doc = _build_grid_sample_doc(template_id)
    html_out = render_web_html(doc)
    assert "blk-grid-group" in html_out
    assert "grid-template-columns: 1fr 2fr 1fr" in html_out
    assert "Kommentar:" in html_out


def test_grid_renders_docx():
    doc = _build_grid_sample_doc("advisory_onecol")
    docx_bytes = render_docx_bytes(doc)
    assert len(docx_bytes) > 2000
