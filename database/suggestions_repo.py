"""
database/suggestions_repo.py
============================
Persistenz-, Sichtbarkeits- und Entscheidungslogik für Änderungsvorschläge
(Vorschlagsmodus für Reviewer & Co-Editoren).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc, select, update

from config import normalize_user_id
from database.connection import get_db_session
from database.models import ArticleModel, ArticleRevisionModel, ArticleSuggestionModel
from database.permissions import check_article_permission, record_audit_log
from database.repository import (
    ConcurrentModificationError,
    _row_to_document,
    compute_article_content_hash,
)
from schemas.article import ArticleDocument
from services.suggestion_diff import (
    SuggestionConflictError,
    apply_suggestion_item,
    build_preview_doc_with_suggestion,
    compute_suggestion_diff,
)

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _load_decisions(raw_json: str | None) -> dict[str, Any]:
    if not raw_json:
        return {}
    try:
        parsed = json.loads(raw_json)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _serialize_suggestion_row(
    row: ArticleSuggestionModel,
    current_doc: ArticleDocument,
    viewer_user_id: str,
) -> dict[str, Any]:
    base_doc = ArticleDocument.model_validate_json(row.base_snapshot_json)
    proposed_doc = ArticleDocument.model_validate_json(row.proposed_snapshot_json)
    decisions = _load_decisions(row.decisions_json)
    diff = compute_suggestion_diff(base_doc, proposed_doc, current_doc, decisions=decisions)
    norm_viewer = normalize_user_id(viewer_user_id)
    return {
        "id": int(row.id),
        "article_id": row.article_id,
        "author_user": row.author_user,
        "author_display_name": row.author_display_name or row.author_user,
        "base_version": int(row.base_version or 1),
        "comment": row.comment or "",
        "status": row.status,
        "is_own": bool(norm_viewer and row.author_user == norm_viewer),
        "created_at": row.created_at.strftime("%d.%m.%Y %H:%M") if row.created_at else "",
        "updated_at": row.updated_at.strftime("%d.%m.%Y %H:%M") if row.updated_at else "",
        "open_count": diff["open_count"],
        "conflict_count": diff["conflict_count"],
        "items": diff["items"],
        "decisions": decisions,
    }


def save_article_suggestion(
    article_id: str,
    author_user_id: str,
    author_display_name: str,
    base_doc: ArticleDocument,
    proposed_doc: ArticleDocument,
    comment: str = "",
) -> dict[str, Any]:
    """
    Speichert oder aktualisiert den offenen Änderungsvorschlag eines Benutzers für einen Artikel.
    Der Hauptentwurf in `io_articles` bleibt dabei unberührt.
    """
    uid = normalize_user_id(author_user_id)
    if not article_id or not uid:
        raise ValueError("Artikel-ID und Benutzerkennung sind erforderlich.")
    if not check_article_permission(article_id, uid, "suggest"):
        raise PermissionError("Keine Berechtigung zum Erstellen von Änderungsvorschlägen.")

    base_copy = base_doc.model_copy(deep=True)
    base_copy.id = article_id
    prop_copy = proposed_doc.model_copy(deep=True)
    prop_copy.id = article_id

    clean_comment = str(comment or "").strip()[:500]
    now = _utc_now()

    with get_db_session() as session:
        art_row = session.get(ArticleModel, article_id)
        if not art_row:
            raise ValueError(f"Artikel '{article_id}' existiert nicht.")
        current_doc = _row_to_document(art_row)

        existing = session.scalars(
            select(ArticleSuggestionModel)
            .where(
                ArticleSuggestionModel.article_id == article_id,
                ArticleSuggestionModel.author_user == uid,
                ArticleSuggestionModel.status.in_(["open", "partially_resolved"]),
            )
            .order_by(desc(ArticleSuggestionModel.updated_at))
        ).first()

        if existing is not None:
            old_prop = ArticleDocument.model_validate_json(existing.proposed_snapshot_json)
            decisions = _load_decisions(existing.decisions_json)
            # Wenn ein bereits entschiedener Block/Metafeld vom Autor erneut geändert wurde, Entscheidung zurücksetzen
            if decisions:
                old_d = old_prop.model_dump()
                new_d = prop_copy.model_dump()
                if old_d["template_id"] != new_d["template_id"]:
                    decisions.pop("template_id", None)
                for k, v in new_d["metadata"].items():
                    if old_d["metadata"].get(k) != v:
                        decisions.pop(f"meta:{k}", None)
                old_by_id = {b["id"]: b for b in old_d.get("blocks", []) if isinstance(b, dict) and b.get("id")}
                new_by_id = {b["id"]: b for b in new_d.get("blocks", []) if isinstance(b, dict) and b.get("id")}
                for bid in set(old_by_id.keys()) | set(new_by_id.keys()):
                    if old_by_id.get(bid) != new_by_id.get(bid):
                        decisions.pop(f"block:{bid}", None)
                if [b.get("id") for b in old_d.get("blocks", [])] != [b.get("id") for b in new_d.get("blocks", [])]:
                    decisions.pop("order", None)

            existing.proposed_snapshot_json = prop_copy.model_dump_json()
            existing.author_display_name = author_display_name or uid
            if clean_comment:
                existing.comment = clean_comment
            existing.decisions_json = json.dumps(decisions, ensure_ascii=False)
            existing.updated_at = now
            row = existing
        else:
            row = ArticleSuggestionModel(
                article_id=article_id,
                author_user=uid,
                author_display_name=author_display_name or uid,
                base_version=int(getattr(base_copy, "version", 1) or 1),
                base_snapshot_json=base_copy.model_dump_json(),
                proposed_snapshot_json=prop_copy.model_dump_json(),
                comment=clean_comment,
                status="open",
                decisions_json="{}",
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()

        record_audit_log(
            session,
            actor_user=uid,
            action="suggestion_saved",
            article_id=article_id,
            details={"suggestion_id": row.id},
        )
        session.flush()
        return _serialize_suggestion_row(row, current_doc, uid)


def list_article_suggestions_for_user(
    article_id: str,
    viewer_user_id: str,
    current_doc: ArticleDocument | None = None,
) -> list[dict[str, Any]]:
    """
    Liefert offene Änderungsvorschläge gemäss Sichtbarkeitsregel:
    - Owner & Editoren sehen alle offenen Vorschläge des Artikels.
    - Reviewer sehen ausschliesslich ihre eigenen offenen Vorschläge.
    - Viewer sehen keine Vorschläge.
    """
    uid = normalize_user_id(viewer_user_id)
    if not article_id or not uid:
        return []
    can_edit = check_article_permission(article_id, uid, "edit")
    can_suggest = check_article_permission(article_id, uid, "suggest")
    if not can_edit and not can_suggest:
        return []

    with get_db_session() as session:
        doc = current_doc
        if doc is None:
            art_row = session.get(ArticleModel, article_id)
            if not art_row:
                return []
            doc = _row_to_document(art_row)

        stmt = select(ArticleSuggestionModel).where(
            ArticleSuggestionModel.article_id == article_id,
            ArticleSuggestionModel.status.in_(["open", "partially_resolved"]),
        )
        if not can_edit:
            stmt = stmt.where(ArticleSuggestionModel.author_user == uid)
        stmt = stmt.order_by(desc(ArticleSuggestionModel.updated_at))

        rows = session.scalars(stmt).all()
        return [_serialize_suggestion_row(r, doc, uid) for r in rows]


def get_own_open_suggestion_doc(article_id: str, user_id: str) -> dict[str, Any] | None:
    """Lädt den eigenen offenen Vorschlags-Entwurf eines Benutzers (falls vorhanden)."""
    uid = normalize_user_id(user_id)
    if not article_id or not uid or not check_article_permission(article_id, uid, "read"):
        return None
    with get_db_session() as session:
        row = session.scalars(
            select(ArticleSuggestionModel)
            .where(
                ArticleSuggestionModel.article_id == article_id,
                ArticleSuggestionModel.author_user == uid,
                ArticleSuggestionModel.status.in_(["open", "partially_resolved"]),
            )
            .order_by(desc(ArticleSuggestionModel.updated_at))
        ).first()
        if not row:
            return None
        return {
            "id": int(row.id),
            "comment": row.comment or "",
            "base_doc": ArticleDocument.model_validate_json(row.base_snapshot_json),
            "proposed_doc": ArticleDocument.model_validate_json(row.proposed_snapshot_json),
        }


def withdraw_article_suggestion(article_id: str, suggestion_id: int, actor_user_id: str) -> bool:
    """Zieht einen eigenen (oder als Owner/Editor einen fremden) offenen Vorschlag zurück."""
    uid = normalize_user_id(actor_user_id)
    if not article_id or not suggestion_id or not uid:
        return False
    if not check_article_permission(article_id, uid, "read"):
        raise PermissionError("Keine Berechtigung für diesen Artikel.")
    with get_db_session() as session:
        row = session.get(ArticleSuggestionModel, int(suggestion_id))
        if not row or row.article_id != article_id:
            return False
        if row.status not in ("open", "partially_resolved"):
            return False
        is_owner_or_editor = check_article_permission(article_id, uid, "edit")
        if row.author_user != uid and not is_owner_or_editor:
            raise PermissionError("Nur der Ersteller oder ein Editor/Owner darf diesen Vorschlag zurückziehen.")
        now = _utc_now()
        row.status = "withdrawn"
        row.resolved_at = now
        row.resolved_by = uid
        record_audit_log(
            session,
            actor_user=uid,
            action="suggestion_withdrawn",
            article_id=article_id,
            details={"suggestion_id": row.id, "author_user": row.author_user},
        )
        return True


def _finalize_suggestion_status(
    row: ArticleSuggestionModel,
    decisions: dict[str, Any],
    remaining_open_count: int,
    actor_user_id: str,
) -> None:
    if remaining_open_count > 0:
        row.status = "partially_resolved" if decisions else "open"
        return
    statuses = {str(v.get("status", "")) for v in decisions.values() if isinstance(v, dict)}
    if statuses == {"accepted"}:
        row.status = "accepted"
    elif statuses == {"rejected"}:
        row.status = "rejected"
    else:
        row.status = "partially_accepted" if statuses else "accepted"
    row.resolved_at = _utc_now()
    row.resolved_by = actor_user_id


def _apply_article_update_in_session(
    session,
    art_row: ArticleModel,
    working_doc: ArticleDocument,
    *,
    actor_label: str,
    create_revision: bool = False,
    revision_note: str = "",
) -> ArticleDocument:
    """Aktualisiert ArticleModel atomar innerhalb der offenen Transaktion per OCC (`WHERE version == db_version`)."""
    now = _utc_now()
    db_version = int(getattr(art_row, "version", 1) or 1)
    working_doc.status = (
        art_row.status
        if art_row.status in ("draft", "review", "published", "archived")
        else "draft"
    )
    new_version = db_version + 1
    authors_serialized = json.dumps([a.model_dump() for a in working_doc.metadata.authors], ensure_ascii=False)
    tags_serialized = json.dumps(
        [str(t).strip() for t in (working_doc.metadata.tags or []) if str(t).strip()],
        ensure_ascii=False,
    )
    blocks_serialized = json.dumps(working_doc.blocks, ensure_ascii=False)
    new_hash = compute_article_content_hash(working_doc)
    old_hash = getattr(art_row, "content_hash", None) or compute_article_content_hash(_row_to_document(art_row))

    update_values: dict[str, Any] = {
        "title": working_doc.metadata.title,
        "subtitle": working_doc.metadata.subtitle,
        "lead": working_doc.metadata.lead,
        "category": working_doc.metadata.category,
        "header_series": working_doc.metadata.header_series or "Investment Office News",
        "publication_date": working_doc.metadata.publication_date,
        "authors_json": authors_serialized,
        "tags_json": tags_serialized,
        "disclaimer": working_doc.metadata.disclaimer,
        "template_id": working_doc.template_id,
        "status": working_doc.status,
        "version": new_version,
        "blocks_json": blocks_serialized,
        "content_hash": new_hash,
        "updated_at": now,
        "updated_by": actor_label,
    }
    if new_hash != old_hash:
        update_values["approved_revision_id"] = None
        update_values["approved_by"] = None
        update_values["approved_at"] = None
        if working_doc.status != "review":
            update_values["submitted_revision_id"] = None
            update_values["submitted_by"] = None

    upd_res = session.execute(
        update(ArticleModel)
        .where(ArticleModel.id == working_doc.id, ArticleModel.version == db_version)
        .values(**update_values)
    )
    if upd_res.rowcount == 0:
        raise ConcurrentModificationError(
            f"Artikel {working_doc.id} wurde parallel geändert. Bitte erneut versuchen."
        )
    working_doc.version = new_version
    session.expire(art_row)
    if create_revision:
        session.add(
            ArticleRevisionModel(
                article_id=working_doc.id,
                snapshot_json=json.dumps(working_doc.model_dump(), ensure_ascii=False),
                saved_at=now,
                saved_by=actor_label,
                note=revision_note or "Vorschlag übernommen",
            )
        )
    return working_doc


def decide_suggestion_item(
    article_id: str,
    suggestion_id: int,
    target_key: str,
    decision: str,
    actor_user_id: str,
    actor_display_name: str,
    *,
    force_overwrite: bool = False,
) -> dict[str, Any]:
    """
    Nimmt eine einzelne Änderung (`meta:<field>`, `block:<id>`, `order`, `template_id`) an oder lehnt sie ab.
    Erfordert zwingend `edit`-Berechtigung auf dem Artikel und läuft atomar in einer Transaktion.
    """
    uid = normalize_user_id(actor_user_id)
    if decision not in ("accept", "reject"):
        raise ValueError("Entscheidung muss 'accept' oder 'reject' sein.")
    if not check_article_permission(article_id, uid, "edit"):
        raise PermissionError("Nur Owner oder Editoren dürfen Änderungsvorschläge annehmen oder ablehnen.")

    updated_article_doc: ArticleDocument | None = None
    with get_db_session() as session:
        row = session.get(ArticleSuggestionModel, int(suggestion_id))
        if not row or row.article_id != article_id:
            raise ValueError("Änderungsvorschlag wurde nicht gefunden.")
        if row.status not in ("open", "partially_resolved"):
            raise ValueError(f"Dieser Änderungsvorschlag ist bereits abgeschlossen ({row.status}).")
        art_row = session.get(ArticleModel, article_id)
        if not art_row:
            raise ValueError("Artikel existiert nicht.")

        current_doc = _row_to_document(art_row)
        base_doc = ArticleDocument.model_validate_json(row.base_snapshot_json)
        proposed_doc = ArticleDocument.model_validate_json(row.proposed_snapshot_json)
        decisions = _load_decisions(row.decisions_json)

        if decision == "accept":
            updated_article_doc = apply_suggestion_item(
                current_doc,
                base_doc,
                proposed_doc,
                target_key,
                force_overwrite=force_overwrite,
            )
            current_doc = _apply_article_update_in_session(
                session,
                art_row,
                updated_article_doc,
                actor_label=actor_display_name or uid,
            )

        decisions[target_key] = {
            "status": "accepted" if decision == "accept" else "rejected",
            "by": uid,
            "at": _utc_now().isoformat(),
        }
        row.decisions_json = json.dumps(decisions, ensure_ascii=False)
        row.updated_at = _utc_now()

        remaining = compute_suggestion_diff(base_doc, proposed_doc, current_doc, decisions=decisions)
        _finalize_suggestion_status(row, decisions, remaining["open_count"], uid)

        record_audit_log(
            session,
            actor_user=uid,
            action="suggestion_item_accepted" if decision == "accept" else "suggestion_item_rejected",
            target_user=row.author_user,
            article_id=article_id,
            details={"suggestion_id": row.id, "target_key": target_key},
        )
        result = {
            "doc": current_doc,
            "suggestion": _serialize_suggestion_row(row, current_doc, uid),
        }

    if decision == "accept" and updated_article_doc is not None:
        try:
            from services.media_library import sync_article_media_usages

            sync_article_media_usages(updated_article_doc)
        except Exception:
            pass
    return result


def decide_suggestion_all(
    article_id: str,
    suggestion_id: int,
    decision: str,
    actor_user_id: str,
    actor_display_name: str,
    *,
    force_overwrite: bool = False,
) -> dict[str, Any]:
    """Nimmt alle offenen Punkte eines Vorschlags an oder lehnt sie komplett ab (atomar)."""
    uid = normalize_user_id(actor_user_id)
    if decision not in ("accept_all", "reject_all"):
        raise ValueError("Entscheidung muss 'accept_all' oder 'reject_all' sein.")
    if not check_article_permission(article_id, uid, "edit"):
        raise PermissionError("Nur Owner oder Editoren dürfen Änderungsvorschläge annehmen oder ablehnen.")

    working_doc: ArticleDocument | None = None
    with get_db_session() as session:
        row = session.get(ArticleSuggestionModel, int(suggestion_id))
        art_row = session.get(ArticleModel, article_id)
        if not row or row.article_id != article_id or not art_row:
            raise ValueError("Änderungsvorschlag oder Artikel nicht gefunden.")
        if row.status not in ("open", "partially_resolved"):
            raise ValueError(f"Dieser Änderungsvorschlag ist bereits abgeschlossen ({row.status}).")
        current_doc = _row_to_document(art_row)
        base_doc = ArticleDocument.model_validate_json(row.base_snapshot_json)
        proposed_doc = ArticleDocument.model_validate_json(row.proposed_snapshot_json)
        decisions = _load_decisions(row.decisions_json)
        diff = compute_suggestion_diff(base_doc, proposed_doc, current_doc, decisions=decisions)
        open_items = diff["items"]

        if decision == "accept_all" and open_items:
            working_doc = current_doc
            for it in open_items:
                working_doc = apply_suggestion_item(
                    working_doc,
                    base_doc,
                    proposed_doc,
                    it["key"],
                    force_overwrite=force_overwrite,
                )
            current_doc = _apply_article_update_in_session(
                session,
                art_row,
                working_doc,
                actor_label=actor_display_name or uid,
                create_revision=True,
                revision_note=f"Vorschlag #{suggestion_id} übernommen",
            )

        now_iso = _utc_now().isoformat()
        target_status = "accepted" if decision == "accept_all" else "rejected"
        for it in open_items:
            decisions[it["key"]] = {"status": target_status, "by": uid, "at": now_iso}
        row.decisions_json = json.dumps(decisions, ensure_ascii=False)
        row.updated_at = _utc_now()
        row.status = target_status
        row.resolved_at = _utc_now()
        row.resolved_by = uid

        record_audit_log(
            session,
            actor_user=uid,
            action="suggestion_all_accepted" if decision == "accept_all" else "suggestion_all_rejected",
            target_user=row.author_user,
            article_id=article_id,
            details={"suggestion_id": row.id, "count": len(open_items)},
        )
        result = {
            "doc": current_doc,
            "suggestion": _serialize_suggestion_row(row, current_doc, uid),
        }

    if decision == "accept_all" and working_doc is not None:
        try:
            from services.media_library import sync_article_media_usages

            sync_article_media_usages(working_doc)
        except Exception:
            pass
    return result


def build_suggestion_preview_doc(
    article_id: str,
    suggestion_id: int,
    viewer_user_id: str,
) -> ArticleDocument | None:
    """Erstellt ein temporäres Vorschaudokument mit allen offenen Änderungen des Vorschlags."""
    uid = normalize_user_id(viewer_user_id)
    if not article_id or not suggestion_id or not uid:
        return None
    can_read = check_article_permission(article_id, uid, "read")
    if not can_read:
        return None
    can_edit = check_article_permission(article_id, uid, "edit")
    with get_db_session() as session:
        row = session.get(ArticleSuggestionModel, int(suggestion_id))
        art_row = session.get(ArticleModel, article_id)
        if not row or row.article_id != article_id or not art_row:
            return None
        if not can_edit and row.author_user != uid:
            return None
        current_doc = _row_to_document(art_row)
        base_doc = ArticleDocument.model_validate_json(row.base_snapshot_json)
        proposed_doc = ArticleDocument.model_validate_json(row.proposed_snapshot_json)
        decisions = _load_decisions(row.decisions_json)
        return build_preview_doc_with_suggestion(current_doc, base_doc, proposed_doc, decisions=decisions)
