"""
LUKB Investment Office — Editor-, Autosave- & Kollaborations-Handler.
Behandelt Asset-Uploads, Live-Fokus / Cursor-Presence, Debounced Autosave und 3-Wege-Block-Merge.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from shiny import Inputs, Outputs, Session, reactive, ui

from database.repository import (
    get_article,
    get_published_sync_status,
    list_article_revisions,
    restore_article_revision,
    save_article,
    save_asset,
)
from schemas.article import ArticleDocument
from services.media_library import sync_article_shared_media
from services.svg_sanitize import validate_uploaded_image_bytes
from server.collab import (
    broadcast_article_list_to_all,
    broadcast_article_sync,
    broadcast_presence,
    broadcast_preview_to_coauthors,
    collect_article_assets_map,
    get_peer_preview_mode,
    is_peer_auto_preview,
    set_peer_auto_preview,
    set_peer_focus,
    set_peer_preview_mode,
    transfer_block_lock,
)
from server.state import SessionState, guard_async_effect, is_state_active_authenticated

logger = logging.getLogger("lukb_cms.editor_handlers")
_MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB Raw-Limit für hochgeladene Grafiken


def register_editor_handlers(
    input: Inputs,
    output: Outputs,
    session: Session,
    state: SessionState,
) -> None:
    """Registriert alle Autosave-, Block- und Asset-Events an der Session."""

    # Upload einer Grafikdatei (SVG, PNG, JPG) in die MSSQL-Datenbank
    @reactive.effect
    @reactive.event(input.lukb_upload_asset)
    @guard_async_effect(logger, "Grafik-Upload", state)
    async def _on_upload_asset() -> None:
        if not await is_state_active_authenticated(state):
            state.notify("Nicht authentifiziert: Upload abgelehnt.", type="warning", duration=4)
            return
        payload = input.lukb_upload_asset()
        if not isinstance(payload, dict):
            return
        aid = payload.get("article_id") or state.current_article_id.get()
        can_edit = bool(aid and await asyncio.to_thread(state.can_access_article, aid, "edit"))
        can_suggest = can_edit or bool(aid and await asyncio.to_thread(state.can_access_article, aid, "suggest"))
        if not can_suggest:
            state.notify("Keine Bearbeitungs- oder Vorschlagsberechtigung für diesen Artikel.", type="warning", duration=4)
            return
        b64_str = str(payload.get("base64_data", "") or "").strip()
        if not b64_str:
            return
        if "," in b64_str and b64_str.lower().startswith("data:"):
            b64_str = b64_str.split(",", 1)[1].strip()
        if len(b64_str) > int(_MAX_UPLOAD_BYTES * 1.4):
            state.notify("Datei ist zu gross (maximal 15 MB erlaubt).", type="warning", duration=5)
            return
        try:
            raw_bytes = base64.b64decode(b64_str, validate=True)
        except (ValueError, binascii.Error):
            state.notify("Ungültige Bilddaten beim Upload (Base64-Fehler).", type="warning", duration=5)
            return
        if not raw_bytes or len(raw_bytes) > _MAX_UPLOAD_BYTES:
            state.notify("Datei ist leer oder überschreitet das Limit von 15 MB.", type="warning", duration=5)
            return
        try:
            norm_mime, clean_bytes = await asyncio.to_thread(
                validate_uploaded_image_bytes,
                str(payload.get("mime_type") or ""),
                raw_bytes,
            )
        except ValueError as exc:
            state.notify(f"Ungültige Bilddatei: {exc}", type="warning", duration=5)
            return
        try:
            await asyncio.to_thread(
                save_asset,
                filename=payload.get("filename", "grafik.svg"),
                mime_type=norm_mime,
                data=clean_bytes,
                article_id=aid,
                asset_id=payload.get("asset_id"),
                allow_overwrite=can_edit,
            )
        except PermissionError as exc:
            state.notify(str(exc), type="warning", duration=5)
            return
        except Exception as exc:
            logger.exception("Fehler beim Speichern des Assets")
            state.notify(f"Asset konnte nicht gespeichert werden: {exc}", type="error", duration=5)
            return
        await state.send_active_preview(respect_auto_preview=True)

    # Live-Fokus-Meldung eines Autors (welcher Block / welches Feld wird gerade editiert?)
    @reactive.effect
    @reactive.event(input.lukb_collab_focus)
    @guard_async_effect(logger, "Fokus-Presence", state)
    async def _on_collab_focus() -> None:
        payload = input.lukb_collab_focus()
        if not isinstance(payload, dict):
            return
        cur_aid = state.current_article_id.get()
        if not cur_aid or not await asyncio.to_thread(state.can_access_article, cur_aid, "read"):
            return
        target = str(payload.get("target", ""))
        raw_idle = payload.get("idle")
        is_idle = bool(raw_idle) if raw_idle is not None else None
        aid = set_peer_focus(state.session_id, target, is_idle=is_idle)
        if aid:
            await broadcast_presence(aid)

    # Soft-Lock für einen Block aktiv übernehmen
    @reactive.effect
    @reactive.event(input.lukb_request_block_lock)
    @guard_async_effect(logger, "Block-Sperre", state)
    async def _on_request_block_lock() -> None:
        payload = input.lukb_request_block_lock()
        if not isinstance(payload, dict):
            return
        cur_aid = state.current_article_id.get()
        if not cur_aid or not await asyncio.to_thread(state.can_access_article, cur_aid, "edit"):
            state.notify("Keine Bearbeitungsberechtigung für diesen Artikel.", type="warning", duration=4)
            return
        block_id = str(payload.get("block_id", "")).strip()
        if block_id:
            await transfer_block_lock(state.session_id, block_id)

    # Revisions-Historie für aktuellen Artikel laden
    @reactive.effect
    @reactive.event(input.lukb_open_revisions)
    @guard_async_effect(logger, "Revisions-Historie", state)
    async def _on_open_revisions() -> None:
        aid = state.current_article_id.get()
        if not aid:
            return
        if not await asyncio.to_thread(state.can_access_article, aid, "read"):
            state.notify("Keine Berechtigung für die Revisions-Historie.", type="warning", duration=4)
            return
        revs = await asyncio.to_thread(list_article_revisions, aid, 40)
        doc = state.current_doc.get()
        await state.safe_send(
            "lukb_revisions_list",
            {
                "article_id": aid,
                "title": doc.metadata.title if doc else "",
                "revisions": revs,
            },
        )

    # Gespeicherte Revision wiederherstellen
    @reactive.effect
    @reactive.event(input.lukb_restore_revision)
    @guard_async_effect(logger, "Revision wiederherstellen", state)
    async def _on_restore_revision() -> None:
        payload = input.lukb_restore_revision()
        if not isinstance(payload, dict):
            return
        aid = state.current_article_id.get()
        rev_id = payload.get("revision_id")
        if not aid or not rev_id:
            return
        if not await asyncio.to_thread(state.can_access_article, aid, "edit"):
            ui.notification_show("Keine Bearbeitungsberechtigung zum Wiederherstellen einer Revision.", type="warning", duration=4)
            return
        try:
            save_info = await asyncio.to_thread(
                restore_article_revision,
                aid,
                int(rev_id),
                user=state.current_user,
            )
            if not save_info:
                ui.notification_show("Revision konnte nicht wiederhergestellt werden.", type="warning", duration=4)
                return
            restored_doc = save_info.pop("doc_obj", None) or ArticleDocument.model_validate(save_info["article"])
            state.current_doc.set(restored_doc)
            assets_map = await asyncio.to_thread(collect_article_assets_map, restored_doc)
            pub_sync = await asyncio.to_thread(get_published_sync_status, restored_doc.id)

            await broadcast_article_sync(
                article_id=restored_doc.id,
                doc=restored_doc,
                sender_session_id=state.session_id,
                author_name=state.current_user,
                include_sender=True,
                assets_map=assets_map,
                publish_sync=pub_sync,
            )
            await state.send_article_list(restored_doc.id)
            await broadcast_article_list_to_all(exclude_session_id=state.session_id)
            pdf_b64, web_html = await state.send_active_preview(restored_doc, respect_auto_preview=False)
            await broadcast_preview_to_coauthors(
                state.session_id,
                restored_doc,
                pre_rendered_pdf_base64=pdf_b64,
                pre_rendered_html=web_html,
            )
            ui.notification_show(f"Revision #{rev_id} wurde wiederhergestellt.", type="message", duration=4)
        except Exception as exc:
            logger.exception("Fehler bei Revisions-Wiederherstellung")
            ui.notification_show(f"Wiederherstellung fehlgeschlagen: {exc}", type="error")

    # Debounced Autosave & Manuelles Speichern (inkl. 3-Wege-Block-Merge & Live-Broadcast)
    @reactive.effect
    @reactive.event(input.lukb_autosave_payload)
    @guard_async_effect(logger, "Autosave", state)
    async def _on_autosave() -> None:
        payload = input.lukb_autosave_payload()
        if not isinstance(payload, dict) or "article" not in payload:
            return
        try:
            doc = ArticleDocument.model_validate(payload["article"])
            if not await is_state_active_authenticated(state):
                ui.notification_show("Nicht authentifiziert: Speichern abgelehnt.", type="warning", duration=4)
                return
            existing_art = await asyncio.to_thread(get_article, doc.id)
            if existing_art is None:
                state.notify("Unbekannter Artikel: Autosave abgelehnt.", type="warning", duration=4)
                return
            if not await asyncio.to_thread(state.can_access_article, doc.id, "edit"):
                ui.notification_show("Keine Bearbeitungsberechtigung für diesen Artikel.", type="warning", duration=4)
                return
            base_doc = None
            if payload.get("base_article"):
                try:
                    base_doc = ArticleDocument.model_validate(payload["base_article"])
                except Exception as base_exc:
                    logger.warning("base_article Validierung fehlgeschlagen (%s): %s", doc.id, base_exc)
                    base_doc = None

            user_label = state.current_user
            await asyncio.to_thread(sync_article_shared_media, doc, state.current_user_id)
            save_info = await asyncio.to_thread(
                save_article,
                doc=doc,
                user=user_label,
                create_revision=bool(payload.get("create_revision", False)),
                revision_note=str(payload.get("revision_note", "")),
                base_doc=base_doc,
                preserve_db_status=True,
            )
            merged_doc = save_info.pop("doc_obj", None) or ArticleDocument.model_validate(save_info["article"])
            if (
                getattr(state, "_session_closed", False)
                or merged_doc.id in getattr(state, "_revoked_article_ids", set())
                or (hasattr(state, "_active_article_id_plain") and state._active_article_id_plain != merged_doc.id)
            ):
                logger.info("Autosave-Abschluss verworfen, da Session gewechselt, geschlossen oder Zugriff entzogen wurde.")
                return
            state.sync_active_article_id(merged_doc.id)
            state.current_doc.set(merged_doc)

            known_asset_ids = payload.get("known_asset_ids")
            assets_map = await asyncio.to_thread(
                collect_article_assets_map,
                merged_doc,
                known_asset_ids=known_asset_ids,
            )
            save_info["assets"] = assets_map
            pub_sync = (
                await asyncio.to_thread(get_published_sync_status, merged_doc.id)
                if merged_doc.status == "published"
                else None
            )
            save_info["publish_sync"] = pub_sync
            if payload.get("client_edit_seq") is not None:
                save_info["client_edit_seq"] = payload.get("client_edit_seq")
            await state.safe_send("lukb_autosave_ack", save_info)

            # Sidebar-Refresh nur ausführen, wenn Titel, Status, Kategorie oder Revisions-Snapshot geändert wurden
            meta_changed = False
            if base_doc is not None:
                meta_changed = (
                    doc.metadata.title != base_doc.metadata.title
                    or doc.metadata.category != base_doc.metadata.category
                    or doc.status != base_doc.status
                )
            else:
                meta_changed = True

            if meta_changed or payload.get("create_revision"):
                await state.send_article_list(merged_doc.id)
                if meta_changed:
                    await broadcast_article_list_to_all(exclude_session_id=state.session_id)

            auto_preview = bool(payload.get("auto_preview", is_peer_auto_preview(state.session_id, default=True)))
            set_peer_auto_preview(state.session_id, auto_preview)

            preview_mode = str(payload.get("preview_mode", get_peer_preview_mode(state.session_id, default="pdf")))
            set_peer_preview_mode(state.session_id, preview_mode)

            # Vorschau für den Sender nur rendern, wenn sie nicht bereits aktuell ist (vermeidet Doppel-Rendering bei Autosave)
            preview_already_current = bool(payload.get("preview_already_current", False)) and not bool(save_info.get("merged", False))

            pdf_base64 = None
            web_html = None
            if not preview_already_current and auto_preview:
                pdf_base64, web_html = await state.send_active_preview(
                    merged_doc,
                    respect_auto_preview=False,
                    preview_mode=preview_mode,
                )

            # Synchronisiere alle Co-Autoren (und bei erfolgtem DB-Merge auch den Sender selbst)
            # Wichtig: Co-Autoren benötigen ungefilterte Assets (assets_map=None), nicht die Sender-gefilterte Map!
            await broadcast_article_sync(
                article_id=merged_doc.id,
                doc=merged_doc,
                sender_session_id=state.session_id,
                author_name=user_label,
                include_sender=bool(save_info.get("merged", False)),
                assets_map=None,
                publish_sync=pub_sync,
            )
            # Aktualisiere auch die Live-Vorschau bei allen Co-Autoren im selben Artikel
            await broadcast_preview_to_coauthors(
                state.session_id,
                merged_doc,
                pre_rendered_pdf_base64=pdf_base64,
                pre_rendered_html=web_html,
            )
        except Exception as exc:
            logger.exception("Fehler beim Speichern des Artikels")
            state.notify(f"Speicherfehler: {exc}", type="error")
