"""
server/suggestion_handlers.py
=============================
Shiny-Event-Handler für den Vorschlagsmodus (Änderungsvorschläge speichern,
einzeln/gesammelt annehmen oder ablehnen, zurückziehen und Vorschau-Toggle).
"""

from __future__ import annotations

import asyncio
import logging
from shiny import Inputs, Outputs, Session, reactive, ui

from database.repository import get_article, get_published_sync_status
from database.suggestions_repo import (
    build_suggestion_preview_doc,
    decide_suggestion_all,
    decide_suggestion_item,
    save_article_suggestion,
    withdraw_article_suggestion,
)
from schemas.article import ArticleDocument
from server.collab import (
    broadcast_article_sync,
    broadcast_presence,
    broadcast_preview_to_coauthors,
    broadcast_suggestions_update,
    collect_article_assets_map,
    get_peer_preview_mode,
    is_peer_auto_preview,
    set_peer_edit_mode,
)
from server.state import SessionState, guard_async_effect
from services.suggestion_diff import SuggestionConflictError

logger = logging.getLogger("lukb_cms.suggestion_handlers")


def register_suggestion_handlers(
    input: Inputs,
    output: Outputs,
    session: Session,
    state: SessionState,
) -> None:
    """Registriert alle Event-Handler für Änderungsvorschläge an der Session."""

    @reactive.effect
    @reactive.event(input.lukb_set_edit_mode)
    @guard_async_effect(logger, "Bearbeitungsmodus wechseln", state)
    async def _on_set_edit_mode() -> None:
        payload = input.lukb_set_edit_mode()
        if not isinstance(payload, dict):
            return
        aid = state.current_article_id.get()
        if not aid:
            return
        requested_mode = str(payload.get("mode", "direct")).strip().lower()
        if requested_mode == "direct":
            if not await asyncio.to_thread(state.can_access_article, aid, "edit"):
                state.notify("Keine Berechtigung für direktes Bearbeiten (Vorschlagsmodus bleibt aktiv).", type="warning", duration=4)
                return
        elif requested_mode == "suggest":
            if not await asyncio.to_thread(state.can_access_article, aid, "suggest"):
                state.notify("Keine Berechtigung für den Vorschlagsmodus.", type="warning", duration=4)
                return
        else:
            return

        set_peer_edit_mode(state.session_id, requested_mode)
        await broadcast_presence(aid)

    @reactive.effect
    @reactive.event(input.lukb_save_suggestion)
    @guard_async_effect(logger, "Änderungsvorschlag speichern", state)
    async def _on_save_suggestion() -> None:
        payload = input.lukb_save_suggestion()
        if not isinstance(payload, dict) or "article" not in payload:
            return
        if not state.is_authenticated:
            state.notify("Nicht authentifiziert: Vorschlag abgelehnt.", type="warning", duration=4)
            return

        proposed_doc = ArticleDocument.model_validate(payload["article"])
        aid = proposed_doc.id
        if not await asyncio.to_thread(state.can_access_article, aid, "suggest"):
            state.notify("Keine Berechtigung zum Erstellen von Änderungsvorschlägen.", type="warning", duration=4)
            return

        base_doc = None
        if payload.get("base_article"):
            try:
                base_doc = ArticleDocument.model_validate(payload["base_article"])
            except Exception:
                base_doc = None
        if base_doc is None:
            base_doc = state.current_doc.get() or await asyncio.to_thread(get_article, aid)
        if base_doc is None:
            return

        comment = str(payload.get("comment", "") or "")
        sug_info = await asyncio.to_thread(
            save_article_suggestion,
            article_id=aid,
            author_user_id=state.current_user_id,
            author_display_name=state.current_user,
            base_doc=base_doc,
            proposed_doc=proposed_doc,
            comment=comment,
        )

        ack_payload = {
            "suggestion_id": sug_info["id"],
            "open_count": sug_info["open_count"],
            "client_edit_seq": payload.get("client_edit_seq"),
        }
        await state.safe_send("lukb_suggestion_save_ack", ack_payload)
        await broadcast_suggestions_update(aid, state.current_doc.get())

        # Persönliche Live-Vorschau des Vorschlagenden mit seinem Vorschlagsstand aktualisieren
        auto_preview = bool(payload.get("auto_preview", is_peer_auto_preview(state.session_id, default=True)))
        preview_mode = str(payload.get("preview_mode", get_peer_preview_mode(state.session_id, default="pdf")))
        if auto_preview:
            await state.send_active_preview(
                proposed_doc,
                respect_auto_preview=False,
                preview_mode=preview_mode,
                client_edit_seq=payload.get("client_edit_seq"),
            )

    @reactive.effect
    @reactive.event(input.lukb_withdraw_suggestion)
    @guard_async_effect(logger, "Vorschlag zurückziehen", state)
    async def _on_withdraw_suggestion() -> None:
        payload = input.lukb_withdraw_suggestion()
        if not isinstance(payload, dict):
            return
        aid = state.current_article_id.get()
        sug_id = payload.get("suggestion_id")
        if not aid or not sug_id:
            return

        ok = await asyncio.to_thread(
            withdraw_article_suggestion,
            aid,
            int(sug_id),
            state.current_user_id,
        )
        if not ok:
            state.notify("Vorschlag konnte nicht zurückgezogen werden.", type="warning", duration=4)
            return

        cur_doc = state.current_doc.get() or await asyncio.to_thread(get_article, aid)
        await state.safe_send(
            "lukb_suggestion_withdrawn",
            {
                "article_id": aid,
                "suggestion_id": int(sug_id),
                "article": cur_doc.model_dump() if cur_doc else None,
            },
        )
        await broadcast_suggestions_update(aid, cur_doc)
        if cur_doc:
            await state.send_active_preview(cur_doc, respect_auto_preview=True)
        ui.notification_show("Änderungsvorschlag wurde zurückgezogen.", type="message", duration=3)

    @reactive.effect
    @reactive.event(input.lukb_decide_suggestion_item)
    @guard_async_effect(logger, "Änderungsvorschlag entscheiden", state)
    async def _on_decide_suggestion_item() -> None:
        payload = input.lukb_decide_suggestion_item()
        if not isinstance(payload, dict):
            return
        aid = state.current_article_id.get()
        sug_id = payload.get("suggestion_id")
        target_key = str(payload.get("target_key") or "").strip()
        decision = str(payload.get("decision") or "").strip()
        force_overwrite = bool(payload.get("force_overwrite", False))
        if not aid or not sug_id or not target_key or decision not in ("accept", "reject"):
            return

        try:
            res = await asyncio.to_thread(
                decide_suggestion_item,
                aid,
                int(sug_id),
                target_key,
                decision,
                state.current_user_id,
                state.current_user,
                force_overwrite=force_overwrite,
            )
        except SuggestionConflictError as exc:
            await state.safe_send(
                "lukb_suggestion_conflict",
                {
                    "suggestion_id": int(sug_id),
                    "target_key": target_key,
                    "decision": decision,
                    "message": str(exc),
                },
            )
            return
        except PermissionError as exc:
            state.notify(str(exc), type="warning", duration=5)
            return

        updated_doc: ArticleDocument = res["doc"]
        state.current_doc.set(updated_doc)

        if decision == "accept":
            assets_map = await asyncio.to_thread(collect_article_assets_map, updated_doc)
            pub_sync = (
                await asyncio.to_thread(get_published_sync_status, updated_doc.id)
                if updated_doc.status == "published"
                else None
            )
            await broadcast_article_sync(
                article_id=updated_doc.id,
                doc=updated_doc,
                sender_session_id=state.session_id,
                author_name=state.current_user,
                include_sender=True,
                assets_map=assets_map,
                publish_sync=pub_sync,
            )
            pdf_b64, web_html = await state.send_active_preview(updated_doc, respect_auto_preview=True)
            await broadcast_preview_to_coauthors(
                state.session_id,
                updated_doc,
                pre_rendered_pdf_base64=pdf_b64,
                pre_rendered_html=web_html,
            )

        await broadcast_suggestions_update(updated_doc.id, updated_doc)
        ui.notification_show(
            "Änderung übernommen." if decision == "accept" else "Änderung abgelehnt.",
            type="message",
            duration=3,
        )

    @reactive.effect
    @reactive.event(input.lukb_decide_suggestion_all)
    @guard_async_effect(logger, "Alle Änderungsvorschläge entscheiden", state)
    async def _on_decide_suggestion_all() -> None:
        payload = input.lukb_decide_suggestion_all()
        if not isinstance(payload, dict):
            return
        aid = state.current_article_id.get()
        sug_id = payload.get("suggestion_id")
        decision = str(payload.get("decision") or "").strip()
        force_overwrite = bool(payload.get("force_overwrite", False))
        if not aid or not sug_id or decision not in ("accept_all", "reject_all"):
            return

        try:
            res = await asyncio.to_thread(
                decide_suggestion_all,
                aid,
                int(sug_id),
                decision,
                state.current_user_id,
                state.current_user,
                force_overwrite=force_overwrite,
            )
        except SuggestionConflictError as exc:
            await state.safe_send(
                "lukb_suggestion_conflict",
                {
                    "suggestion_id": int(sug_id),
                    "target_key": "__all__",
                    "decision": decision,
                    "message": str(exc),
                },
            )
            return
        except PermissionError as exc:
            state.notify(str(exc), type="warning", duration=5)
            return

        updated_doc: ArticleDocument = res["doc"]
        state.current_doc.set(updated_doc)

        if decision == "accept_all":
            assets_map = await asyncio.to_thread(collect_article_assets_map, updated_doc)
            pub_sync = (
                await asyncio.to_thread(get_published_sync_status, updated_doc.id)
                if updated_doc.status == "published"
                else None
            )
            await broadcast_article_sync(
                article_id=updated_doc.id,
                doc=updated_doc,
                sender_session_id=state.session_id,
                author_name=state.current_user,
                include_sender=True,
                assets_map=assets_map,
                publish_sync=pub_sync,
            )
            pdf_b64, web_html = await state.send_active_preview(updated_doc, respect_auto_preview=True)
            await broadcast_preview_to_coauthors(
                state.session_id,
                updated_doc,
                pre_rendered_pdf_base64=pdf_b64,
                pre_rendered_html=web_html,
            )

        await broadcast_suggestions_update(updated_doc.id, updated_doc)
        ui.notification_show(
            "Alle Änderungen des Vorschlags übernommen." if decision == "accept_all" else "Alle Änderungen abgelehnt.",
            type="message",
            duration=4,
        )

    @reactive.effect
    @reactive.event(input.lukb_preview_suggestion_toggle)
    @guard_async_effect(logger, "Vorschlags-Vorschau umschalten", state)
    async def _on_preview_suggestion_toggle() -> None:
        payload = input.lukb_preview_suggestion_toggle()
        if not isinstance(payload, dict):
            return
        aid = state.current_article_id.get()
        if not aid:
            return
        enabled = bool(payload.get("enabled", False))
        sug_id = payload.get("suggestion_id")
        preview_mode = str(payload.get("preview_mode", get_peer_preview_mode(state.session_id, default="pdf")))

        target_doc: ArticleDocument | None = None
        if enabled and sug_id:
            target_doc = await asyncio.to_thread(
                build_suggestion_preview_doc,
                aid,
                int(sug_id),
                state.current_user_id,
            )
        if target_doc is None:
            target_doc = state.current_doc.get() or await asyncio.to_thread(get_article, aid)
        if target_doc is not None:
            await state.send_active_preview(
                target_doc,
                respect_auto_preview=False,
                preview_mode=preview_mode,
            )
