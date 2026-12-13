"""Tests für den PDF-Importer (services/pdf_extractor.py und services/document_importer.py)."""

from pathlib import Path
from unittest.mock import patch

import pytest
from pdfminer.pdfdocument import PDFPasswordIncorrect

from services.document_importer import import_document_bytes, import_pdf_bytes
from services.pdf_extractor import (
    _strip_repeating_edge_headers_footers,
    extract_pdf_bytes,
    order_blocks,
)

_TEST_LAYOUT_PDF = Path(__file__).resolve().parent.parent / "Blockblick_v3" / "test_layout.pdf"


def test_pdf_import_extracts_columns_box_title_and_filters_numbers():
    data = _TEST_LAYOUT_PDF.read_bytes()
    res = import_document_bytes(data, "test_layout.pdf")

    doc = res.document
    assert doc.template_id == "investment_focus"
    assert doc.metadata.title == "Marktbericht"

    block_types = [b["type"] for b in doc.blocks]
    assert block_types == ["heading", "richtext", "box_start", "richtext", "box_end"]

    assert doc.blocks[0]["text"] == "Marktbericht"
    assert "Links steht ein Satz mit Inhalt." in doc.blocks[1]["html"]
    assert "Rechts" not in doc.blocks[1]["html"]
    assert "Rechts steht ein Satz mit Inhalt." in doc.blocks[3]["html"]
    # Zahlenfilter=True standardmässig aktiv: reine Zahlenzeile "123 456 789" fehlt
    all_text = " ".join(b.get("html", "") + b.get("text", "") for b in doc.blocks)
    assert "123 456 789" not in all_text
    assert res.stats["headings"] == 1
    assert res.stats["paragraphs"] == 2


def test_pdf_import_groups_bullets_and_box_contents():
    fake_pages = [
        [
            {"id": 1, "typ": "Titel", "text": "Kernaussagen", "box": 0, "bbox": [40, 40, 200, 60]},
            {"id": 2, "typ": "Text", "text": "• Erster Punkt", "box": 0, "bbox": [40, 70, 200, 85]},
            {"id": 3, "typ": "Text", "text": "• Zweiter Punkt", "box": 0, "bbox": [40, 90, 200, 105]},
            {"id": 4, "typ": "Titel", "text": "Hinweis", "box": 1, "bbox": [40, 120, 200, 140]},
            {"id": 5, "typ": "Textfeld", "text": "Inhalt der Box.", "box": 1, "bbox": [40, 145, 200, 165]},
        ]
    ]
    with patch("services.document_importer.extract_pdf_bytes") as mock_extract:
        from services.pdf_extractor import PdfExtractionResult

        mock_extract.return_value = PdfExtractionResult(pages=fake_pages, doc_title="", warnings=[])
        res = import_pdf_bytes(b"%PDF-1.4", "sample.pdf")

    types = [b["type"] for b in res.document.blocks]
    assert types == ["heading", "richtext", "box_start", "heading", "richtext", "box_end"]
    assert res.document.blocks[1]["html"] == "<ul><li>Erster Punkt</li><li>Zweiter Punkt</li></ul>"
    assert res.document.metadata.title == "Kernaussagen"


def test_strip_repeating_edge_headers_and_footers():
    pages = [
        (
            800.0,
            [
                {"id": 1, "typ": "Text", "text": "LUKB Investment Office", "box": 0, "bbox": [40, 20, 250, 35]},
                {"id": 2, "typ": "Text", "text": "Absatz Seite 1", "box": 0, "bbox": [40, 120, 500, 160]},
                {"id": 3, "typ": "Text", "text": "Vertraulich", "box": 0, "bbox": [40, 760, 150, 775]},
            ],
        ),
        (
            800.0,
            [
                {"id": 1, "typ": "Text", "text": "LUKB Investment Office", "box": 0, "bbox": [40, 20, 250, 35]},
                {"id": 2, "typ": "Text", "text": "Absatz Seite 2", "box": 0, "bbox": [40, 120, 500, 160]},
                {"id": 3, "typ": "Text", "text": "Vertraulich", "box": 0, "bbox": [40, 760, 150, 775]},
            ],
        ),
        (
            800.0,
            [
                {"id": 1, "typ": "Text", "text": "LUKB Investment Office", "box": 0, "bbox": [40, 20, 250, 35]},
                {"id": 2, "typ": "Text", "text": "Absatz Seite 3", "box": 0, "bbox": [40, 120, 500, 160]},
                {"id": 3, "typ": "Text", "text": "Vertraulich", "box": 0, "bbox": [40, 760, 150, 775]},
            ],
        ),
    ]
    cleaned = _strip_repeating_edge_headers_footers(pages)
    assert [[b["text"] for b in p] for p in cleaned] == [
        ["Absatz Seite 1"],
        ["Absatz Seite 2"],
        ["Absatz Seite 3"],
    ]


def test_order_blocks_column_sorting():
    boxes = [
        (0, 0, 550, 20),
        (0, 30, 150, 60),
        (200, 31, 350, 60),
        (400, 30, 550, 60),
        (0, 70, 150, 90),
        (200, 70, 350, 90),
        (400, 70, 550, 90),
        (0, 100, 550, 120),
        (0, 130, 250, 190),
        (280, 130, 550, 180),
        (0, 195, 250, 220),
    ]
    data = [dict(id=i + 1, bbox=list(b), text=i) for i, b in enumerate(boxes)]
    assert [b["text"] for b in order_blocks(data, 600)] == [0, 1, 4, 2, 5, 3, 6, 7, 8, 10, 9]


def test_pdf_invalid_and_password_protected_errors():
    with pytest.raises(ValueError, match="beschädigt|gelesen"):
        extract_pdf_bytes(b"not a pdf", "broken.pdf")

    with patch("services.pdf_extractor.pdfplumber.open", side_effect=PDFPasswordIncorrect()):
        with pytest.raises(ValueError, match="passwortgeschützt"):
            extract_pdf_bytes(b"%PDF-1.4", "locked.pdf")


def test_header_has_pdf_import_menu_item():
    header_src = (Path(__file__).resolve().parent.parent / "ui" / "header.py").read_text(encoding="utf-8")
    assert "PDF importieren" in header_src
    assert "lukb_open_pdf_import_modal" in header_src
