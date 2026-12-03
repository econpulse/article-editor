"""
Tests für den Dokumentenimport (.docx und .txt) sowie die UI-/Handler-Integration.
"""

from __future__ import annotations

import base64
import io
from pathlib import Path

import docx
import pytest

from services.document_importer import (
    DEFAULT_IMPORT_TEMPLATE_ID,
    import_document_bytes,
    import_docx_bytes,
    import_txt_bytes,
)

# 1x1 transparent PNG
_SAMPLE_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def test_import_txt_paragraphs_headings_and_lists():
    raw_text = (
        "# Haupttitel im Text\n\n"
        "Erster Absatz mit\nZeilenumbruch.\n\n"
        "## Unterkapitel\n\n"
        "- Punkt Eins\n"
        "- Punkt Zwei\n\n"
        "1. Erstens\n"
        "2. Zweitens\n"
    )
    res = import_txt_bytes(raw_text.encode("utf-8"), filename="notizen.txt")
    doc = res.document

    assert doc.template_id == DEFAULT_IMPORT_TEMPLATE_ID
    assert doc.status == "draft"
    assert doc.metadata.title == ""
    assert doc.metadata.lead == ""
    assert doc.metadata.authors == []
    assert doc.metadata.publication_date == ""

    assert len(doc.blocks) == 5
    assert doc.blocks[0]["type"] == "heading"
    assert doc.blocks[0]["level"] == 1
    assert doc.blocks[0]["text"] == "Haupttitel im Text"

    assert doc.blocks[1]["type"] == "richtext"
    assert "Erster Absatz mit<br>Zeilenumbruch." in doc.blocks[1]["html"]

    assert doc.blocks[2]["type"] == "heading"
    assert doc.blocks[2]["level"] == 2

    assert doc.blocks[3]["type"] == "richtext"
    assert "<ul>" in doc.blocks[3]["html"]
    assert "<li>Punkt Eins</li>" in doc.blocks[3]["html"]

    assert doc.blocks[4]["type"] == "richtext"
    assert "<ol>" in doc.blocks[4]["html"]
    assert "<li>Erstens</li>" in doc.blocks[4]["html"]

    assert res.stats["headings"] == 2
    assert res.stats["paragraphs"] == 3


def test_import_txt_cp1252_fallback():
    raw_bytes = "Zürich & Luzern — Rückblick\n\nZweiter Absatz.".encode("cp1252")
    res = import_txt_bytes(raw_bytes, filename="legacy.txt")
    assert len(res.document.blocks) == 2
    assert "Zürich" in res.document.blocks[0]["html"]


def test_import_docx_headings_paragraphs_images_and_tables():
    word_doc = docx.Document()

    # Überschrift 1
    word_doc.add_heading("Marktausblick Q4", level=1)

    # Absatz mit Formatierungen
    p = word_doc.add_paragraph("Einleitung mit ")
    r_bold = p.add_run("fettem")
    r_bold.bold = True
    p.add_run(" und ")
    r_italic = p.add_run("kursivem")
    r_italic.italic = True
    p.add_run(" Text.")

    # Liste
    word_doc.add_paragraph("Erster Punkt", style="List Bullet")
    word_doc.add_paragraph("Zweiter Punkt", style="List Bullet")

    # Eingebettete Grafik (PNG)
    img_p = word_doc.add_paragraph()
    img_p.add_run().add_picture(io.BytesIO(_SAMPLE_PNG_BYTES))

    # Tabelle mit Header + Body + verbundenen Zellen
    table = word_doc.add_table(rows=3, cols=3)
    table.cell(0, 0).text = "Region"
    table.cell(0, 1).text = "Gewicht"
    table.cell(0, 2).text = "Kommentar"

    table.cell(1, 0).text = "Schweiz"
    table.cell(1, 1).text = "35 %"
    table.cell(1, 2).text = "Übergewichtet"

    # Horizontaler Merge in Body-Zeile 2 (row index 1 im Body)
    table.cell(2, 0).merge(table.cell(2, 1))
    table.cell(2, 0).text = "Total"
    table.cell(2, 2).text = "100 %"

    buf = io.BytesIO()
    word_doc.save(buf)
    docx_bytes = buf.getvalue()

    saved_assets: list[tuple[str, str, int, str | None]] = []

    def _fake_asset_saver(fname: str, mime: str, blob: bytes, aid: str | None) -> str:
        saved_assets.append((fname, mime, len(blob), aid))
        return "asset_test_123"

    res = import_document_bytes(
        data=docx_bytes,
        filename="bericht.docx",
        asset_saver=_fake_asset_saver,
    )
    doc = res.document

    assert doc.template_id == "investment_focus"
    assert doc.metadata.title == ""
    assert doc.metadata.lead == ""
    assert doc.metadata.authors == []
    assert doc.metadata.publication_date == ""

    types = [b["type"] for b in doc.blocks]
    assert types == ["heading", "richtext", "richtext", "figure", "table"]

    assert doc.blocks[0]["level"] == 1
    assert doc.blocks[0]["text"] == "Marktausblick Q4"

    assert "<strong>fettem</strong>" in doc.blocks[1]["html"]
    assert "<em>kursivem</em>" in doc.blocks[1]["html"]

    assert "<ul>" in doc.blocks[2]["html"]
    assert "<li>Erster Punkt</li>" in doc.blocks[2]["html"]
    assert "<li>Zweiter Punkt</li>" in doc.blocks[2]["html"]

    assert doc.blocks[3]["asset_id"] == "asset_test_123"
    assert len(saved_assets) == 1
    assert saved_assets[0][1] == "image/png"
    assert saved_assets[0][3] == doc.id

    tbl_blk = doc.blocks[4]
    assert [c["title"] for c in tbl_blk["columns"]] == ["Region", "Gewicht", "Kommentar"]
    assert len(tbl_blk["rows"]) == 2
    assert tbl_blk["rows"][0]["col_1"] == "Schweiz"
    assert tbl_blk["rows"][1]["col_1"] == "Total"
    assert tbl_blk["merges"] == [{"row": 1, "col": 0, "rowspan": 1, "colspan": 2}]

    assert res.stats == {
        "headings": 1,
        "paragraphs": 2,
        "figures": 1,
        "tables": 1,
        "skipped_images": 0,
    }


def test_import_docx_header_metadata_optional():
    word_doc = docx.Document()
    word_doc.core_properties.title = "Quartalsbericht"
    word_doc.core_properties.author = "Max Muster"
    word_doc.add_paragraph("Nur ein Absatz.")

    buf = io.BytesIO()
    word_doc.save(buf)

    res = import_docx_bytes(buf.getvalue(), filename="meta.docx")
    assert res.document.metadata.title == "Quartalsbericht"
    assert len(res.document.metadata.authors) == 1
    assert res.document.metadata.authors[0].name == "Max Muster"
    assert res.document.metadata.lead == ""


def test_import_unsupported_extension_raises():
    with pytest.raises(ValueError, match="Nicht unterstütztes Dateiformat"):
        import_document_bytes(b"hello", filename="dokument.pdf")


def test_workflow_menu_and_handler_wired():
    root = Path(__file__).resolve().parent.parent
    header_src = (root / "ui" / "header.py").read_text(encoding="utf-8")
    server_init_src = (root / "server" / "__init__.py").read_text(encoding="utf-8")

    assert "Import docx/txt" in header_src
    assert "lukb_open_import_modal" in header_src
    assert "register_import_handlers" in server_init_src
