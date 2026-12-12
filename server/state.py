"""
LUKB Investment Office — Session State & Dispatcher.
Kapselt den reaktiven Session-Zustand und WebSocket-Meldungen an das Frontend.
"""

from __future__ import annotations

import asyncio
import functools
import html
import logging
from typing import Any, Callable
from shiny import Inputs, Session, reactive, ui

from config import LOCAL_DEV_USER, is_connect_environment, is_technical_session_user, normalize_user_id
from database.permissions import (
    ARTICLE_ROLE_CAPABILITIES,
    check_article_permission,
    get_user_article_role,
    has_multiple_collaborators,
    is_user_active,
)
from database.suggestions_repo import get_own_open_suggestion_doc, list_article_suggestions_for_user
from database.repository import (
    get_article,
    get_first_article_id,
    get_published_sync_status,
    list_articles,
    list_available_tickers,
)
from schemas.article import ArticleDocument
from server.collab import (
    broadcast_global_presence,
    broadcast_presence,
    cleanup_peer,
    collect_article_assets_map,
    filter_presence_by_allowed_articles,
    get_active_articles_presence,
    get_peer_color,
    get_peer_preview_mode,
    is_peer_auto_preview,
    register_peer,
    set_peer_article,
    set_peer_edit_mode,
)
from services.renderer import render_preview_pdf_base64, render_web_html

logger = logging.getLogger("lukb_cms.state")

# Prozessweite Begrenzung gleichzeitiger Renderaufträge (lazy pro Event-Loop)
_RENDER_SEMAPHORES: dict[int, asyncio.Semaphore] = {}
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _get_render_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    key = id(loop)
    sem = _RENDER_SEMAPHORES.get(key)
    if sem is None:
        sem = asyncio.Semaphore(2)
        _RENDER_SEMAPHORES[key] = sem
    return sem


