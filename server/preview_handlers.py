"""
LUKB Investment Office — Vorschau-, Diagramm- & Ticker-Handler.
Behandelt DB-Chart-Vorschau, Ticker-Autovervollständigung, Auto-Typst-Toggling und manuelle Preview-Refreshes.
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import re
from typing import Any
from shiny import Inputs, Outputs, Session, reactive

from database.repository import query_latest_timeseries_values, search_tickers
from schemas.article import ArticleDocument
from server.collab import (
    get_peer_preview_mode,
    is_peer_auto_preview,
    set_peer_auto_preview,
    set_peer_preview_mode,
)
from server.state import SessionState, guard_async_effect
from services.chart_common import _render_empty_state_svg
from services.chart_generator import generate_db_chart_svg
from services.custom_chart_generator import generate_custom_chart_svg
from services.table_data import format_market_value, get_effective_table_max_date

logger = logging.getLogger("lukb_cms.preview_handlers")


def register_preview_handlers(
    input: Inputs,
    output: Outputs,
    session: Session,
    state: SessionState,
) -> None:
    """Registriert alle Vorschau- und Diagramm-Events an der Session."""

    async def _send_single_chart_preview(
        payload: Any,
        message_name: str,
        is_db_chart: bool,
    ) -> None:
        if not isinstance(payload, dict):
            return
        blk = payload.get("block")
        if not isinstance(blk, dict):
            return
        bid = str(blk.get("id", "") or "").strip()
        if not bid:
            return
        try:
            if is_db_chart:
                cur_doc = state.current_doc.get()
                max_date = cur_doc.metadata.publication_date if cur_doc else None
                svg_markup = await asyncio.to_thread(generate_db_chart_svg, blk, True, max_date)
            else:
                svg_markup = await asyncio.to_thread(generate_custom_chart_svg, blk, True)
        except Exception as exc:
            logger.warning(f"Chart-Vorschau fehlgeschlagen ({bid}): {exc}")
            svg_markup = _render_empty_state_svg(
                "Vorschau konnte nicht geladen werden",
                "Bitte Eingaben und Datumsbereich prüfen.",
                embed_fonts=True,
            )
        b64 = base64.b64encode(svg_markup.encode("utf-8")).decode("ascii")
        axis_defaults = None
        m_axes = re.search(r'data-axes-meta="([^"]+)"', svg_markup[:600])
        if m_axes:
            try:
                axis_defaults = json.loads(html.unescape(m_axes.group(1)))
            except Exception:
                axis_defaults = None
        await state.safe_send(
            message_name,
            {
                "block_id": bid,
                "data_uri": f"data:image/svg+xml;base64,{b64}",
                "axis_defaults": axis_defaults,
            },
        )

    # Einzelne DB-Chart-Vorschau im Block sofort aktualisieren
    @reactive.effect
    @reactive.event(input.lukb_preview_db_chart)
    @guard_async_effect(logger, "DB-Chart-Vorschau", state)
    async def _on_preview_db_chart() -> None:
        await _send_single_chart_preview(input.lukb_preview_db_chart(), "lukb_db_chart_svg", True)

    # Einzelne Custom-Chart-Vorschau (Clipboard) im Block sofort aktualisieren
    @reactive.effect
    @reactive.event(input.lukb_preview_custom_chart)
    @guard_async_effect(logger, "Custom-Chart-Vorschau", state)
    async def _on_preview_custom_chart() -> None:
        await _send_single_chart_preview(input.lukb_preview_custom_chart(), "lukb_custom_chart_svg", False)

    # Schnelle Ticker-Autovervollständigung für tausende Ticker in ts_db
    @reactive.effect
    @reactive.event(input.lukb_search_tickers)
    @guard_async_effect(logger, "Ticker-Suche", state)
    async def _on_search_tickers() -> None:
        payload = input.lukb_search_tickers()
        if not isinstance(payload, dict):
            return
        query = str(payload.get("query", ""))
        req_id = payload.get("request_id", 0)
        results = await asyncio.to_thread(search_tickers, query=query, limit=15)
        await state.safe_send(
            "lukb_ticker_suggestions",
            {
                "request_id": req_id,
                "query": query,
                "results": results,
            },
        )

    # DB-gestützte Tabellenzellen auflösen (letzter verfügbarer Wert gemäss Stichtagslogik)
    if hasattr(input, "lukb_resolve_table_cells"):
        @reactive.effect
        @reactive.event(input.lukb_resolve_table_cells)
        @guard_async_effect(logger, "Tabellenzellen-DB-Auflösung", state)
        async def _on_resolve_table_cells() -> None:
            payload = input.lukb_resolve_table_cells()
            if not isinstance(payload, dict):
                return
            req_id = payload.get("request_id", 0)
            block_id = str(payload.get("block_id") or "")
            bindings = payload.get("bindings")
            if not isinstance(bindings, dict) or not bindings:
                await state.safe_send(
                    "lukb_table_cells_resolved",
                    {"request_id": req_id, "block_id": block_id, "results": {}},
                )
                return

            doc_status = payload.get("doc_status")
            pub_date = payload.get("publication_date")
            max_date = get_effective_table_max_date(doc_status, pub_date)

            tickers: list[str] = []
            seen_upper: set[str] = set()
            for b in bindings.values():
                if not isinstance(b, dict):
                    continue
                t = str(b.get("ticker") or "").strip()
                if t and t.upper() not in seen_upper:
                    seen_upper.add(t.upper())
                    tickers.append(t)

            db_values = await asyncio.to_thread(query_latest_timeseries_values, tickers, max_date=max_date)

            results: dict[str, dict[str, Any]] = {}
            for key, b in bindings.items():
                if not isinstance(b, dict):
                    continue
                ticker = str(b.get("ticker") or "").strip()
                if not ticker:
                    continue
                entry = db_values.get(ticker) or db_values.get(ticker.upper())
                raw_val = entry.get("value") if isinstance(entry, dict) else None
                try:
                    decimals = int(b.get("decimals", 2))
                except (TypeError, ValueError):
                    decimals = 2
                thousands_sep = b.get("thousands_sep", True)
                if isinstance(thousands_sep, str):
                    thousands_sep = thousands_sep.strip().lower() not in ("false", "0", "no", "off")
                else:
                    thousands_sep = bool(thousands_sep)

                formatted = format_market_value(
                    raw_val,
                    decimals=decimals,
                    prefix=str(b.get("prefix") or ""),
                    suffix=str(b.get("suffix") or ""),
                    thousands_sep=thousands_sep,
                )
                dt_val = entry.get("date") if isinstance(entry, dict) else None
                results[str(key)] = {
                    "formatted": formatted,
                    "found": entry is not None and raw_val is not None,
                    "date": dt_val.isoformat() if hasattr(dt_val, "isoformat") else (str(dt_val) if dt_val else None),
                    "name": str(entry.get("name") or "") if isinstance(entry, dict) else "",
                }

            await state.safe_send(
                "lukb_table_cells_resolved",
                {
                    "request_id": req_id,
                    "block_id": block_id,
                    "results": results,
                },
            )

    # Entkoppelte Sofort-Vorschau (schneller Debounce ohne DB-Schreiboperation)
    @reactive.effect
    @reactive.event(input.lukb_request_live_preview)
    @guard_async_effect(logger, "Live-Vorschau", state)
    async def _on_request_live_preview() -> None:
        payload = input.lukb_request_live_preview()
        if not isinstance(payload, dict) or "article" not in payload:
            return
        article_data = payload["article"]
        if not isinstance(article_data, dict):
            return
        preview_mode = str(payload.get("preview_mode", get_peer_preview_mode(state.session_id, default="pdf"))).strip().lower()
        if not is_peer_auto_preview(state.session_id, default=True):
            return

        try:
            doc = ArticleDocument.model_validate(article_data)
            active_aid = state.current_article_id.get()
            if active_aid and doc.id != active_aid:
                return
            client_edit_seq = payload.get("client_edit_seq")
            state.enqueue_preview(
                doc,
                preview_mode=preview_mode,
                client_edit_seq=int(client_edit_seq) if client_edit_seq is not None else None,
            )
        except Exception as exc:
            logger.warning(f"Fehler bei entkoppelter Live-Vorschau: {exc}")

    # Umschalten der kontinuierlichen Typst-Vorschau (Auto-Typst)
    @reactive.effect
    @reactive.event(input.lukb_auto_preview_toggle)
    @guard_async_effect(logger, "Auto-Vorschau-Umschaltung", state)
    async def _on_auto_preview_toggle() -> None:
        payload = input.lukb_auto_preview_toggle()
        if not isinstance(payload, dict):
            return
        enabled = bool(payload.get("enabled", True))
        set_peer_auto_preview(state.session_id, enabled)
        if enabled and payload.get("refresh_now"):
            await state.send_active_preview(respect_auto_preview=False)

    # Umschalten des Vorschau-Modus (PDF Typst vs. Web HTML5)
    @reactive.effect
    @reactive.event(input.lukb_preview_mode_change)
    @guard_async_effect(logger, "Vorschau-Modus", state)
    async def _on_preview_mode_change() -> None:
        payload = input.lukb_preview_mode_change()
        if not isinstance(payload, dict):
            return
        mode = str(payload.get("mode", "pdf")).strip().lower()
        set_peer_preview_mode(state.session_id, mode)
        if mode in ("web", "pdf"):
            await state.send_active_preview(
                respect_auto_preview=(mode == "pdf"),
                preview_mode=mode,
            )

    # Manueller Preview-Refresh
    @reactive.effect
    @reactive.event(input.btn_refresh_preview)
    @guard_async_effect(logger, "Vorschau aktualisieren", state)
    async def _on_refresh_preview() -> None:
        await state.send_active_preview(respect_auto_preview=False)
