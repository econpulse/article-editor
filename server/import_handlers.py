"""
LUKB Investment Office — Dokumentenimport-Handler (.docx / .txt / .pdf).
Ermöglicht das Hochladen einer Word-, Plain-Text- oder PDF-Datei über das Workflow-Menü
und legt daraus ein neues Dokument im zweispaltigen Standard-Template an.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from shiny import Inputs, Outputs, Session, reactive, ui

from database.connection import get_db_session
from database.models import AssetModel
from database.repository import save_article, save_asset
from server.collab import broadcast_article_list_to_all
from server.state import SessionState, guard_async_effect, is_state_active_authenticated
from services.document_importer import DEFAULT_IMPORT_TEMPLATE_ID, import_document_bytes

logger = logging.getLogger("lukb_cms.import_handlers")

_MAX_IMPORT_FILE_BYTES = 30 * 1024 * 1024  # 30 MB Gesamtlimit für .docx / .txt


def register_import_handlers(
    input: Inputs,
    output: Outputs,
    session: Session,
    state: SessionState,
) -> None:
    """Registriert den Workflow-Dialog und die Verarbeitung für den DOCX/TXT-Import."""

    @reactive.effect
    @reactive.event(input.lukb_open_import_modal)
    @guard_async_effect(logger, "Import-Dialog öffnen", state)
    async def _on_open_import_modal() -> None:
        if not await is_state_active_authenticated(state):
            ui.notification_show("Nicht authentifiziert: Bitte melden Sie sich an.", type="warning", duration=5)
            return

        ui.modal_show(
            ui.modal(
                ui.div(
                    ui.p(
                        "Wählen Sie eine Word-Datei (.docx) oder eine Plain-Text-Datei (.txt). "
                        "Es wird automatisch ein neues Dokument im zweispaltigen Standard-Layout angelegt.",
                        style="font-size: 0.9rem; color: #334155; margin-bottom: 12px;",
                    ),
                    ui.p(
                        "Erkannt werden Überschriften, Absätze/Listen, eingebettete Grafiken (PNG/JPG/SVG/GIF/WebP) "
                        "sowie Tabellen. Nicht erkannte Elemente und fehlende Header-Felder können anschliessend im "
                        "Editor ergänzt werden.",
                        style="font-size: 0.82rem; color: #64748b; margin-bottom: 14px;",
                    ),
                    ui.input_file(
                        "lukb_import_file",
                        "Datei auswählen (.docx oder .txt)",
                        accept=[".docx", ".txt"],
                        multiple=False,
                        button_label="Datei wählen...",
                        placeholder="Keine Datei ausgewählt",
                        width="100%",
                    ),
                ),
                title="📥 Dokument importieren (.docx / .txt)",
                easy_close=True,
                footer=ui.div(
                    ui.modal_button("Abbrechen", class_="btn-lukb btn-lukb-ghost"),
                    ui.input_action_button(
                        "btn_confirm_import_doc",
                        "Importieren & öffnen",
                        class_="btn-lukb btn-lukb-primary",
                    ),
                    style="display:flex; gap:8px; justify-content:flex-end; width:100%;",
                ),
            )
        )

    async def _execute_document_import(file_infos: object, allowed_exts: tuple[str, ...], empty_msg: str) -> None:
        if not file_infos or not isinstance(file_infos, list):
            ui.notification_show(empty_msg, type="warning", duration=4)
            return

        info = file_infos[0]
        orig_name = str(info.get("name") or "import")
        datapath = str(info.get("datapath") or "")
        ext = Path(orig_name).suffix.lower()

        if ext not in allowed_exts:
            allowed_label = ", ".join(allowed_exts)
            ui.notification_show(
                f"Nicht unterstütztes Format '{ext or 'unbekannt'}'. Erlaubt: {allowed_label}.",
                type="warning",
                duration=5,
            )
            return

        if not datapath or not Path(datapath).exists():
            ui.notification_show("Die hochgeladene Datei konnte nicht gelesen werden.", type="error", duration=5)
            return

        file_size = await asyncio.to_thread(lambda: Path(datapath).stat().st_size)
        if file_size <= 0:
            ui.notification_show("Die ausgewählte Datei ist leer.", type="warning", duration=4)
            return
        if file_size > _MAX_IMPORT_FILE_BYTES:
            ui.notification_show("Die Datei überschreitet das Maximum von 30 MB.", type="warning", duration=5)
            return

        raw_bytes = await asyncio.to_thread(Path(datapath).read_bytes)
        if not raw_bytes:
            ui.notification_show("Die ausgewählte Datei ist leer.", type="warning", duration=4)
            return
        if len(raw_bytes) > _MAX_IMPORT_FILE_BYTES:
            ui.notification_show("Die Datei überschreitet das Maximum von 30 MB.", type="warning", duration=5)
            return

        def _run_import():
            created_asset_ids: list[str] = []

            def _tracked_asset_saver(fname, mime, blob, aid):
                new_aid = save_asset(
                    filename=fname,
                    mime_type=mime,
                    data=blob,
                    article_id=aid,
                )
                if new_aid:
                    created_asset_ids.append(new_aid)
                return new_aid

            try:
                res = import_document_bytes(
                    data=raw_bytes,
                    filename=orig_name,
                    template_id=DEFAULT_IMPORT_TEMPLATE_ID,
                    asset_saver=_tracked_asset_saver,
                )
                save_article(
                    res.document,
                    user=state.current_user,
                    create_revision=True,
                    revision_note=f"Dokumentenimport ({orig_name})",
                )
                return res
            except Exception:
                if created_asset_ids:
                    try:
                        with get_db_session() as cleanup_sess:
                            for cid in created_asset_ids:
                                obj = cleanup_sess.get(AssetModel, cid)
                                if obj is not None:
                                    cleanup_sess.delete(obj)
                    except Exception:
                        logger.warning("Cleanup verwaister Import-Assets fehlgeschlagen.")
                raise

        try:
            result = await asyncio.to_thread(_run_import)
        except ValueError as exc:
            ui.notification_show(str(exc), type="warning", duration=6)
            return
        except Exception as exc:
            logger.exception("Fehler beim Dokumentenimport (%s)", orig_name)
            ui.notification_show(f"Import fehlgeschlagen: {exc}", type="error", duration=6)
            return

        ui.modal_remove()
        await state.load_and_broadcast_article(result.document.id)
        await broadcast_article_list_to_all(exclude_session_id=state.session_id)

        s = result.stats
        summary = (
            f"Import abgeschlossen: {s['headings']} Überschriften, "
            f"{s['paragraphs']} Textblöcke, {s['figures']} Grafiken, {s['tables']} Tabellen."
        )
        ui.notification_show(summary, type="message", duration=6)

        if result.warnings:
            warn_text = " ".join(result.warnings[:3])
            if len(result.warnings) > 3:
                warn_text += f" (+{len(result.warnings) - 3} weitere Hinweise)"
            ui.notification_show(warn_text, type="warning", duration=8)

    @reactive.effect
    @reactive.event(input.btn_confirm_import_doc)
    @guard_async_effect(logger, "Dokumentenimport ausführen", state)
    async def _on_confirm_import_doc() -> None:
        if not await is_state_active_authenticated(state):
            ui.notification_show("Nicht authentifiziert: Bitte melden Sie sich an.", type="warning", duration=5)
            return

        await _execute_document_import(
            input.lukb_import_file(),
            (".docx", ".txt"),
            "Bitte wählen Sie zuerst eine .docx- oder .txt-Datei aus.",
        )

    @reactive.effect
    @reactive.event(input.lukb_open_pdf_import_modal)
    @guard_async_effect(logger, "PDF-Import-Dialog öffnen", state)
    async def _on_open_pdf_import_modal() -> None:
        if not await is_state_active_authenticated(state):
            ui.notification_show("Nicht authentifiziert: Bitte melden Sie sich an.", type="warning", duration=5)
            return

        ui.modal_show(
            ui.modal(
                ui.div(
                    ui.p(
                        "Wählen Sie eine PDF-Datei (.pdf) mit Textebene. "
                        "Der Text wird automatisch spaltenweise eingelesen, Zahlenfilter sind aktiv, "
                        "und es wird ein neues Dokument im zweispaltigen Standard-Layout angelegt.",
                        style="font-size: 0.9rem; color: #334155; margin-bottom: 12px;",
                    ),
                    ui.p(
                        "Erkannt werden Überschriften, Absätze, Aufzählungen sowie umrahmte/farbige Textfelder. "
                        "Bilder, Tabellen und gescannte PDFs ohne Textebene werden nicht extrahiert.",
                        style="font-size: 0.82rem; color: #64748b; margin-bottom: 14px;",
                    ),
                    ui.input_file(
                        "lukb_import_pdf_file",
                        "PDF-Datei auswählen (.pdf)",
                        accept=[".pdf"],
                        multiple=False,
                        button_label="PDF wählen...",
                        placeholder="Keine PDF-Datei ausgewählt",
                        width="100%",
                    ),
                ),
                title="📄 PDF importieren",
                easy_close=True,
                footer=ui.div(
                    ui.modal_button("Abbrechen", class_="btn-lukb btn-lukb-ghost"),
                    ui.input_action_button(
                        "btn_confirm_import_pdf",
                        "PDF importieren & öffnen",
                        class_="btn-lukb btn-lukb-primary",
                    ),
                    style="display:flex; gap:8px; justify-content:flex-end; width:100%;",
                ),
            )
        )

    @reactive.effect
    @reactive.event(input.btn_confirm_import_pdf)
    @guard_async_effect(logger, "PDF-Import ausführen", state)
    async def _on_confirm_import_pdf() -> None:
        if not await is_state_active_authenticated(state):
            ui.notification_show("Nicht authentifiziert: Bitte melden Sie sich an.", type="warning", duration=5)
            return

        await _execute_document_import(
            input.lukb_import_pdf_file(),
            (".pdf",),
            "Bitte wählen Sie zuerst eine .pdf-Datei aus.",
        )