class SessionState:
    """Repräsentiert den reaktiven Zustand einer einzelnen Benutzer-Sitzung."""

    def __init__(self, session: Session, input_ref: Inputs):
        self.session = session
        self.input = input_ref
        self.session_id = getattr(session, "id", f"sess_{id(session)}")
        self.peer_color = get_peer_color(self.session_id)
        self.current_article_id: reactive.Value[str] = reactive.Value("")
        self.current_doc: reactive.Value[ArticleDocument | None] = reactive.Value(None)
        self._active_article_id_plain: str = ""
        self._revoked_article_ids: set[str] = set()
        self._load_seq: int = 0
        self._session_closed: bool = False
        self._preview_running: bool = False
        self._preview_pending_job: dict[str, Any] | None = None
        self._preview_job_seq: int = 0
        self._preview_worker_task: asyncio.Task | None = None

        # Peer in Registry anmelden
        register_peer(
            session_id=self.session_id,
            session=session,
            user=self.current_user,
            color=self.peer_color,
            sync_doc_cb=self._update_local_doc_from_peer,
            revoke_cb=self._revoke_article_from_session,
        )

        session.on_ended(self._on_session_ended)

    @property
    def current_user(self) -> str:
        """Gibt den auf Posit Connect authentifizierten Benutzer oder im lokalen Dev-Modus `LOCAL_DEV_USER` zurück."""
        user_name = getattr(self.session, "user", None)
        if user_name:
            return str(user_name)
        if not is_connect_environment():
            return LOCAL_DEV_USER
        return f"Analyst ({self.session_id[:4]})"

    @property
    def current_user_id(self) -> str:
        """Normalisierte Benutzerkennung (lowercase)."""
        return normalize_user_id(self.current_user)

    @property
    def is_authenticated(self) -> bool:
        """True nur bei einer echten, nicht-technischen Benutzeridentität."""
        return not is_technical_session_user(self.current_user)

    def is_active_authenticated(self) -> bool:
        """True nur wenn authentifiziert UND Konto aktiv in io_user_roles."""
        return self.is_authenticated and is_user_active(self.current_user_id)

    def can_access_article(
        self,
        article_id: str,
        action: str = "read",
        *,
        allow_admin_override: bool = False,
    ) -> bool:
        """Zentrale Berechtigungsprüfung für diese Session."""
        return check_article_permission(
            article_id,
            self.current_user_id,
            action,
            allow_admin_override=allow_admin_override,
        )

    def _revoke_article_from_session(self, revoked_article_id: str) -> None:
        self._load_seq += 1
        self._preview_pending_job = None
        if self._preview_worker_task is not None and not self._preview_worker_task.done():
            try:
                self._preview_worker_task.cancel()
            except Exception:
                pass
        if revoked_article_id:
            self._revoked_article_ids.add(revoked_article_id)
        if self._active_article_id_plain == revoked_article_id:
            self._active_article_id_plain = ""
            self.current_article_id.set("")
            self.current_doc.set(None)

    def _update_local_doc_from_peer(self, new_doc: ArticleDocument) -> None:
        self.current_doc.set(new_doc)

    def _on_session_ended(self) -> None:
        self._session_closed = True
        self._preview_pending_job = None
        if self._preview_worker_task is not None and not self._preview_worker_task.done():
            try:
                self._preview_worker_task.cancel()
            except Exception:
                pass
        from server.collab import remove_peer_sync

        prev_aid = remove_peer_sync(self.session_id)
        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(cleanup_peer(self.session_id, prev_article_id=prev_aid))
            _BACKGROUND_TASKS.add(task)
            task.add_done_callback(_BACKGROUND_TASKS.discard)
        except Exception:
            pass

    async def safe_send(
        self,
        msg_type: str,
        payload: dict[str, Any],
        *,
        timeout: float = 5.0,
    ) -> bool:
        """Sendet eine Custom-Message sicher mit Timeout und Session-State-Prüfung."""
        if self._session_closed or self.session is None:
            return False
        try:
            await asyncio.wait_for(
                self.session.send_custom_message(msg_type, payload),
                timeout=timeout,
            )
            return True
        except asyncio.TimeoutError:
            logger.warning("Timeout beim Senden von %s an Session %s", msg_type, self.session_id)
            return False
        except Exception as exc:
            logger.debug("Senden von %s an Session %s fehlgeschlagen: %s", msg_type, self.session_id, exc)
            return False

    def notify(
        self,
        message: str,
        *,
        type: str = "message",
        duration: int | float | None = 4,
    ) -> None:
        """Zeigt eine Shiny-Benachrichtigung an, ohne bei geschlossener Session abzustürzen."""
        if self._session_closed:
            return
        try:
            ui.notification_show(message, type=type, duration=duration)
        except Exception as exc:
            logger.debug("Notification fehlgeschlagen (%s): %s", self.session_id, exc)

    def sync_active_article_id(self, article_id: str) -> None:
        """Synchronisiert Plain-Cache und reaktiven Zustand der aktiven Artikel-ID."""
        self._active_article_id_plain = article_id
        self.current_article_id.set(article_id)

    async def send_article_list(self, active_id: str, include_all: bool = True) -> None:
        """Sendet die gefilterte Liste aller Artikel an die Sidebar und das Modal."""
        search_q = ""
        status_f = "all"
        try:
            search_q = self.input.sidebar_search_query() or ""
        except Exception:
            pass
        try:
            status_f = self.input.sidebar_status_val() or "all"
        except Exception:
            pass

        uid = self.current_user_id

        def _fetch_lists():
            filtered = list_articles(search_query=search_q, status_filter=status_f, user_id=uid)
            if not search_q.strip() and status_f == "all":
                all_res = filtered
            elif include_all:
                all_res = list_articles(search_query="", status_filter="all", user_id=uid)
            else:
                all_res = None
            return filtered, all_res

        items, all_items = await asyncio.to_thread(_fetch_lists)
        allowed_ids = {it["id"] for it in (all_items if all_items is not None else items) if it.get("id")}
        filtered_presence = filter_presence_by_allowed_articles(get_active_articles_presence(), allowed_ids)
        await self.safe_send(
            "lukb_update_article_list",
            {
                "articles": items,
                "all_articles": all_items,
                "active_id": active_id,
                "self_session_id": self.session_id,
                "active_peers_by_article": filtered_presence,
                "sidebar_search_active": bool(search_q.strip()),
                "sidebar_status_filter": status_f,
            },
        )

    async def send_preview(
        self,
        doc: ArticleDocument | None = None,
        include_typst: bool = True,
        include_web: bool = False,
        *,
        client_edit_seq: int | None = None,
        preview_mode: str | None = None,
    ) -> tuple[str | None, str | None]:
        """Rendert die PDF- (PDF.js) und/oder HTML-Vorschau unter Prozess-Semaphore, verwirft überholte Ergebnisse."""
        if doc is None:
            doc = self.current_doc.get()
        if doc is None:
            return None, None

        target_article_id = doc.id
        resolved_mode = (preview_mode or ("pdf" if include_typst else "web")).strip().lower()

        pdf_base64: str | None = None
        preview_error: str | None = None
        web_html: str | None = None

        async with _get_render_semaphore():
            if include_typst:
                try:
                    pdf_base64 = await asyncio.to_thread(render_preview_pdf_base64, doc)
                except Exception as exc:
                    logger.exception("Typst Preview-Fehler")
                    preview_error = f"Typst Vorschau-Hinweis: {str(exc)[:180]}"

            if include_web:
                try:
                    web_html = await asyncio.to_thread(render_web_html, doc)
                except Exception as exc:
                    logger.exception("Web HTML Preview-Fehler")
                    web_html = f"<pre>Fehler beim HTML-Rendering: {html.escape(str(exc))}</pre>"

        # Überholte oder entzogene Ergebnisse verwerfen
        active_aid = self._active_article_id_plain
        if (
            self._session_closed
            or target_article_id in self._revoked_article_ids
            or (active_aid and active_aid != target_article_id)
        ):
            return None, None

        await self.safe_send(
            "lukb_update_preview",
            {
                "article_id": target_article_id,
                "preview_mode": resolved_mode,
                "client_edit_seq": client_edit_seq,
                "pdf_base64": pdf_base64,
                "web_html": web_html,
                "typst_skipped": not include_typst,
                "web_skipped": not include_web,
                "error": preview_error,
            },
            timeout=10.0,
        )
        return pdf_base64, web_html

    async def _run_preview_worker(self) -> None:
        """Arbeitet pro Session höchstens 1 laufenden und 1 wartenden ('latest wins') Vorschauauftrag ab."""
        try:
            while not self._session_closed and self._preview_pending_job is not None:
                job = self._preview_pending_job
                self._preview_pending_job = None
                doc = job["doc"]
                mode = job["mode"]
                client_edit_seq = job.get("client_edit_seq")

                # Überholten oder entzogenen Auftrag überspringen, bevor Typst gestartet wird
                active_aid = self._active_article_id_plain
                if doc.id in self._revoked_article_ids or (active_aid and active_aid != doc.id):
                    continue

                await self.send_preview(
                    doc,
                    include_typst=(mode == "pdf"),
                    include_web=(mode == "web"),
                    client_edit_seq=client_edit_seq,
                    preview_mode=mode,
                )
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.exception("Unerwarteter Fehler im Preview-Worker (%s): %s", self.session_id, exc)
        finally:
            self._preview_running = False

    def enqueue_preview(
        self,
        doc: ArticleDocument | None = None,
        *,
        preview_mode: str | None = None,
        client_edit_seq: int | None = None,
    ) -> int:
        """
        Reiht einen Vorschauauftrag ein (Max 1 laufend + Max 1 wartend, jeweils jüngste Fassung).
        Gibt die zugewiesene Job-Sequenznummer zurück.
        """
        if self._session_closed:
            return 0
        target_doc = doc or self.current_doc.get()
        if target_doc is None:
            return 0
        mode = (preview_mode or get_peer_preview_mode(self.session_id, default="pdf")).strip().lower()
        self._preview_job_seq += 1
        seq = self._preview_job_seq
        self._preview_pending_job = {
            "job_seq": seq,
            "doc": target_doc,
            "mode": mode,
            "client_edit_seq": client_edit_seq,
        }
        if not self._preview_running:
            self._preview_running = True
            try:
                loop = asyncio.get_running_loop()
                self._preview_worker_task = loop.create_task(self._run_preview_worker())
            except RuntimeError:
                self._preview_running = False
        return seq

    async def send_active_preview(
        self,
        doc: ArticleDocument | None = None,
        *,
        respect_auto_preview: bool = True,
        preview_mode: str | None = None,
        client_edit_seq: int | None = None,
    ) -> tuple[str | None, str | None]:
        """Sendet die Vorschau entsprechend dem aktiven Preview-Modus und Auto-Preview-Status der Session."""
        target_doc = doc or self.current_doc.get()
        if target_doc is None:
            return None, None
        mode = (preview_mode or get_peer_preview_mode(self.session_id, default="pdf")).strip().lower()
        if respect_auto_preview and not is_peer_auto_preview(self.session_id, default=True):
            if mode == "pdf":
                await self.safe_send(
                    "lukb_update_preview",
                    {
                        "article_id": target_doc.id,
                        "preview_mode": mode,
                        "client_edit_seq": client_edit_seq,
                        "pdf_base64": None,
                        "web_html": None,
                        "typst_skipped": True,
                        "web_skipped": True,
                    },
                )
                return None, None
        return await self.send_preview(
            target_doc,
            include_typst=(mode == "pdf"),
            include_web=(mode == "web"),
            client_edit_seq=client_edit_seq,
            preview_mode=mode,
        )

    async def load_and_broadcast_article(self, article_id: str) -> None:
        """Lädt einen berechtigten Artikel, setzt den Session-Zustand und informiert Co-Autoren."""
        self._load_seq += 1
        self._preview_pending_job = None
        if self._preview_worker_task is not None and not self._preview_worker_task.done():
            try:
                self._preview_worker_task.cancel()
            except Exception:
                pass
        req_seq = self._load_seq
        uid = self.current_user_id

        if article_id:
            has_access = await asyncio.to_thread(check_article_permission, article_id, uid, "read")
            if self._session_closed or req_seq != self._load_seq:
                return
            if not has_access:
                self.notify(
                    "Kein Zugriff auf diesen Artikel.",
                    type="warning",
                    duration=5,
                )
                return

        def _load_doc_and_assets():
            loaded_doc = get_article(article_id) if article_id else None
            if loaded_doc is None:
                first_id = get_first_article_id(user_id=uid)
                if first_id:
                    loaded_doc = get_article(first_id)
            if loaded_doc is None:
                return None, {}, [], None, "viewer", [], [], False, None
            a_map = collect_article_assets_map(loaded_doc)
            tickers = list_available_tickers(limit=25)
            pub_sync = get_published_sync_status(loaded_doc.id)
            role = get_user_article_role(loaded_doc.id, uid) or "viewer"
            caps_set = ARTICLE_ROLE_CAPABILITIES.get(role, frozenset({"read"}))
            suggestions_list = list_article_suggestions_for_user(loaded_doc.id, uid, loaded_doc)
            has_collaborators = has_multiple_collaborators(loaded_doc.id)
            own_sug_raw = get_own_open_suggestion_doc(loaded_doc.id, uid) if "suggest" in caps_set else None
            own_sug_payload = None
            if own_sug_raw is not None:
                own_sug_payload = {
                    "id": own_sug_raw["id"],
                    "comment": own_sug_raw["comment"],
                    "base_article": own_sug_raw["base_doc"].model_dump(),
                    "proposed_article": own_sug_raw["proposed_doc"].model_dump(),
                }
            return loaded_doc, a_map, tickers, pub_sync, role, sorted(caps_set), suggestions_list, has_collaborators, own_sug_payload

        (
            doc,
            assets_map,
            available_tickers,
            publish_sync,
            article_role,
            role_caps,
            suggestions_list,
            has_collaborators,
            own_open_suggestion,
        ) = await asyncio.to_thread(_load_doc_and_assets)
        if self._session_closed or req_seq != self._load_seq:
            return
        if doc is None:
            set_peer_article(self.session_id, "")
            self.sync_active_article_id("")
            self.current_doc.set(None)
            await self.send_article_list("")
            await self.safe_send(
                "lukb_no_article_access",
                {
                    "authenticated": self.is_authenticated,
                    "user": self.current_user,
                },
            )
            return

        self._revoked_article_ids.discard(doc.id)
        prev_article_id = set_peer_article(self.session_id, doc.id)
        set_peer_edit_mode(self.session_id, "suggest" if article_role == "reviewer" else "direct")
        self.sync_active_article_id(doc.id)
        self.current_doc.set(doc)

        await self.safe_send(
            "lukb_load_article",
            {
                "article": doc.model_dump(),
                "assets": assets_map,
                "available_tickers": available_tickers,
                "self_session_id": self.session_id,
                "publish_sync": publish_sync,
                "article_role": article_role,
                "capabilities": {
                    "can_edit": "edit" in role_caps,
                    "can_suggest": "suggest" in role_caps,
                    "can_review": "review" in role_caps,
                },
                "suggestions": suggestions_list,
                "has_collaborators": has_collaborators,
                "own_open_suggestion": own_open_suggestion,
            },
        )
        await self.send_article_list(doc.id)
        await self.send_active_preview(doc, respect_auto_preview=True)
        if prev_article_id and prev_article_id != doc.id:
            await broadcast_presence(prev_article_id)
        await broadcast_presence(doc.id)
        await broadcast_global_presence()


