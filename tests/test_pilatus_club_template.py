"""Tests für das exklusive LUKB Pilatus Club Template (2-spaltig)."""

from schemas.article import ArticleDocument, ArticleMetadata
from services.chart_common import LUKB_CHART_PALETTE, PILATUS_CLUB_CHART_PALETTE, resolve_chart_palette
from services.renderer import (
    list_available_templates,
    render_pdf_bytes,
    render_preview_svg_pages,
    render_web_html,
)


def _build_pilatus_club_sample() -> ArticleDocument:
    return ArticleDocument(
        id="test-pilatus-club-001",
        template_id="pilatus_club",
        metadata=ArticleMetadata(
            title="Veranstaltungsprogramm 2026",
            subtitle="Exklusive Anlässe für Mitglieder",
            category="Private Banking",
            publication_date="2026-06-15",
            lead=(
                "Ausgewählte Begegnungen in Kultur, Wirtschaft und Kulinarik — "
                "kuratiert für die Mitglieder des LUKB Pilatus Club."
            ),
            authors=[{"name": "Dr. Anna Beispiel", "role": "Leitung Private Banking"}],
            tags=["Pilatus Club", "Exklusiv"],
        ),
        blocks=[
            {
                "id": "blk_h1",
                "type": "heading",
                "level": 1,
                "text": "Höhepunkte des Jahres",
            },
            {
                "id": "blk_h3",
                "type": "heading",
                "level": 3,
                "text": "Detailprogramm",
            },
            {
                "id": "blk_table",
                "type": "table",
                "title": "Termine im Überblick",
                "subtitle": "Stand Juni 2026",
                "columns": [
                    {"field": "monat", "title": "Monat", "align": "left"},
                    {"field": "anlass", "title": "Anlass", "align": "left"},
                ],
                "rows": [
                    {"monat": "September", "anlass": "Herbstgespräch"},
                ],
            },
            {
                "id": "blk_p1",
                "type": "richtext",
                "html": (
                    "<p>Auch im kommenden Jahr lädt der <strong>LUKB Pilatus Club</strong> "
                    "zu persönlichen Gesprächen mit führenden Persönlichkeiten ein.</p>"
                ),
            },
            {
                "id": "blk_callout",
                "type": "callout",
                "title": "Persönliche Einladung",
                "html": "<p>Die Anmeldeunterlagen erhalten Sie vier Wochen vor jedem Anlass.</p>",
            },
            {
                "id": "blk_quote",
                "type": "quote",
                "text": "Exklusivität entsteht durch echte Begegnung und regionale Verbundenheit.",
                "author": "Leitung Private Banking",
                "source": "Luzerner Kantonalbank",
            },
        ],
    )


def test_pilatus_club_registered_as_two_column():
    templates = list_available_templates()
    tpl = next((t for t in templates if t["id"] == "pilatus_club"), None)
    assert tpl is not None
    assert tpl["columns"] == 2


def test_pilatus_club_html_render():
    doc = _build_pilatus_club_sample()
    html = render_web_html(doc)
    html_lower = html.lower()
    assert "#2f0823" in html_lower
    assert "#6a5646" in html_lower
    assert "yoga for lukb light" in html_lower
    assert "yoga serif" not in html_lower
    assert ".blk-box-title" in html_lower
    assert "pilatus-page-relief" in html_lower
    assert "Veranstaltungsprogramm 2026" in html
    assert '<span class="pilatus-hero-kicker">Pilatus Club</span>' in html
    assert "PILATUS CLUB" not in html

    other_doc = _build_pilatus_club_sample()
    other_doc.template_id = "investment_focus"
    other_html = render_web_html(other_doc).lower()
    assert "yoga for lukb" not in other_html


def test_pilatus_club_typst_pdf_and_svg():
    doc = _build_pilatus_club_sample()
    pdf_bytes = render_pdf_bytes(doc)
    assert pdf_bytes.startswith(b"%PDF-")

    svgs = render_preview_svg_pages(doc)
    assert len(svgs) >= 1
    svg_lower = svgs[0].lower()
    assert "#2f0823" in svg_lower
    assert "#6a5646" in svg_lower
    assert "#eae0e6" in svg_lower


def test_pilatus_club_exclusive_chart_palette():
    blk = {"type": "db_chart", "palette": "lukb_classic"}
    assert resolve_chart_palette(blk) == LUKB_CHART_PALETTE
    assert resolve_chart_palette(blk, template_id="investment_focus") == LUKB_CHART_PALETTE
    assert resolve_chart_palette(blk, template_id="pilatus_club") == PILATUS_CLUB_CHART_PALETTE
    assert PILATUS_CLUB_CHART_PALETTE == ["#2F0823", "#590E40", "#7D1B54", "#6A5646", "#4D4D4D"]
