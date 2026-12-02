"""
LUKB Investment Office — Export- & Download-Handler.
Bereitstellung von Typst-PDF, Word (DOCX), Web-HTML und Posit Connect Deploy-Bundle (.tar.gz).
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import re
from pathlib import Path
from typing import Callable
from shiny import Outputs, render
from starlette.exceptions import HTTPException

from config import can_publish, is_global_admin
from database.permissions import check_article_permission
from schemas.article import ArticleDocument
from services.portal_publisher import create_connect_bundle
from services.renderer import (
    render_docx_bytes,
    render_pdf_bytes,
    render_web_html,
)

logger = logging.getLogger("lukb_cms.downloads")


def slugify_filename(title: str) -> str:
    """Bereinigt einen Artikel-Titel für die Verwendung als Dateiname."""
    cleaned = re.sub(r"[^a-zA-Z0-9äöüÄÖÜß_-]+", "_", title.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned[:60] or "LUKB_Publikation"


def register_download_handlers(
    output: Outputs,
    get_current_doc: Callable[[], ArticleDocument | None],
    get_current_user: Callable[[], str] | None = None,
) -> None:
    """Registriert alle Export-Download-Buttons an der Shiny-Session."""

    def _has_article_read(doc: ArticleDocument | None) -> bool:
        if doc is None:
            return False
        if get_current_user is None:
            return True
        return check_article_permission(doc.id, get_current_user(), "read", allow_admin_override=True)

    # Posit Connect Static Bundle Download (.tar.gz)
    @render.download_button(
        filename=lambda: f"connect_static_portal_{datetime.now().strftime('%Y%m%d_%H%M')}.tar.gz",
        media_type="application/gzip",
    )
    def download_portal_bundle():
        if get_current_user is not None:
            uid = get_current_user()
            if not (can_publish(uid) or is_global_admin(uid)):
                raise HTTPException(status_code=403, detail="Keine Berechtigung für den Portal-Bundle-Download.")

        async def _stream_bundle():
            try:
                bundle_path = await asyncio.to_thread(create_connect_bundle)
                data = await asyncio.to_thread(Path(bundle_path).read_bytes)
                yield data
            except Exception as exc:
                logger.exception("Fehler beim Erstellen des Portal-Bundles: %s", exc)
                yield b""

        return _stream_bundle()

    # Word-Export (.docx) via python-docx
    @render.download_button(
        filename=lambda: f"{slugify_filename(get_current_doc().metadata.title if get_current_doc() else 'Publikation')}.docx",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    def download_docx():
        doc = get_current_doc()
        if doc is None or not _has_article_read(doc):
            raise HTTPException(status_code=403, detail="Kein Zugriff auf diesen Artikel.")

        async def _stream_docx():
            try:
                yield await asyncio.to_thread(render_docx_bytes, doc)
            except Exception as exc:
                logger.exception("Fehler beim DOCX-Export (%s): %s", doc.id, exc)
                yield b""

        return _stream_docx()

    # PDF-Export via Typst
    @render.download_button(
        filename=lambda: f"{slugify_filename(get_current_doc().metadata.title if get_current_doc() else 'Publikation')}.pdf",
        media_type="application/pdf",
    )
    def download_pdf():
        doc = get_current_doc()
        if doc is None or not _has_article_read(doc):
            raise HTTPException(status_code=403, detail="Kein Zugriff auf diesen Artikel.")

        async def _stream_pdf():
            try:
                yield await asyncio.to_thread(render_pdf_bytes, doc)
            except Exception as exc:
                logger.exception("Fehler beim PDF-Export (%s): %s", doc.id, exc)
                yield b""

        return _stream_pdf()

    # Web-HTML-Export via Jinja2
    @render.download_button(
        filename=lambda: f"{slugify_filename(get_current_doc().metadata.title if get_current_doc() else 'Publikation')}.html",
        media_type="text/html",
    )
    def download_html():
        doc = get_current_doc()
        if doc is None or not _has_article_read(doc):
            raise HTTPException(status_code=403, detail="Kein Zugriff auf diesen Artikel.")

        async def _stream_html():
            try:
                html_str = await asyncio.to_thread(render_web_html, doc)
                yield html_str.encode("utf-8")
            except Exception as exc:
                logger.exception("Fehler beim HTML-Export (%s): %s", doc.id, exc)
                yield b""

        return _stream_html()