async def safe_session_send(
    state: Any,
    session: Any,
    msg_type: str,
    payload: dict[str, Any],
    *,
    timeout: float = 5.0,
) -> bool:
    """Sendet eine Custom-Message sicher über `state.safe_send` oder direkt über `session` (kompatibel mit Test-Fakes)."""
    if state is not None and hasattr(state, "safe_send"):
        return await state.safe_send(msg_type, payload, timeout=timeout)
    if session is None:
        return False
    try:
        await asyncio.wait_for(session.send_custom_message(msg_type, payload), timeout=timeout)
        return True
    except Exception as exc:
        logger.debug("Senden von %s fehlgeschlagen: %s", msg_type, exc)
        return False


async def is_state_active_authenticated(state: Any) -> bool:
    """Prüft aktiv & authentifiziert auch auf Test-FakeStates sicher ohne AttributeError."""
    if state is None:
        return False
    fn = getattr(state, "is_active_authenticated", None)
    if callable(fn):
        return bool(await asyncio.to_thread(fn))
    return bool(getattr(state, "is_authenticated", False))


def safe_notify(
    state: Any,
    message: str,
    *,
    type: str = "message",
    duration: int | float | None = 4,
) -> None:
    """Zeigt eine Benachrichtigung sicher über `state.notify` oder `ui.notification_show` an."""
    if state is not None and hasattr(state, "notify"):
        state.notify(message, type=type, duration=duration)
        return
    try:
        ui.notification_show(message, type=type, duration=duration)
    except Exception:
        pass


def guard_async_effect(
    logger_inst: logging.Logger,
    label: str,
    state: SessionState | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Verhindert, dass unbehandelte Exceptions in `@reactive.effect` die gesamte Shiny-Session beenden."""

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger_inst.exception("Unbehandelter Fehler in %s: %s", label, exc)
                safe_notify(state, f"Fehler ({label}): {exc}", type="error", duration=6)
                return None

        return wrapper

    return decorator


def guard_async_ui(
    logger_inst: logging.Logger,
    label: str,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Verhindert, dass Fehler in `@render.ui` die Shiny-Session schliessen."""

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> ui.Tag:
            try:
                return await fn(*args, **kwargs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger_inst.exception("UI-Render-Fehler in %s: %s", label, exc)
                return ui.div(
                    f"Ansicht konnte nicht geladen werden ({label}).",
                    style="padding:8px 10px;border:1px solid #FCA5A5;background:#FEF2F2;color:#991B1B;border-radius:6px;font-size:12px;",
                )

        return wrapper

    return decorator
