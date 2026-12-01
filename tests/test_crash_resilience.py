"""
Regressionstests für Absturz-Resilienz & Fehlerbehandlung:
- Geschlossene/abgebrochene Shiny-Sessions im Preview-Worker und `safe_send`
- `guard_async_effect` und `guard_async_ui` fangen unerwartete Exceptions ab
- Download-Handler werfen sauberes HTTP 403 statt `None` bei fehlender Berechtigung
- Path-Traversal-Sanitisierung & paralleles Typst-Rendering auf `TYPST_CACHE_DIR`
- Chart-Generator-Fallbacks bei ungültigen Daten / NaN / `0000Q1`
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import sys
import uuid
from pathlib import Path

import pytest
from starlette.exceptions import HTTPException

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from schemas.article import ArticleDocument, ArticleMetadata
from server.collab import ACTIVE_PEERS
from server.downloads import register_download_handlers
from server.state import SessionState, guard_async_effect, guard_async_ui
from services.chart_common import _compute_aligned_nice_ticks, parse_flexible_date
from services.custom_chart_generator import generate_custom_chart_svg
from services.renderer import _sanitize_asset_filename, render_pdf_bytes


class _DummyInputs:
    def __getattr__(self, name):
        return lambda: ""


class _DisconnectingSession:
    def __init__(self, sid: str, user: str = "autor.test@lukb.ch"):
        self.id = sid
        self.user = user
        self.closed_cb = None

    def on_ended(self, cb) -> None:
        self.closed_cb = cb

    async def send_custom_message(self, name: str, payload: dict) -> None:
        raise RuntimeError("WebSocket already closed")


def test_session_safe_send_and_preview_worker_survive_disconnect(monkeypatch) -> None:
    sid = f"sess_cr_{uuid.uuid4().hex[:6]}"
    sess = _DisconnectingSession(sid)
    st = SessionState(sess, _DummyInputs())
    try:
        doc = ArticleDocument(
            id=f"art_cr_{uuid.uuid4().hex[:6]}",
            metadata=ArticleMetadata(title="Disconnect Test"),
            blocks=[],
        )
        st.sync_active_article_id(doc.id)
        st.current_doc.set(doc)

        monkeypatch.setattr("server.state.render_preview_pdf_base64", lambda d: "JVBERi0=")

        async def _run():
            ok = await st.safe_send("lukb_test", {"x": 1})
            assert ok is False

            st._preview_pending_job = {
                "job_seq": 1,
                "doc": doc,
                "mode": "pdf",
                "client_edit_seq": 1,
            }
            st._preview_running = True
            await st._run_preview_worker()
            assert st._preview_running is False

            st._on_session_ended()
            assert st._session_closed is True
            assert st.enqueue_preview(doc) == 0

        asyncio.run(_run())
    finally:
        ACTIVE_PEERS.pop(sid, None)


def test_reactive_and_ui_guards_catch_exceptions() -> None:
    log = logging.getLogger("test_guards")

    @guard_async_effect(log, "Test-Effect")
    async def _failing_effect():
        raise ValueError("boom")

    @guard_async_ui(log, "Test-UI")
    async def _failing_ui():
        raise RuntimeError("ui boom")

    res_eff = asyncio.run(_failing_effect())
    assert res_eff is None

    res_ui = asyncio.run(_failing_ui())
    assert "Ansicht konnte nicht geladen werden" in str(res_ui)


def test_download_handlers_reject_unauthorized_with_http_403(monkeypatch) -> None:
    registered: dict[str, object] = {}

    def _fake_download_button(**_kwargs):
        def _dec(fn):
            registered[fn.__name__] = fn
            return fn

        return _dec

    monkeypatch.setattr("server.downloads.render.download_button", _fake_download_button)
    doc = ArticleDocument(id="art_dl_test", metadata=ArticleMetadata(title="Test"), blocks=[])
    register_download_handlers(
        output=None,
        get_current_doc=lambda: doc,
        get_current_user=lambda: "anonymous",
    )

    with pytest.raises(HTTPException) as exc_bundle:
        registered["download_portal_bundle"]()
    assert exc_bundle.value.status_code == 403

    with pytest.raises(HTTPException) as exc_pdf:
        registered["download_pdf"]()
    assert exc_pdf.value.status_code == 403


def test_sanitize_asset_filename_prevents_path_traversal() -> None:
    name = _sanitize_asset_filename("../../etc/passwd", ".png")
    assert "/" not in name
    assert "\\" not in name
    assert ".." not in name
    assert name.endswith(".png")


def test_parallel_typst_pdf_rendering_thread_safety() -> None:
    doc = ArticleDocument(
        id="art_parallel_typst",
        metadata=ArticleMetadata(title="Parallel Typst Test"),
        blocks=[{"id": "b1", "type": "richtext", "html": "<p>Hallo LUKB</p>"}],
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: render_pdf_bytes(doc), range(4)))
    assert all(r.startswith(b"%PDF") for r in results)


def test_chart_generators_handle_invalid_dates_and_errors(monkeypatch) -> None:
    assert parse_flexible_date("0000Q1") is None
    assert parse_flexible_date("Q2 0000") is None

    ticks, ymin, ymax, step = _compute_aligned_nice_ticks(float("nan"), 10.0, 4)
    assert len(ticks) == 5
    assert ymin < ymax and step > 0

    def _boom(*args, **kwargs):
        raise RuntimeError("kaputt")

    monkeypatch.setattr("services.custom_chart_generator._render_category_bar_svg", _boom)
    svg = generate_custom_chart_svg(
        {
            "id": "blk_err",
            "type": "custom_chart",
            "chart_type": "category_bar",
            "raw_tsv": "A\tB\nX\t10",
        },
        embed_fonts=False,
    )
    assert "<svg" in svg
    assert "Diagramm konnte nicht gerendert werden" in svg
