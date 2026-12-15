"""
Repository-Layer für CRUD-Operationen, Debounced Autosave, Revisions-Snapshots
und Datenbank-Asset-Speicherung (MSSQL / SQLAlchemy).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import time
import uuid
from datetime import date, datetime, timezone
from typing import Any
from sqlalchemy import case, delete, desc, func, or_, select, update

logger = logging.getLogger(__name__)

import config
from config import TEMPLATES_DIR, is_technical_session_user, normalize_user_id
from database.connection import Base, engine, get_db_session
from database.models import (
    ArticleModel,
    ArticlePermissionModel,
    ArticleRevisionModel,
    ArticleSuggestionModel,
    AssetModel,
    MediaEntryModel,
    MediaUsageModel,
    MediaVersionModel,
    PublicationJobModel,
    PublishedSnapshotModel,
    TimeSeriesModel,
    UserRoleModel,
)


def _chunked(items: list[Any] | set[Any], size: int = 1000) -> list[list[Any]]:
    seq = list(items)
    return [seq[i : i + size] for i in range(0, len(seq), size)]
from database.permissions import (
    check_article_permission,
    get_accessible_article_ids,
    get_db_user_global_rights,
    get_user_article_role,
    record_audit_log,
    grant_article_permission,
    is_user_active,
    list_admin_articles,
    list_article_permissions,
    list_audit_log,
    list_known_users,
    list_review_assignments,
    revoke_article_permission,
    set_global_user_role,
    transfer_article_ownership,
)
from schemas.article import (
    DEFAULT_LUKB_DISCLAIMER,
    LEGACY_LUKB_DISCLAIMER,
    ArticleDocument,
    ArticleMetadata,
    AuthorItem,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class ConcurrentModificationError(RuntimeError):
    """Wird ausgelöst, wenn ein Artikel während des Speicherns wiederholt parallel verändert wurde."""


def _row_to_document(row: ArticleModel) -> ArticleDocument:
    try:
        authors_raw = json.loads(row.authors_json or "[]")
    except Exception:
        authors_raw = []

    try:
        tags_raw = json.loads(getattr(row, "tags_json", "[]") or "[]")
        if not isinstance(tags_raw, list):
            tags_raw = []
    except Exception:
        tags_raw = []

    try:
        blocks_raw = json.loads(row.blocks_json or "[]")
    except Exception:
        blocks_raw = []

    raw_disclaimer = (row.disclaimer or "").strip()
    if not raw_disclaimer or raw_disclaimer == LEGACY_LUKB_DISCLAIMER:
        resolved_disclaimer = DEFAULT_LUKB_DISCLAIMER
    else:
        resolved_disclaimer = raw_disclaimer

    metadata = ArticleMetadata(
        title=row.title or "Unbenannte Publikation",
        subtitle=row.subtitle or "",
        lead=row.lead or "",
        publication_date=row.publication_date or "",
        category=row.category or "",
        header_series=getattr(row, "header_series", None) or "Investment Office News",
        authors=[AuthorItem.model_validate(a) for a in authors_raw if isinstance(a, dict)],
        tags=[str(t).strip() for t in tags_raw if str(t).strip()],
        disclaimer=resolved_disclaimer,
    )
    return ArticleDocument(
        id=row.id,
        version=int(getattr(row, "version", 1) or 1),
        template_id=row.template_id or "investment_focus",
        status=row.status if row.status in ("draft", "review", "published", "archived") else "draft",
        metadata=metadata,
        blocks=blocks_raw,
    )


def list_articles(
    search_query: str = "",
    status_filter: str = "all",
    include_archived: bool = False,
    user_id: str | None = None,
    include_all_for_admin: bool = False,
) -> list[dict[str, Any]]:
    """
    Liefert eine kompakte Übersicht der Artikel in der Datenbank (sortiert nach Änderungsdatum).
    Wenn `user_id` übergeben wird (und `include_all_for_admin=False`), wird direkt in SQL
    auf Artikel mit expliziter Berechtigung (`io_article_permissions`) gefiltert.
    """
    uid = normalize_user_id(user_id) if user_id is not None else None
    filter_by_user = user_id is not None and not include_all_for_admin
    if filter_by_user and (not uid or is_technical_session_user(uid) or (uid not in config.PORTAL_ADMINS and not is_user_active(uid))):
        return []

    with get_db_session() as session:
        if filter_by_user:
            stmt = (
                select(
                    ArticleModel.id,
                    ArticleModel.title,
                    ArticleModel.subtitle,
                    ArticleModel.category,
                    ArticleModel.template_id,
                    ArticleModel.status,
                    ArticleModel.authors_json,
                    ArticleModel.tags_json,
                    ArticleModel.publication_date,
                    ArticleModel.updated_at,
                    ArticleModel.created_at,
                    ArticleModel.updated_by,
                    ArticlePermissionModel.role.label("article_role"),
                )
                .join(ArticlePermissionModel, ArticlePermissionModel.article_id == ArticleModel.id)
                .where(ArticlePermissionModel.user_id == uid)
                .order_by(desc(ArticleModel.updated_at))
            )
        else:
            stmt = select(
                ArticleModel.id,
                ArticleModel.title,
                ArticleModel.subtitle,
                ArticleModel.category,
                ArticleModel.template_id,
                ArticleModel.status,
                ArticleModel.authors_json,
                ArticleModel.tags_json,
                ArticleModel.publication_date,
                ArticleModel.updated_at,
                ArticleModel.created_at,
                ArticleModel.updated_by,
            ).order_by(desc(ArticleModel.updated_at))
        if status_filter == "all":
            if not include_archived:
                stmt = stmt.where(ArticleModel.status != "archived")
        elif status_filter == "all_with_archived":
            pass  # alle Status inkl. archiviert
        elif status_filter == "archived":
            stmt = stmt.where(ArticleModel.status == "archived")
        elif status_filter == "active_work":
            stmt = stmt.where(ArticleModel.status.in_(["draft", "review"]))
        elif status_filter:
            stmt = stmt.where(ArticleModel.status == status_filter)
        if search_query and search_query.strip():
            q = f"%{search_query.strip()}%"
            stmt = stmt.where(
                or_(
                    ArticleModel.title.ilike(q),
                    ArticleModel.subtitle.ilike(q),
                    ArticleModel.lead.ilike(q),
                    ArticleModel.authors_json.ilike(q),
                    ArticleModel.tags_json.ilike(q),
                    ArticleModel.category.ilike(q),
                )
            )
        rows = session.execute(stmt).all()
        result: list[dict[str, Any]] = []
        for r in rows:
            try:
                authors = json.loads(r.authors_json or "[]")
                author_names = ", ".join(a.get("name", "") for a in authors if a.get("name"))
            except Exception:
                author_names = ""
            try:
                tags_list = json.loads(getattr(r, "tags_json", "[]") or "[]")
                if not isinstance(tags_list, list):
                    tags_list = []
            except Exception:
                tags_list = []
            updated_dt = r.updated_at or r.created_at
            updated_str = updated_dt.strftime("%d.%m.%Y %H:%M") if updated_dt else ""
            updated_iso = updated_dt.isoformat() if updated_dt else ""
            result.append(
                {
                    "id": r.id,
                    "title": r.title,
                    "subtitle": r.subtitle or "",
                    "category": r.category or "",
                    "template_id": r.template_id,
                    "status": r.status,
                    "authors_summary": author_names or "Investment Office",
                    "tags": tags_list,
                    "publication_date": r.publication_date or "",
                    "updated_at": updated_str,
                    "updated_iso": updated_iso,
                    "updated_by": r.updated_by or "",
                    "article_role": getattr(r, "article_role", "") or "",
                }
            )
        return result


def get_article(article_id: str) -> ArticleDocument | None:
    """Lädt einen einzelnen Artikel als validiertes ArticleDocument."""
    if not article_id:
        return None
    with get_db_session() as session:
        row = session.get(ArticleModel, article_id)
        if not row:
            return None
        return _row_to_document(row)


def list_article_revisions(article_id: str, limit: int = 40) -> list[dict[str, Any]]:
    """Liefert die gespeicherten Revisions-Snapshots eines Artikels (neueste zuerst)."""
    if not article_id:
        return []
    with get_db_session() as session:
        stmt = (
            select(ArticleRevisionModel)
            .where(ArticleRevisionModel.article_id == article_id)
            .order_by(desc(ArticleRevisionModel.saved_at), desc(ArticleRevisionModel.id))
            .limit(limit)
        )
        rows = session.scalars(stmt).all()
        items: list[dict[str, Any]] = []
        for r in rows:
            title = ""
            block_count = 0
            status = ""
            try:
                snap = json.loads(r.snapshot_json or "{}")
                title = (snap.get("metadata") or {}).get("title") or ""
                block_count = len(snap.get("blocks") or [])
                status = snap.get("status") or ""
            except Exception:
                pass
            items.append(
                {
                    "id": r.id,
                    "saved_at": r.saved_at.strftime("%d.%m.%Y %H:%M:%S") if r.saved_at else "",
                    "saved_by": r.saved_by or "Unbekannt",
                    "note": r.note or "Snapshot",
                    "title": title,
                    "block_count": block_count,
                    "status": status,
                }
            )
        return items


def restore_article_revision(
    article_id: str,
    revision_id: int,
    user: str = "Investment Office",
) -> dict[str, Any] | None:
    """Stellt den Inhalt einer gespeicherten Revision wieder her (ohne den DB-Status zu umgehen)."""
    if not article_id or not revision_id:
        return None
    with get_db_session() as session:
        rev = session.scalars(
            select(ArticleRevisionModel).where(
                ArticleRevisionModel.id == int(revision_id),
                ArticleRevisionModel.article_id == article_id,
            )
        ).first()
        if not rev or not rev.snapshot_json:
            return None
        snap_data = json.loads(rev.snapshot_json)
        restored_doc = ArticleDocument.model_validate(snap_data)
        restored_doc.id = article_id
        rev_date = rev.saved_at.strftime("%d.%m.%Y %H:%M") if rev.saved_at else ""

    return save_article(
        doc=restored_doc,
        user=user,
        create_revision=True,
        revision_note=f"Wiederhergestellt aus Revision #{revision_id} ({rev_date})",
        preserve_db_status=True,
    )


def compute_article_content_hash(doc: ArticleDocument) -> str:
    """Berechnet einen stabilen SHA-256-Hash über den redaktionellen Inhalt (ohne version/status)."""
    payload = {
        "template_id": doc.template_id,
        "metadata": doc.metadata.model_dump(),
        "blocks": doc.blocks,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def get_published_sync_status(article_id: str) -> dict[str, Any]:
    """
    Prüft, ob ein publizierter Artikel im Editor seit dem letzten Live-Snapshot
    inhaltlich weiterbearbeitet wurde (anhand content_hash / Fallback version).
    """
    default_res = {
        "is_published": False,
        "snapshot_version": None,
        "published_at": "",
        "published_by": "",
        "has_unpublished_changes": False,
        "approved_revision_id": None,
        "live_snapshot_id": None,
    }
    if not article_id:
        return default_res
    with get_db_session() as session:
        row = session.get(ArticleModel, article_id)
        if not row:
            return default_res
        snap = None
        if getattr(row, "live_snapshot_id", None):
            snap = session.get(PublishedSnapshotModel, row.live_snapshot_id)
        if snap is None:
            snap = session.scalars(
                select(PublishedSnapshotModel)
                .where(
                    PublishedSnapshotModel.article_id == article_id,
                    PublishedSnapshotModel.is_active == True,
                )
                .order_by(desc(PublishedSnapshotModel.version))
            ).first()

        is_live = bool(snap is not None and snap.is_active)
        if not is_live and row.status != "published":
            return default_res
        if not snap:
            return {
                "is_published": row.status == "published",
                "snapshot_version": None,
                "published_at": "",
                "published_by": "",
                "has_unpublished_changes": True,
                "approved_revision_id": getattr(row, "approved_revision_id", None),
                "live_snapshot_id": getattr(row, "live_snapshot_id", None),
            }

        row_hash = getattr(row, "content_hash", None) or compute_article_content_hash(_row_to_document(row))
        snap_hash = getattr(snap, "content_hash", None)
        if snap_hash:
            has_changes = row_hash != snap_hash
        else:
            def _as_utc(dt: datetime | None) -> datetime | None:
                if dt is None:
                    return None
                return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

            art_upd = _as_utc(row.updated_at)
            snap_pub = _as_utc(snap.published_at)
            has_changes = bool(
                art_upd and snap_pub and (art_upd - snap_pub).total_seconds() > 2.0
            )
        return {
            "is_published": True,
            "snapshot_version": int(snap.version),
            "published_at": snap.published_at.strftime("%d.%m.%Y %H:%M") if snap.published_at else "",
            "published_by": snap.published_by or "",
            "has_unpublished_changes": has_changes,
            "approved_revision_id": getattr(row, "approved_revision_id", None),
            "live_snapshot_id": snap.id,
        }


def _merge_concurrent_documents(
    base_doc: ArticleDocument,
    incoming_doc: ArticleDocument,
    db_doc: ArticleDocument,
) -> ArticleDocument:
    """
    Führt einen 3-Wege-Merge (Base vs. Incoming vs. DB) auf Metadaten- und Block-Ebene durch,
    sodass mehrere Autoren gleichzeitig an verschiedenen Blöcken oder Metadaten-Feldern
    desselben Artikels arbeiten können, ohne sich gegenseitig zu überschreiben.
    """
    base_d = base_doc.model_dump()
    inc_d = incoming_doc.model_dump()
    db_d = db_doc.model_dump()

    # 1. Top-Level Felder (template_id, status)
    merged_template = (
        inc_d["template_id"]
        if inc_d["template_id"] != base_d["template_id"]
        else db_d["template_id"]
    )
    merged_status = (
        inc_d["status"] if inc_d["status"] != base_d["status"] else db_d["status"]
    )

    # 2. Metadaten-Felder einzeln mergen
    merged_meta: dict[str, Any] = {}
    for k in (
        "title",
        "subtitle",
        "lead",
        "publication_date",
        "category",
        "header_series",
        "authors",
        "tags",
        "disclaimer",
    ):
        if inc_d["metadata"].get(k) != base_d["metadata"].get(k):
            merged_meta[k] = inc_d["metadata"].get(k)
        else:
            merged_meta[k] = db_d["metadata"].get(k)

    # 3. Inhaltsblöcke (ID-basiertes 3-Wege-Merging)
    base_blocks_by_id = {b["id"]: b for b in base_d.get("blocks", []) if "id" in b}
    inc_blocks_by_id = {b["id"]: b for b in inc_d.get("blocks", []) if "id" in b}
    db_blocks_by_id = {b["id"]: b for b in db_d.get("blocks", []) if "id" in b}

    base_order = [b["id"] for b in base_d.get("blocks", []) if "id" in b]
    inc_order = [b["id"] for b in inc_d.get("blocks", []) if "id" in b]
    db_order = [b["id"] for b in db_d.get("blocks", []) if "id" in b]

    # Wurde die Reihenfolge / Struktur vom aktuellen Client verändert?
    inc_structure_changed = inc_order != base_order

    # Welche Blöcke wurden explizit gelöscht?
    deleted_by_inc = set(base_order) - set(inc_order)
    deleted_by_db = set(base_order) - set(db_order)
    all_deleted = deleted_by_inc | deleted_by_db

    # Bestimme die kombinierte Reihenfolge der Block-IDs
    primary_order = inc_order if inc_structure_changed else db_order
    secondary_order = db_order if inc_structure_changed else inc_order

    combined_ids: list[str] = []
    for bid in primary_order:
        if bid not in all_deleted and bid not in combined_ids:
            combined_ids.append(bid)

    # Falls im anderen Stand neue Blöcke hinzugekommen sind, an passender Stelle einfügen
    combined_set = set(combined_ids)
    for idx, bid in enumerate(secondary_order):
        if bid not in all_deleted and bid not in combined_set:
            if idx == 0:
                combined_ids.insert(0, bid)
            else:
                prev_id = secondary_order[idx - 1]
                if prev_id in combined_set:
                    insert_pos = combined_ids.index(prev_id) + 1
                    combined_ids.insert(insert_pos, bid)
                else:
                    combined_ids.append(bid)
            combined_set.add(bid)

    # Inhalt jedes einzelnen Blocks zusammenführen
    merged_blocks: list[dict[str, Any]] = []
    for bid in combined_ids:
        b_base = base_blocks_by_id.get(bid)
        b_inc = inc_blocks_by_id.get(bid)
        b_db = db_blocks_by_id.get(bid)

        if b_inc and b_db and b_base:
            # Existierte in allen 3 Ständen: Hat Incoming diesen Block editiert?
            if b_inc != b_base:
                if b_db != b_base and b_db != b_inc:
                    # Beide haben denselben Block editiert -> Feld-genauer Merge innerhalb des Blocks
                    merged_blk = dict(b_db)
                    for fk, fv in b_inc.items():
                        if fv != b_base.get(fk):
                            merged_blk[fk] = fv
                    merged_blocks.append(merged_blk)
                else:
                    merged_blocks.append(b_inc)
            else:
                # Incoming hat diesen Block nicht angefasst -> behalte DB-Änderung von Kollege!
                merged_blocks.append(b_db)
        elif b_inc and not b_base:
            # Neu von Incoming angelegt
            merged_blocks.append(b_inc)
        elif b_db and not b_base:
            # Neu in DB von Kollege angelegt
            merged_blocks.append(b_db)
        elif b_inc:
            merged_blocks.append(b_inc)
        elif b_db:
            merged_blocks.append(b_db)

    return ArticleDocument.model_validate(
        {
            "id": incoming_doc.id,
            "version": db_d.get("version", 1),
            "template_id": merged_template,
            "status": merged_status,
            "metadata": merged_meta,
            "blocks": merged_blocks,
        }
    )


def _docs_content_equal(a: ArticleDocument, b: ArticleDocument) -> bool:
    """Vergleicht zwei Dokumente inhaltlich ohne Berücksichtigung der DB-Version."""
    da = a.model_dump()
    db = b.model_dump()
    da.pop("version", None)
    db.pop("version", None)
    return da == db


def save_article(
    doc: ArticleDocument,
    user: str = "Investment Office",
    create_revision: bool = False,
    revision_note: str = "",
    base_doc: ArticleDocument | None = None,
    preserve_db_status: bool = False,
    expected_version: int | None = None,
    assign_creator_ownership: bool = True,
) -> dict[str, Any]:
    """
    Speichert oder aktualisiert einen Artikel (UPSERT) in der MSSQL-Datenbank.
    Nutzt Optimistic Concurrency Control (`version`-Spalte + atomares `WHERE version = ...`)
    und führt bei parallelen Änderungen automatisch einen 3-Wege-Merge auf Block- und
    Metadaten-Ebene durch, sodass keine Änderungen verloren gehen.
    """
    from sqlalchemy.exc import IntegrityError, OperationalError

    max_attempts = 5
    for attempt in range(1, max_attempts + 1):
        now = _utc_now()
        merged_from_other = False
        working_doc = doc.model_copy(deep=True)
        retry_needed = False

        try:
            with get_db_session() as session:
                row = session.get(ArticleModel, working_doc.id)

                if row is not None:
                    db_version = int(getattr(row, "version", 1) or 1)
                    if base_doc is None and expected_version is not None and db_version != int(expected_version):
                        raise ConcurrentModificationError(
                            f"Artikel {working_doc.id} wurde parallel geändert (erwartet v{expected_version}, aktuell v{db_version})."
                        )
                    db_status = (
                        row.status
                        if row.status in ("draft", "review", "published", "archived")
                        else "draft"
                    )

                    if base_doc is not None:
                        base_authors_ser = json.dumps(
                            [a.model_dump() for a in base_doc.metadata.authors], ensure_ascii=False
                        )
                        base_tags_ser = json.dumps(
                            [str(t).strip() for t in (base_doc.metadata.tags or []) if str(t).strip()],
                            ensure_ascii=False,
                        )
                        base_blocks_ser = json.dumps(base_doc.blocks, ensure_ascii=False)
                        raw_matches_base = (
                            row.id == base_doc.id
                            and db_version == int(getattr(base_doc, "version", 1) or 1)
                            and (row.template_id or "investment_focus") == base_doc.template_id
                            and db_status == base_doc.status
                            and (row.title or "Unbenannte Publikation") == base_doc.metadata.title
                            and (row.subtitle or "") == base_doc.metadata.subtitle
                            and (row.lead or "") == base_doc.metadata.lead
                            and (row.publication_date or "") == base_doc.metadata.publication_date
                            and (row.category or "") == base_doc.metadata.category
                            and (getattr(row, "header_series", None) or "Investment Office News") == base_doc.metadata.header_series
                            and (row.disclaimer or "") == base_doc.metadata.disclaimer
                            and (row.authors_json or "[]") == base_authors_ser
                            and (getattr(row, "tags_json", "[]") or "[]") == base_tags_ser
                            and (row.blocks_json or "[]") == base_blocks_ser
                        )
                        if not raw_matches_base:
                            current_db_doc = _row_to_document(row)
                            if not _docs_content_equal(current_db_doc, base_doc):
                                working_doc = _merge_concurrent_documents(base_doc, working_doc, current_db_doc)
                                merged_from_other = True

                    if preserve_db_status:
                        working_doc.status = db_status

                    authors_serialized = json.dumps(
                        [a.model_dump() for a in working_doc.metadata.authors], ensure_ascii=False
                    )
                    tags_serialized = json.dumps(
                        [str(t).strip() for t in (working_doc.metadata.tags or []) if str(t).strip()],
                        ensure_ascii=False,
                    )
                    blocks_serialized = json.dumps(working_doc.blocks, ensure_ascii=False)

                    new_version = db_version + 1
                    doc_content_hash = compute_article_content_hash(working_doc)
                    old_content_hash = getattr(row, "content_hash", None)
                    if not old_content_hash:
                        try:
                            old_content_hash = compute_article_content_hash(_row_to_document(row))
                        except Exception:
                            old_content_hash = None
                    content_changed = old_content_hash != doc_content_hash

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
                        "content_hash": doc_content_hash,
                        "updated_at": now,
                        "updated_by": user,
                    }
                    if content_changed:
                        # Inhaltliche Änderung invalidiert frühere Freigabe-/Einreichungsbindung
                        update_values["approved_revision_id"] = None
                        update_values["approved_by"] = None
                        update_values["approved_at"] = None
                        if working_doc.status != "review":
                            update_values["submitted_revision_id"] = None
                            update_values["submitted_by"] = None

                    upd_res = session.execute(
                        update(ArticleModel)
                        .where(
                            ArticleModel.id == working_doc.id,
                            ArticleModel.version == db_version,
                        )
                        .values(**update_values)
                    )
                    if upd_res.rowcount == 0:
                        session.rollback()
                        retry_needed = True
                    else:
                        working_doc.version = new_version
                else:
                    if preserve_db_status:
                        working_doc.status = "draft"
                    working_doc.version = 1

                    authors_serialized = json.dumps(
                        [a.model_dump() for a in working_doc.metadata.authors], ensure_ascii=False
                    )
                    tags_serialized = json.dumps(
                        [str(t).strip() for t in (working_doc.metadata.tags or []) if str(t).strip()],
                        ensure_ascii=False,
                    )
                    blocks_serialized = json.dumps(working_doc.blocks, ensure_ascii=False)

                    row = ArticleModel(
                        id=working_doc.id,
                        title=working_doc.metadata.title,
                        subtitle=working_doc.metadata.subtitle,
                        lead=working_doc.metadata.lead,
                        category=working_doc.metadata.category,
                        header_series=working_doc.metadata.header_series or "Investment Office News",
                        publication_date=working_doc.metadata.publication_date,
                        authors_json=authors_serialized,
                        tags_json=tags_serialized,
                        disclaimer=working_doc.metadata.disclaimer,
                        template_id=working_doc.template_id,
                        status=working_doc.status,
                        version=1,
                        blocks_json=blocks_serialized,
                        content_hash=compute_article_content_hash(working_doc),
                        created_at=now,
                        updated_at=now,
                        updated_by=user,
                    )
                    session.add(row)
                    creator_uid = normalize_user_id(user)
                    if assign_creator_ownership and creator_uid and not is_technical_session_user(creator_uid):
                        session.add(
                            ArticlePermissionModel(
                                article_id=working_doc.id,
                                user_id=creator_uid,
                                role="owner",
                                granted_by=creator_uid,
                                granted_at=now,
                            )
                        )

                if not retry_needed:
                    doc_dict = working_doc.model_dump()
                    if create_revision:
                        rev = ArticleRevisionModel(
                            article_id=working_doc.id,
                            snapshot_json=json.dumps(doc_dict, ensure_ascii=False),
                            saved_at=now,
                            saved_by=user,
                            note=revision_note or "Manueller Snapshot",
                        )
                        session.add(rev)
        except OperationalError as exc:
            logger.warning("Transiente DB-Konkurrenz beim Speichern von %s (Versuch %d/%d): %s", doc.id, attempt, max_attempts, exc)
            retry_needed = True
        except IntegrityError as exc:
            msg_low = str(exc).lower()
            if any(tok in msg_low for tok in ("unique", "primary key", "duplicate", "constraint failed: io_articles.id")):
                logger.warning("Konkurrierender Insert beim Speichern von %s (Versuch %d/%d): %s", doc.id, attempt, max_attempts, exc)
                retry_needed = True
            else:
                raise

        if retry_needed:
            if attempt < max_attempts:
                time.sleep(0.02 * attempt)
                continue
            raise ConcurrentModificationError(
                f"Artikel {doc.id} wurde wiederholt parallel geändert. Bitte erneut versuchen."
            )

        try:
            from services.media_library import sync_article_media_usages

            sync_article_media_usages(working_doc)
        except Exception:
            pass

        return {
            "id": working_doc.id,
            "version": working_doc.version,
            "saved_at": now.strftime("%H:%M:%S"),
            "saved_date": now.strftime("%d.%m.%Y %H:%M:%S"),
            "merged": merged_from_other,
            "article": doc_dict,
            "doc_obj": working_doc,
        }

    raise ConcurrentModificationError(f"Artikel {doc.id} konnte nach {max_attempts} Versuchen nicht gespeichert werden.")


def create_new_article(
    template_id: str = "investment_focus",
    user: str = "Investment Office",
) -> ArticleDocument:
    """Erstellt einen neuen Artikel mit einer strukturierten Start-Vorlage."""
    if template_id == "factsheet":
        factsheet_json_path = TEMPLATES_DIR / "factsheet" / "default_article.json"
        if factsheet_json_path.exists():
            try:
                raw_data = json.loads(factsheet_json_path.read_text(encoding="utf-8"))
                new_doc = ArticleDocument.model_validate(raw_data)
                new_doc.id = str(uuid.uuid4())
                new_doc.status = "draft"
                for blk in new_doc.blocks:
                    blk["id"] = f"blk_{uuid.uuid4().hex[:8]}"
                save_article(new_doc, user=user, create_revision=True, revision_note="Initiale Factsheet-Erstellung")
                return new_doc
            except Exception as exc:
                logger.warning(f"Fehler beim Laden von default_article.json für factsheet: {exc}")

    new_doc = ArticleDocument(
        id=str(uuid.uuid4()),
        template_id=template_id,
        status="draft",
        metadata=ArticleMetadata(
            title="Neue Investment-Publikation",
            subtitle="Markteinschätzung & Positionierung",
            lead=(
                "Fassen Sie hier die wichtigsten Erkenntnisse (Management Summary) in zwei bis drei "
                "prägnanten Sätzen für die Leserinnen und Leser zusammen."
            ),
            category="",
            authors=[AuthorItem(name="Titel Vorname Name", role="Funktion / Rolle")],
        ),
        blocks=[
            {
                "id": f"blk_{uuid.uuid4().hex[:8]}",
                "type": "heading",
                "level": 2,
                "text": "Makroökonomischer Ausblick",
            },
            {
                "id": f"blk_{uuid.uuid4().hex[:8]}",
                "type": "richtext",
                "html": (
                    "<p>Beginnen Sie hier mit Ihrem Analysetext. Sie können Absätze beliebig per "
                    "<strong>Drag-and-Drop</strong> umsortieren sowie neue Grafiken und Tabellen einfügen.</p>"
                ),
            },
        ],
    )
    save_article(new_doc, user=user, create_revision=True, revision_note="Initiale Erstellung")
    return new_doc


def duplicate_article(article_id: str, user: str = "Investment Office") -> ArticleDocument | None:
    """Dupliziert einen bestehenden Artikel als neuen Entwurf."""
    orig = get_article(article_id)
    if not orig:
        return None
    orig.id = str(uuid.uuid4())
    orig.status = "draft"
    orig.metadata.title = f"{orig.metadata.title} (Kopie)"
    save_article(orig, user=user, create_revision=True, revision_note="Kopie erstellt")
    return orig


def count_articles(include_archived: bool = False) -> int:
    """Zählt die Artikel in der Datenbank ohne JSON-Deserialisierung."""
    with get_db_session() as session:
        stmt = select(func.count(ArticleModel.id))
        if not include_archived:
            stmt = stmt.where(ArticleModel.status != "archived")
        return int(session.scalar(stmt) or 0)


def get_first_article_id(
    include_archived: bool = False,
    user_id: str | None = None,
) -> str | None:
    """Liefert die ID des zuletzt aktualisierten Artikels ohne JSON-Deserialisierung."""
    uid = normalize_user_id(user_id) if user_id is not None else None
    if user_id is not None and (not uid or is_technical_session_user(uid) or (uid not in config.PORTAL_ADMINS and not is_user_active(uid))):
        return None
    with get_db_session() as session:
        stmt = select(ArticleModel.id).order_by(desc(ArticleModel.updated_at)).limit(1)
        if user_id is not None:
            stmt = stmt.join(
                ArticlePermissionModel, ArticlePermissionModel.article_id == ArticleModel.id
            ).where(ArticlePermissionModel.user_id == uid)
        if not include_archived:
            stmt = stmt.where(ArticleModel.status != "archived")
        return session.scalar(stmt)


def _transition_article_status(
    article_id: str,
    new_status: str,
    user: str,
    revision_note: str,
    expected_status: str | None = None,
) -> ArticleDocument | None:
    """Setzt den Artikelstatus in einer einzelnen Transaktion und legt eine Revision an."""
    now = _utc_now()
    with get_db_session() as session:
        row = session.get(ArticleModel, article_id)
        if not row:
            return None
        if expected_status is not None and row.status != expected_status:
            return None
        row.status = new_status
        row.version = int(getattr(row, "version", 1) or 1) + 1
        row.updated_at = now
        row.updated_by = user
        doc = _row_to_document(row)
        session.add(
            ArticleRevisionModel(
                article_id=article_id,
                snapshot_json=doc.model_dump_json(),
                saved_at=now,
                saved_by=user,
                note=revision_note,
            )
        )
        return doc


def delete_article(
    article_id: str,
    user: str = "Investment Office",
    force: bool = False,
) -> bool:
    """
    Löscht einen Artikel bzw. archiviert ihn sicher im Papierkorb (Soft-Delete).
    Schutzregel: Ein Artikel, der im Portal 'published' ist, darf NICHT gelöscht werden.
    Er muss zuerst explizit vom Portal zurückgezogen werden.
    """
    with get_db_session() as check_session:
        check_row = check_session.get(ArticleModel, article_id)
        if not check_row:
            return False
        cur_status = check_row.status

    if cur_status == "published":
        if not force:
            logger.warning(
                f"Löschversuch für publizierten Artikel {article_id} abgelehnt. Artikel muss zuerst zurückgezogen werden."
            )
            return False
        try:
            from services.portal_publisher import unpublish_article

            unpub_res = unpublish_article(article_id)
            if isinstance(unpub_res, dict) and unpub_res.get("success") is False:
                logger.error("force-delete abgebrochen, da unpublish_article fehlschlug: %s", unpub_res.get("error"))
                return False
        except Exception as exc:
            logger.exception("force-delete abgebrochen, da unpublish_article fehlschlug: %s", exc)
            return False

    now = _utc_now()
    with get_db_session() as session:
        row = session.get(ArticleModel, article_id)
        if not row:
            return False
        if row.status == "published" and not force:
            return False

        row.status = "archived"
        row.version = int(getattr(row, "version", 1) or 1) + 1
        row.updated_at = now
        row.updated_by = user
        doc = _row_to_document(row)
        session.add(
            ArticleRevisionModel(
                article_id=article_id,
                snapshot_json=doc.model_dump_json(),
                saved_at=now,
                saved_by=user,
                note="Publikation archiviert (Soft-Delete / Papierkorb)",
            )
        )
        return True


def restore_article(article_id: str, user: str = "Investment Office") -> bool:
    """Stellt einen archivierten Artikel wieder in den Arbeitsstatus 'draft' her."""
    doc = _transition_article_status(
        article_id,
        "draft",
        user=user,
        revision_note="Publikation aus Archiv wiederhergestellt",
        expected_status="archived",
    )
    return doc is not None


def permanently_delete_article(
    article_id: str,
    user: str = "Investment Office",
) -> bool:
    """
    Löscht einen bereits archivierten Artikel endgültig und unwiderruflich aus der Datenbank (Hard-Delete).
    Schutzregeln:
    - Nur Artikel im Status 'archived' können endgültig gelöscht werden.
    - Der letzte verbleibende Artikel in der Datenbank wird nicht gelöscht.
    """
    with get_db_session() as session:
        row = session.get(ArticleModel, article_id)
        if not row or row.status != "archived":
            return False

        total_all = session.execute(select(func.count()).select_from(ArticleModel)).scalar_one()
        if int(total_all or 0) <= 1:
            return False

        title = row.title or article_id

        # Verknüpfte Datensätze explizit bereinigen (unabhängig von DB-Cascade-Einstellungen)
        session.execute(delete(AssetModel).where(AssetModel.article_id == article_id))
        session.execute(
            update(MediaEntryModel)
            .where(MediaEntryModel.origin_article_id == article_id)
            .values(origin_article_id=None)
        )
        for rel_model in (
            ArticleRevisionModel,
            PublishedSnapshotModel,
            ArticlePermissionModel,
            PublicationJobModel,
            MediaUsageModel,
            ArticleSuggestionModel,
        ):
            session.execute(delete(rel_model).where(rel_model.article_id == article_id))

        session.delete(row)

    try:
        record_audit_log(
            actor=user,
            action="article_permanently_deleted",
            target_type="article",
            target_id=article_id,
            details=f"Archivierte Publikation «{title}» endgültig gelöscht.",
        )
    except Exception:
        logger.debug("Audit-Log für article_permanently_deleted fehlgeschlagen", exc_info=True)

    return True


def publish_article_to_portal(
    article_id: str,
    user: str = "Investment Office",
    change_note: str = "",
) -> dict[str, Any]:
    """
    Publiziert einen Artikel auf das statische Content-Portal:
    - Rendert HTML & druckreifes Typst-PDF und speichert Snapshot
    - Setzt status erst nach Erfolg auf 'published'
    """
    doc = get_article(article_id)
    if not doc:
        return {"success": False, "error": f"Artikel {article_id} nicht gefunden"}

    doc_for_pub = doc.model_copy(deep=True)
    doc_for_pub.status = "published"

    from services.portal_publisher import publish_article

    res = publish_article(doc_for_pub, user=user, change_note=change_note)
    if res.get("success"):
        rev_note = change_note or "Auf statischem Portal publiziert"
        _transition_article_status(article_id, "published", user=user, revision_note=rev_note)
    return res


def unpublish_article_from_portal(
    article_id: str,
    user: str = "Investment Office",
    new_status: str = "draft",
) -> dict[str, Any]:
    """
    Zieht einen publizierten Artikel vom statischen Portal zurück:
    - Deaktiviert den aktiven Snapshot in MSSQL und aktualisiert das Portal
    - Setzt den Datenbankstatus erst nach Erfolg zurück auf 'draft' (oder 'review')
    """
    from services.portal_publisher import unpublish_article

    res = unpublish_article(article_id)
    if res.get("success"):
        _transition_article_status(
            article_id,
            new_status,
            user=user,
            revision_note="Vom statischen Portal zurückgezogen",
        )
    return res


def save_published_snapshot(
    article_id: str,
    slug: str,
    title: str,
    publication_date: str,
    metadata_dict: dict[str, Any],
    html_content: str,
    pdf_bytes: bytes | None = None,
    user: str = "Investment Office",
    change_note: str = "",
) -> int:
    """
    Speichert einen unveränderlichen, versionierten Publikations-Snapshot in MSSQL (io_published_snapshots).
    - Ermittelt die nächste Versionsnummer für diesen Artikel (1, 2, 3...)
    - Deaktiviert bisherige aktive Snapshots dieses Artikels (is_active = False)
    - Legt den neuen Snapshot als is_active = True an
    Gibt die vergebene Versionsnummer zurück.
    """
    meta_json = json.dumps(metadata_dict, ensure_ascii=False)
    with get_db_session() as session:
        # Sicherstellen, dass der Artikel in io_articles existiert (auch bei isolierten Tests)
        art = session.get(ArticleModel, article_id)
        if not art:
            art = ArticleModel(
                id=article_id,
                title=title,
                publication_date=publication_date or "",
                status="published",
                updated_by=user or "Investment Office",
            )
            session.add(art)
            session.flush()

        # Höchste bisherige Version für diesen Artikel ermitteln
        stmt = select(func.max(PublishedSnapshotModel.version)).where(
            PublishedSnapshotModel.article_id == article_id
        )
        current_max = session.scalar(stmt) or 0
        next_ver = int(current_max) + 1

        # Bisherige aktive Versionen dieses Artikels in einem Bulk-Update deaktivieren
        session.execute(
            update(PublishedSnapshotModel)
            .where(
                PublishedSnapshotModel.article_id == article_id,
                PublishedSnapshotModel.is_active == True,
            )
            .values(is_active=False)
        )

        # Neuen Snapshot anlegen
        new_snap = PublishedSnapshotModel(
            article_id=article_id,
            version=next_ver,
            is_active=True,
            slug=slug,
            title=title,
            publication_date=publication_date or "",
            metadata_json=meta_json,
            html_content=html_content,
            pdf_bytes=pdf_bytes,
            published_by=user or "Investment Office",
            change_note=change_note or ("Initialpublikation" if next_ver == 1 else "Aktualisierte Publikation"),
        )
        session.add(new_snap)
        logger.info(
            f"Published Snapshot für Artikel {article_id} gespeichert (Version {next_ver}, slug: {slug})."
        )
        return next_ver


def deactivate_published_snapshot(article_id: str) -> bool:
    """
    Markiert alle Snapshots eines Artikels als inaktiv (z. B. beim Zurückziehen vom Portal).
    Historische Versionen bleiben im Audit-Archiv erhalten.
    """
    with get_db_session() as session:
        res = session.execute(
            update(PublishedSnapshotModel)
            .where(
                PublishedSnapshotModel.article_id == article_id,
                PublishedSnapshotModel.is_active == True,
            )
            .values(is_active=False)
        )
        return int(res.rowcount or 0) > 0


def get_active_published_snapshots() -> list[dict[str, Any]]:
    """
    Liefert alle aktuell aktiven Snapshots für das Portal, sortiert nach Publikationsdatum absteigend.
    """
    with get_db_session() as session:
        stmt = (
            select(PublishedSnapshotModel)
            .where(PublishedSnapshotModel.is_active == True)
            .order_by(
                desc(PublishedSnapshotModel.publication_date),
                desc(PublishedSnapshotModel.published_at),
            )
        )
        rows = session.scalars(stmt).all()
        result: list[dict[str, Any]] = []
        for r in rows:
            try:
                meta = json.loads(r.metadata_json or "{}")
            except Exception:
                meta = {}
            result.append(
                {
                    "id": r.id,
                    "article_id": r.article_id,
                    "version": r.version,
                    "slug": r.slug,
                    "title": r.title,
                    "publication_date": r.publication_date,
                    "metadata": meta,
                    "html_content": r.html_content,
                    "pdf_bytes": r.pdf_bytes,
                    "published_at": r.published_at.isoformat() if r.published_at else "",
                    "published_by": r.published_by,
                    "change_note": r.change_note,
                }
            )
        return result


def get_active_published_snapshots_metadata() -> list[dict[str, Any]]:
    """
    Liefert die Metadaten aller aktuell aktiven Snapshots ohne HTML-/PDF-Blobs,
    um unnötigen MSSQL-Netzwerktransfer beim Abgleich bereits materialisierter Dateien zu vermeiden.
    """
    with get_db_session() as session:
        stmt = (
            select(
                PublishedSnapshotModel.id,
                PublishedSnapshotModel.article_id,
                PublishedSnapshotModel.version,
                PublishedSnapshotModel.slug,
                PublishedSnapshotModel.title,
                PublishedSnapshotModel.publication_date,
                PublishedSnapshotModel.metadata_json,
                PublishedSnapshotModel.published_at,
                PublishedSnapshotModel.published_by,
                PublishedSnapshotModel.change_note,
                case((PublishedSnapshotModel.pdf_bytes.is_not(None), True), else_=False).label("has_pdf"),
            )
            .where(PublishedSnapshotModel.is_active == True)
            .order_by(
                desc(PublishedSnapshotModel.publication_date),
                desc(PublishedSnapshotModel.published_at),
            )
        )
        rows = session.execute(stmt).all()
        result: list[dict[str, Any]] = []
        for r in rows:
            try:
                meta = json.loads(r.metadata_json or "{}")
            except Exception:
                meta = {}
            result.append(
                {
                    "id": r.id,
                    "article_id": r.article_id,
                    "version": r.version,
                    "slug": r.slug,
                    "title": r.title,
                    "publication_date": r.publication_date,
                    "metadata": meta,
                    "has_pdf": bool(r.has_pdf),
                    "published_at": r.published_at.isoformat() if r.published_at else "",
                    "published_by": r.published_by,
                    "change_note": r.change_note,
                }
            )
        return result


def get_published_snapshot_blobs(
    article_id: str,
    version: int | None = None,
) -> dict[str, Any] | None:
    """Lädt gezielt HTML- und PDF-Blobs für einen einzelnen aktiven (oder versionierten) Snapshot."""
    with get_db_session() as session:
        stmt = select(
            PublishedSnapshotModel.html_content,
            PublishedSnapshotModel.pdf_bytes,
        ).where(PublishedSnapshotModel.article_id == article_id)
        if version is not None:
            stmt = stmt.where(PublishedSnapshotModel.version == version)
        else:
            stmt = stmt.where(PublishedSnapshotModel.is_active == True).order_by(
                desc(PublishedSnapshotModel.version)
            )
        row = session.execute(stmt).first()
        if not row:
            return None
        return {
            "html_content": row.html_content,
            "pdf_bytes": row.pdf_bytes,
        }


def get_published_snapshot_blobs_by_ids(
    article_ids: set[str] | list[str],
) -> dict[str, dict[str, Any]]:
    """Lädt aktive HTML- und PDF-Blobs für mehrere publizierte Artikel gebündelt (MSSQL-chunked)."""
    ids = [str(aid).strip() for aid in article_ids if aid]
    if not ids:
        return {}
    res: dict[str, dict[str, Any]] = {}
    with get_db_session() as session:
        for chunk in _chunked(ids):
            stmt = (
                select(
                    PublishedSnapshotModel.article_id,
                    PublishedSnapshotModel.html_content,
                    PublishedSnapshotModel.pdf_bytes,
                )
                .where(
                    PublishedSnapshotModel.article_id.in_(chunk),
                    PublishedSnapshotModel.is_active == True,
                )
                .order_by(desc(PublishedSnapshotModel.version))
            )
            for row in session.execute(stmt).all():
                if row.article_id not in res:
                    res[row.article_id] = {
                        "html_content": row.html_content,
                        "pdf_bytes": row.pdf_bytes,
                    }
    return res


def get_article_snapshot_history(article_id: str) -> list[dict[str, Any]]:
    """
    Liefert die lückenlose Versionen-Historie aller publizierten Snapshots eines Artikels
    (ohne unnötige HTML-/PDF-Blob-Übertragung).
    """
    with get_db_session() as session:
        stmt = (
            select(
                PublishedSnapshotModel.id,
                PublishedSnapshotModel.article_id,
                PublishedSnapshotModel.version,
                PublishedSnapshotModel.is_active,
                PublishedSnapshotModel.slug,
                PublishedSnapshotModel.title,
                PublishedSnapshotModel.publication_date,
                PublishedSnapshotModel.published_at,
                PublishedSnapshotModel.published_by,
                PublishedSnapshotModel.change_note,
                case((PublishedSnapshotModel.pdf_bytes.is_not(None), True), else_=False).label("has_pdf"),
            )
            .where(PublishedSnapshotModel.article_id == article_id)
            .order_by(desc(PublishedSnapshotModel.version))
        )
        rows = session.execute(stmt).all()
        result: list[dict[str, Any]] = []
        for r in rows:
            result.append(
                {
                    "id": r.id,
                    "article_id": r.article_id,
                    "version": r.version,
                    "is_active": r.is_active,
                    "slug": r.slug,
                    "title": r.title,
                    "publication_date": r.publication_date,
                    "published_at": r.published_at.strftime("%d.%m.%Y %H:%M") if r.published_at else "",
                    "published_at_iso": r.published_at.isoformat() if r.published_at else "",
                    "published_by": r.published_by,
                    "change_note": r.change_note,
                    "has_pdf": bool(r.has_pdf),
                }
            )
        return result


def rollback_to_snapshot(
    article_id: str,
    version: int,
    user: str = "Investment Office",
) -> dict[str, Any]:
    """
    Aktiviert eine frühere publizierte Version eines Artikels wieder als aktive Portal-Version.
    """
    slug: str = ""
    with get_db_session() as session:
        target = session.execute(
            select(PublishedSnapshotModel.id, PublishedSnapshotModel.slug).where(
                PublishedSnapshotModel.article_id == article_id,
                PublishedSnapshotModel.version == version,
            )
        ).first()
        if not target:
            return {"success": False, "error": f"Version {version} für Artikel {article_id} nicht gefunden."}

        session.execute(
            update(PublishedSnapshotModel)
            .where(
                PublishedSnapshotModel.article_id == article_id,
                PublishedSnapshotModel.is_active == True,
            )
            .values(is_active=False)
        )
        session.execute(
            update(PublishedSnapshotModel)
            .where(PublishedSnapshotModel.id == target.id)
            .values(is_active=True)
        )
        session.execute(
            update(ArticleModel)
            .where(ArticleModel.id == article_id)
            .values(live_snapshot_id=target.id)
        )

        slug = target.slug
        record_audit_log(
            session,
            actor_user=user,
            action="rollback_snapshot",
            article_id=article_id,
            details={"version": version, "snapshot_id": target.id, "slug": slug},
        )
        logger.info(f"Rollback für Artikel {article_id}: Version {version} (slug: {slug}) ist nun aktiv.")

    # Portal auf der Festplatte synchronisieren
    from services.portal_publisher import restore_portal_from_snapshots
    res = restore_portal_from_snapshots()
    return {
        "success": True,
        "article_id": article_id,
        "version": version,
        "slug": slug,
        "restored_count": res.get("restored_count", 0),
    }


def save_asset(
    filename: str,
    mime_type: str,
    data: bytes,
    article_id: str | None = None,
    asset_id: str | None = None,
    *,
    allow_overwrite: bool = True,
) -> str:
    """Speichert eine Grafik als Binärobjekt (VARBINARY(MAX)) in der Datenbank."""
    aid = asset_id or f"asset_{uuid.uuid4().hex[:12]}"
    with get_db_session() as session:
        existing = session.get(AssetModel, aid)
        if existing:
            if not allow_overwrite:
                raise PermissionError(
                    f"Asset '{aid}' existiert bereits und darf ohne Bearbeitungsrecht nicht überschrieben werden."
                )
            if existing.article_id != article_id:
                raise PermissionError(
                    f"Asset '{aid}' ist an einen anderen Artikel gebunden und kann nicht überschrieben werden."
                )
            is_media_ver = session.scalars(
                select(MediaVersionModel.id).where(MediaVersionModel.asset_id == aid).limit(1)
            ).first()
            if is_media_ver is not None:
                raise PermissionError(
                    f"Asset '{aid}' ist eine unveränderliche Mediathek-Version und kann nicht überschrieben werden."
                )
            existing.filename = filename
            existing.mime_type = mime_type
            existing.data = data
            existing.article_id = article_id
        else:
            session.add(
                AssetModel(
                    id=aid,
                    article_id=article_id,
                    filename=filename,
                    mime_type=mime_type,
                    data=data,
                )
            )
    return aid


def _filter_accessible_asset_ids(
    session,
    rows: list[AssetModel],
    *,
    article_id: str | None = None,
    user_id: str | None = None,
) -> set[str]:
    """Prüft für geladene Asset-Datensätze die serverseitige Artikelbindung bzw. Mediathek-Freigabe."""
    if not rows:
        return set()
    if article_id is None and user_id is None:
        return {r.id for r in rows}

    row_ids = [r.id for r in rows]
    media_by_asset: dict[str, tuple[str, str | None]] = {}
    for chunk in _chunked(row_ids):
        mv_stmt = (
            select(
                MediaVersionModel.asset_id,
                MediaEntryModel.approval_status,
                MediaEntryModel.origin_article_id,
            )
            .join(MediaEntryModel, MediaEntryModel.id == MediaVersionModel.media_id)
            .where(MediaVersionModel.asset_id.in_(chunk))
        )
        for asset_id_val, approval_status, origin_aid in session.execute(mv_stmt).all():
            media_by_asset[str(asset_id_val)] = (str(approval_status or ""), origin_aid)

    # Benutzer-Berechtigungen einmalig innerhalb der offenen Session laden (vermeidet N+1 DB-Sessions)
    uid = normalize_user_id(user_id) if user_id is not None else ""
    user_allowed_aids: set[str] = set()
    user_is_valid = True
    if user_id is not None:
        if not uid or is_technical_session_user(uid):
            user_is_valid = False
        else:
            role_row = session.get(UserRoleModel, uid)
            if role_row is not None and not bool(role_row.is_active):
                user_is_valid = False
        if user_is_valid:
            candidate_aids = {
                r.article_id or (media_by_asset.get(r.id) or ("", None))[1]
                for r in rows
            }
            candidate_aids = {
                aid for aid in candidate_aids if aid and (article_id is None or aid == article_id)
            }
            for chunk in _chunked(candidate_aids):
                perm_rows = session.scalars(
                    select(ArticlePermissionModel.article_id).where(
                        ArticlePermissionModel.article_id.in_(chunk),
                        ArticlePermissionModel.user_id == uid,
                    )
                ).all()
                user_allowed_aids.update(str(aid) for aid in perm_rows if aid)

    allowed: set[str] = set()
    if user_id is not None and not user_is_valid:
        return allowed

    for r in rows:
        media_info = media_by_asset.get(r.id)
        if media_info is not None and media_info[0] == "approved":
            allowed.add(r.id)
            continue

        # Globale Beispiel-Assets ohne Artikelbindung und ohne Mediathek-Sperre
        if r.article_id is None and media_info is None:
            allowed.add(r.id)
            continue

        # Privates oder widerrufenes Asset: strikt an seinen Artikel gebunden
        bound_aid = r.article_id or (media_info[1] if media_info else None)
        if not bound_aid:
            continue
        if article_id is not None and bound_aid != article_id:
            continue
        if user_id is not None and (not user_is_valid or bound_aid not in user_allowed_aids):
            continue
        allowed.add(r.id)

    return allowed


def get_asset(
    asset_id: str,
    *,
    article_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """Lädt ein Grafik-Asset aus der Datenbank (unter Berücksichtigung von Artikelbindung & Mediathek-Freigabe)."""
    if not asset_id:
        return None
    with get_db_session() as session:
        row = session.get(AssetModel, asset_id)
        if not row:
            return None
        allowed = _filter_accessible_asset_ids(
            session,
            [row],
            article_id=article_id,
            user_id=user_id,
        )
        if row.id not in allowed:
            return None
        return {
            "id": row.id,
            "article_id": row.article_id,
            "filename": row.filename,
            "mime_type": row.mime_type,
            "data": row.data,
        }


def get_assets_by_ids(
    asset_ids: set[str] | list[str],
    *,
    article_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Lädt mehrere Grafik-Assets in einer einzigen SQL-Abfrage (vermeidet N+1 Queries)."""
    cleaned_ids = [aid for aid in set(asset_ids) if aid]
    if not cleaned_ids:
        return {}
    with get_db_session() as session:
        rows: list[AssetModel] = []
        for chunk in _chunked(cleaned_ids):
            rows.extend(session.scalars(select(AssetModel).where(AssetModel.id.in_(chunk))).all())
        allowed = _filter_accessible_asset_ids(
            session,
            rows,
            article_id=article_id,
            user_id=user_id,
        )
        return {
            r.id: {
                "id": r.id,
                "article_id": r.article_id,
                "filename": r.filename,
                "mime_type": r.mime_type,
                "data": r.data,
            }
            for r in rows
            if r.id in allowed
        }


# ============================================================================
# Zeitreihen-Abfragen für `ts_db` (DB-Chart Inhaltsblock)
# ============================================================================


def _coerce_to_date(val: Any) -> date | None:
    """Konvertiert DATE, DATETIME oder Datums-String sicher in ein `datetime.date`-Objekt."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        from services.chart_common import parse_flexible_date

        parsed = parse_flexible_date(s)
        if parsed is not None:
            return parsed
        if len(s) > 10:
            parsed_prefix = parse_flexible_date(s[:10])
            if parsed_prefix is not None:
                return parsed_prefix
        try:
            return datetime.strptime(s[:10], "%m/%d/%Y").date()
        except ValueError:
            return None
    return None


_TICKER_CATALOG_CACHE: list[dict[str, str]] | None = None
_TICKER_CACHE_TS: float = 0.0
_TICKER_CACHE_TTL_SEC: float = 900.0  # 15 Minuten In-Memory-Cache für Tausende Ticker
_TICKER_CACHE_LOCK = threading.Lock()


def _get_cached_ticker_catalog(force_refresh: bool = False) -> list[dict[str, str]]:
    """
    Lädt das Verzeichnis eindeutiger `(ticker, name)`-Paare aus `ts_db` einmalig in den
    Server-Speicher (ohne teure MIN/MAX-Datumsaggregation über Millionen Zeilen).
    Dadurch antwortet die Ticker-Autovervollständigung auch bei Tausenden Tickern in < 1 ms.
    """
    global _TICKER_CATALOG_CACHE, _TICKER_CACHE_TS
    now_ts = time.monotonic()
    if (
        not force_refresh
        and _TICKER_CATALOG_CACHE is not None
        and (now_ts - _TICKER_CACHE_TS) < _TICKER_CACHE_TTL_SEC
    ):
        return _TICKER_CATALOG_CACHE

    with _TICKER_CACHE_LOCK:
        now_ts = time.monotonic()
        if (
            not force_refresh
            and _TICKER_CATALOG_CACHE is not None
            and (now_ts - _TICKER_CACHE_TS) < _TICKER_CACHE_TTL_SEC
        ):
            return _TICKER_CATALOG_CACHE

        try:
            with get_db_session() as session:
                stmt = select(TimeSeriesModel.ticker, TimeSeriesModel.name).distinct()
                rows = session.execute(stmt).all()
                by_upper: dict[str, dict[str, str]] = {}
                for r in rows:
                    if not r.ticker:
                        continue
                    t_clean = str(r.ticker).strip()
                    if not t_clean:
                        continue
                    u_key = t_clean.upper()
                    n_clean = str(r.name or "").strip()
                    if u_key not in by_upper or (not by_upper[u_key]["name"] and n_clean):
                        by_upper[u_key] = {
                            "ticker": t_clean,
                            "name": n_clean or t_clean,
                            "_t_upper": u_key,
                            "_n_upper": (n_clean or t_clean).upper(),
                        }
                catalog = sorted(by_upper.values(), key=lambda x: x["_t_upper"])
                _TICKER_CATALOG_CACHE = catalog
                _TICKER_CACHE_TS = now_ts
                return catalog
        except Exception:
            return _TICKER_CATALOG_CACHE or []


def search_tickers(query: str = "", limit: int = 15) -> list[dict[str, str]]:
    """
    Durchsucht den In-Memory-Ticker-Katalog nach Ticker-Kürzel oder Zeitreihen-Namen
    und gibt maximal `limit` Treffer zurück (Präfix-Treffer zuerst, dann Teilstring-Treffer).
    """
    catalog = _get_cached_ticker_catalog()
    q = (query or "").strip().upper()
    max_items = max(1, min(50, int(limit or 15)))

    if not q:
        return [{"ticker": it["ticker"], "name": it["name"]} for it in catalog[:max_items]]

    prefix_matches: list[dict[str, str]] = []
    ticker_sub_matches: list[dict[str, str]] = []
    name_sub_matches: list[dict[str, str]] = []

    for it in catalog:
        tu = it["_t_upper"]
        nu = it["_n_upper"]
        if tu.startswith(q):
            prefix_matches.append({"ticker": it["ticker"], "name": it["name"]})
            if len(prefix_matches) >= max_items:
                break
        elif q in tu:
            if len(prefix_matches) + len(ticker_sub_matches) < max_items:
                ticker_sub_matches.append({"ticker": it["ticker"], "name": it["name"]})
        elif q in nu:
            if len(prefix_matches) + len(ticker_sub_matches) + len(name_sub_matches) < max_items:
                name_sub_matches.append({"ticker": it["ticker"], "name": it["name"]})

    combined = prefix_matches + ticker_sub_matches + name_sub_matches
    return combined[:max_items]


def list_available_tickers(limit: int | None = None) -> list[dict[str, Any]]:
    """
    Liefert Ticker samt Namen aus dem schnellen Katalog-Cache.
    """
    catalog = _get_cached_ticker_catalog()
    items = catalog if limit is None else catalog[: max(1, int(limit))]
    return [{"ticker": it["ticker"], "name": it["name"]} for it in items]


def query_timeseries_data(
    tickers: list[str],
    start_date: str | date | None = None,
    end_date: str | date | None = None,
) -> dict[str, dict[str, Any]]:
    """
    Liest Zeitreihen aus `ts_db` (Spalten: ticker, date, name, value) im Long-Format.
    Gibt ein Dictionary zurück, indiziert über den angefragten Ticker (Case-Insensitive Match):
    `{ "SMI": {"ticker": "SMI", "name": "Swiss Market Index (SMI)", "points": [(date, float), ...]} }`
    Unterstützt start_date und end_date zur exakten Stichtags-Begrenzung.
    """
    cleaned = [t.strip() for t in tickers if t and str(t).strip()]
    if not cleaned:
        return {}

    upper_map = {t.upper(): t for t in cleaned}
    start_dt = _coerce_to_date(start_date)
    end_dt = _coerce_to_date(end_date)
    if start_dt is not None and end_dt is not None and start_dt > end_dt:
        return {}
    # MSSQL DATETIME/DATE-Kompatibilität: historische Werte vor 1753 vermeiden
    if start_dt is not None and start_dt < date(1753, 1, 1):
        start_dt = date(1753, 1, 1)
    if end_dt is not None and end_dt < date(1753, 1, 1):
        return {}

    # Exakte DB-Ticker-Namen aus dem In-Memory-Katalog auflösen für direkten Index-Seek auf (ticker, date)
    canonical_tickers: list[str] = []
    unknown_uppers: list[str] = []
    catalog = _get_cached_ticker_catalog()
    if catalog:
        catalog_upper_to_exact = {it["_t_upper"]: it["ticker"] for it in catalog}
        for u in upper_map:
            if u in catalog_upper_to_exact:
                canonical_tickers.append(catalog_upper_to_exact[u])
            else:
                unknown_uppers.append(u)
    else:
        unknown_uppers = list(upper_map.keys())

    result: dict[str, dict[str, Any]] = {}
    with get_db_session() as session:
        rows = []
        try:
            def _run_ts_query(filter_expr):
                stmt = select(
                    TimeSeriesModel.ticker,
                    TimeSeriesModel.date,
                    TimeSeriesModel.name,
                    TimeSeriesModel.value,
                ).where(filter_expr)
                if start_dt is not None:
                    stmt = stmt.where(TimeSeriesModel.date >= start_dt)
                if end_dt is not None:
                    stmt = stmt.where(TimeSeriesModel.date <= end_dt)
                stmt = stmt.order_by(TimeSeriesModel.date.asc())
                return session.execute(stmt).all()

            for chunk in _chunked(canonical_tickers, 1000):
                rows.extend(_run_ts_query(TimeSeriesModel.ticker.in_(chunk)))
            for chunk in _chunked(unknown_uppers, 1000):
                rows.extend(_run_ts_query(func.upper(TimeSeriesModel.ticker).in_(chunk)))
        except Exception as exc:
            logger.warning(f"Zeitreihen-Abfrage fehlgeschlagen (start={start_dt}, end={end_dt}): {exc}")
            return {}

        by_upper: dict[str, dict[date, float]] = {}
        meta_by_upper: dict[str, tuple[str, str]] = {}

        for r in rows:
            if not r.ticker or r.value is None:
                continue
            try:
                fval = float(r.value)
                if math.isnan(fval) or math.isinf(fval):
                    continue
            except (TypeError, ValueError):
                continue

            dt = _coerce_to_date(r.date)
            if dt is None:
                continue
            if start_dt is not None and dt < start_dt:
                continue
            if end_dt is not None and dt > end_dt:
                continue

            u_key = str(r.ticker).strip().upper()
            if u_key not in by_upper:
                by_upper[u_key] = {}
                meta_by_upper[u_key] = (str(r.ticker).strip(), str(r.name or "").strip())
            elif not meta_by_upper[u_key][1] and r.name:
                meta_by_upper[u_key] = (meta_by_upper[u_key][0], str(r.name).strip())

            by_upper[u_key][dt] = fval

        for u_key, req_ticker in upper_map.items():
            if u_key in by_upper and by_upper[u_key]:
                db_ticker, db_name = meta_by_upper[u_key]
                sorted_pts = sorted(by_upper[u_key].items(), key=lambda x: x[0])
                result[req_ticker] = {
                    "ticker": db_ticker,
                    "name": db_name or db_ticker,
                    "points": sorted_pts,
                }
                result[u_key] = result[req_ticker]

    return result


def query_latest_timeseries_values(
    tickers: list[str],
    max_date: str | date | None = None,
) -> dict[str, dict[str, Any]]:
    """
    Liest pro Ticker ausschließlich den letzten verfügbaren gültigen Wert aus `ts_db`.
    Ist `max_date` gesetzt (z.B. Publikationsdatum bei publizierten Artikeln), wird der
    letzte Wert mit `date <= max_date` zurückgegeben. Bei Entwürfen (`max_date=None`)
    wird der tatsächlich jüngste Wert in `ts_db` geladen.
    """
    cleaned = [t.strip() for t in tickers if t and str(t).strip()]
    if not cleaned:
        return {}

    upper_map = {t.upper(): t for t in cleaned}
    max_dt = _coerce_to_date(max_date)
    if max_dt is not None and max_dt < date(1753, 1, 1):
        return {}

    canonical_tickers: list[str] = []
    unknown_uppers: list[str] = []
    catalog = _get_cached_ticker_catalog()
    if catalog:
        catalog_upper_to_exact = {it["_t_upper"]: it["ticker"] for it in catalog}
        for u in upper_map:
            if u in catalog_upper_to_exact:
                canonical_tickers.append(catalog_upper_to_exact[u])
            else:
                unknown_uppers.append(u)
    else:
        unknown_uppers = list(upper_map.keys())

    result: dict[str, dict[str, Any]] = {}
    with get_db_session() as session:
        rn_col = (
            func.row_number()
            .over(
                partition_by=TimeSeriesModel.ticker,
                order_by=TimeSeriesModel.date.desc(),
            )
            .label("rn")
        )

        def _run_latest_query(filter_expr):
            base_stmt = select(
                TimeSeriesModel.ticker.label("ticker"),
                TimeSeriesModel.date.label("date"),
                TimeSeriesModel.name.label("name"),
                TimeSeriesModel.value.label("value"),
                rn_col,
            ).where(TimeSeriesModel.value.is_not(None), filter_expr)
            if max_dt is not None:
                base_stmt = base_stmt.where(TimeSeriesModel.date <= max_dt)
            subq = base_stmt.subquery()
            stmt = select(
                subq.c.ticker,
                subq.c.date,
                subq.c.name,
                subq.c.value,
            ).where(subq.c.rn == 1)
            return session.execute(stmt).all()

        rows = []
        try:
            for chunk in _chunked(canonical_tickers, 1000):
                rows.extend(_run_latest_query(TimeSeriesModel.ticker.in_(chunk)))
            for chunk in _chunked(unknown_uppers, 1000):
                rows.extend(_run_latest_query(func.upper(TimeSeriesModel.ticker).in_(chunk)))
        except Exception as exc:
            logger.warning(f"Latest-Wert-Abfrage fehlgeschlagen (max_date={max_dt}): {exc}")
            return {}

        for r in rows:
            if not r.ticker or r.value is None:
                continue
            try:
                fval = float(r.value)
                if math.isnan(fval) or math.isinf(fval):
                    continue
            except (TypeError, ValueError):
                continue

            dt = _coerce_to_date(r.date)
            if dt is None:
                continue
            if max_dt is not None and dt > max_dt:
                continue

            db_ticker = str(r.ticker).strip()
            db_name = str(r.name or "").strip() or db_ticker
            u_key = db_ticker.upper()
            req_ticker = upper_map.get(u_key, db_ticker)
            entry = {
                "ticker": db_ticker,
                "name": db_name,
                "date": dt,
                "value": fval,
            }
            result[req_ticker] = entry
            result[u_key] = entry

    return result


def _seed_sample_timeseries() -> None:
    """Befüllt `ts_db` mit realistischen Beispiel-Zeitreihen, falls die Tabelle noch leer ist."""
    with get_db_session() as session:
        existing_row = session.execute(select(TimeSeriesModel.ticker).limit(1)).first()
        if existing_row is not None:
            return

        # Quartals-Stichtage von Q1 2021 bis Q4 2026 (24 Quartale)
        quarter_dates = [
            date(2021, 3, 31), date(2021, 6, 30), date(2021, 9, 30), date(2021, 12, 31),
            date(2022, 3, 31), date(2022, 6, 30), date(2022, 9, 30), date(2022, 12, 31),
            date(2023, 3, 31), date(2023, 6, 30), date(2023, 9, 30), date(2023, 12, 31),
            date(2024, 3, 31), date(2024, 6, 30), date(2024, 9, 30), date(2024, 12, 31),
            date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31),
            date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30), date(2026, 11, 5),
        ]

        series_catalog = [
            (
                "SNB_RATE",
                "SNB Leitzins (CHF)",
                [
                    -0.75, -0.75, -0.75, -0.75,
                    -0.75, -0.25, 0.50, 1.00,
                    1.50, 1.75, 1.75, 1.75,
                    1.50, 1.25, 1.00, 0.50,
                    0.25, 0.00, 0.00, 0.00,
                    0.00, 0.00, 0.00, 0.00,
                ],
            ),
            (
                "ECB_RATE",
                "EZB Einlagesatz (EUR)",
                [
                    -0.50, -0.50, -0.50, -0.50,
                    -0.50, -0.50, 0.75, 2.00,
                    3.00, 3.50, 4.00, 4.00,
                    4.00, 3.75, 3.50, 3.00,
                    2.50, 2.25, 2.00, 2.00,
                    1.75, 1.75, 1.75, 1.75,
                ],
            ),
            (
                "FED_RATE",
                "US Fed Funds Rate (USD)",
                [
                    0.25, 0.25, 0.25, 0.25,
                    0.50, 1.75, 3.25, 4.50,
                    5.00, 5.25, 5.50, 5.50,
                    5.50, 5.50, 5.00, 4.50,
                    4.25, 4.00, 3.75, 3.50,
                    3.25, 3.25, 3.00, 3.00,
                ],
            ),
            (
                "SMI",
                "Swiss Market Index (SMI)",
                [
                    11047, 11942, 11642, 12875,
                    12161, 10741, 10267, 10729,
                    11106, 11280, 10963, 11138,
                    11730, 11993, 12168, 11850,
                    12340, 12580, 12410, 12790,
                    13020, 13180, 13350, 13490,
                ],
            ),
            (
                "SP500",
                "S&P 500 Index",
                [
                    3972, 4297, 4307, 4766,
                    4530, 3785, 3585, 3839,
                    4109, 4450, 4288, 4769,
                    5254, 5460, 5762, 5910,
                    6020, 6150, 6080, 6290,
                    6410, 6520, 6610, 6695,
                ],
            ),
            (
                "STOXX600",
                "STOXX Europe 600",
                [
                    429, 452, 454, 487,
                    455, 407, 387, 424,
                    457, 461, 450, 479,
                    512, 511, 522, 515,
                    534, 546, 540, 558,
                    569, 575, 582, 588,
                ],
            ),
            (
                "CH_10Y",
                "Eidgenossen 10J Rendite (%)",
                [
                    -0.28, -0.22, -0.15, -0.13,
                    0.62, 1.18, 1.24, 1.58,
                    1.19, 0.96, 1.09, 0.70,
                    0.68, 0.58, 0.42, 0.35,
                    0.44, 0.48, 0.45, 0.50,
                    0.52, 0.55, 0.54, 0.56,
                ],
            ),
            (
                "CH_CPI",
                "Inflation Schweiz YoY (%)",
                [
                    -0.2, 0.6, 0.9, 1.5,
                    2.4, 3.4, 3.3, 2.8,
                    2.9, 1.7, 1.7, 1.7,
                    1.0, 1.3, 0.8, 0.7,
                    0.6, 0.7, 0.8, 0.8,
                    0.9, 0.8, 0.8, 0.7,
                ],
            ),
            (
                "CH_GDP",
                "BIP-Wachstum Schweiz QoQ (%)",
                [
                    -0.3, 1.8, 1.5, 0.4,
                    0.5, 0.3, 0.2, 0.0,
                    0.3, -0.1, 0.3, 0.3,
                    0.5, 0.7, 0.4, 0.3,
                    0.4, 0.5, 0.4, 0.5,
                    0.4, 0.5, 0.4, 0.5,
                ],
            ),
            (
                "EPS_CH",
                "Gewinnbeitrag Schweiz (CHF Mrd.)",
                [
                    12.4, 13.8, 13.2, 14.1,
                    13.5, 12.9, 12.4, 13.0,
                    13.8, 14.2, 14.0, 14.5,
                    15.1, 15.6, 15.8, 16.2,
                    16.5, 17.0, 16.8, 17.4,
                    17.9, 18.3, 18.6, 19.0,
                ],
            ),
            (
                "EPS_US",
                "Gewinnbeitrag USA (CHF Mrd.)",
                [
                    18.0, 19.5, 20.1, 21.4,
                    20.2, 18.8, 18.1, 19.0,
                    20.4, 21.6, 22.0, 23.1,
                    24.5, 25.4, 26.2, 27.0,
                    27.8, 28.5, 28.1, 29.4,
                    30.2, 31.0, 31.8, 32.5,
                ],
            ),
            (
                "EPS_EU",
                "Gewinnbeitrag Europa (CHF Mrd.)",
                [
                    9.2, 10.4, 10.1, 10.8,
                    10.0, 9.1, 8.6, 9.3,
                    9.9, 10.2, 9.8, 10.3,
                    10.8, 11.1, 11.0, 11.4,
                    11.7, 12.1, 11.9, 12.4,
                    12.8, 13.1, 13.3, 13.6,
                ],
            ),
        ]

        rows_to_add: list[TimeSeriesModel] = []
        for ticker, name, values in series_catalog:
            for dt, val in zip(quarter_dates, values):
                rows_to_add.append(
                    TimeSeriesModel(
                        ticker=ticker,
                        date=dt,
                        name=name,
                        value=float(val),
                    )
                )
        session.add_all(rows_to_add)


# ============================================================================
# Initialisierung & Beispiel-Publikationen (Seed Data)
# ============================================================================

SAMPLE_SVG_RATES = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 320" width="680" height="320">
  <rect width="680" height="320" fill="#FFFFFF"/>
  <!-- Grid lines -->
  <g stroke="#E2E8F0" stroke-width="1">
    <line x1="55" y1="35" x2="650" y2="35"/>
    <line x1="55" y1="90" x2="650" y2="90"/>
    <line x1="55" y1="145" x2="650" y2="145"/>
    <line x1="55" y1="200" x2="650" y2="200"/>
    <line x1="55" y1="255" x2="650" y2="255"/>
  </g>
  <!-- Y-Axis Labels -->
  <g font-family="Yoga Sans for LUKB Light, Calibri, Arial, sans-serif" font-size="11" fill="#5A687C" text-anchor="end">
    <text x="46" y="39">5.0 %</text>
    <text x="46" y="94">3.75 %</text>
    <text x="46" y="149">2.50 %</text>
    <text x="46" y="204">1.25 %</text>
    <text x="46" y="259">0.00 %</text>
  </g>
  <!-- X-Axis Labels -->
  <g font-family="Yoga Sans for LUKB Light, Calibri, Arial, sans-serif" font-size="11" fill="#5A687C" text-anchor="middle">
    <text x="80" y="280">2022</text>
    <text x="215" y="280">2023</text>
    <text x="350" y="280">2024</text>
    <text x="485" y="280">2025</text>
    <text x="620" y="280">2026 (P)</text>
  </g>
  <!-- Forecast Shaded Area -->
  <rect x="485" y="35" width="165" height="220" fill="#F4F7FA" opacity="0.75"/>
  <line x1="485" y1="35" x2="485" y2="255" stroke="#002855" stroke-dasharray="4,4" stroke-width="1"/>
  <text x="567" y="52" font-family="Yoga Sans for LUKB Medium, Calibri, Arial, sans-serif" font-size="10" fill="#002855" text-anchor="middle">LUKB Prognose</text>
  <!-- Fed Line (Navy) -->
  <polyline fill="none" stroke="#002855" stroke-width="3" points="80,235 150,140 215,50 290,42 350,55 420,95 485,125 555,142 620,152"/>
  <!-- ECB Line (Cyan) -->
  <polyline fill="none" stroke="#009FE3" stroke-width="3" points="80,255 150,190 215,90 290,78 350,105 420,145 485,168 555,178 620,182"/>
  <!-- SNB Line (Gold) -->
  <polyline fill="none" stroke="#C59B27" stroke-width="3" points="80,268 150,230 215,180 290,178 350,200 420,222 485,238 555,244 620,244"/>
  <!-- Legend -->
  <g transform="translate(80, 302)" font-family="Yoga Sans for LUKB Medium, Calibri, Arial, sans-serif" font-size="11" fill="#1A2433">
    <line x1="0" y1="-4" x2="22" y2="-4" stroke="#002855" stroke-width="3"/>
    <text x="28" y="0">US Fed Funds Rate</text>
    <line x1="170" y1="-4" x2="192" y2="-4" stroke="#009FE3" stroke-width="3"/>
    <text x="198" y="0">EZB Einlagesatz</text>
    <line x1="330" y1="-4" x2="352" y2="-4" stroke="#C59B27" stroke-width="3"/>
    <text x="358" y="0">SNB Leitzins (CHF)</text>
  </g>
</svg>"""

SAMPLE_SVG_EQUITY = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 300" width="680" height="300">
  <rect width="680" height="300" fill="#FFFFFF"/>
  <g stroke="#E2E8F0" stroke-width="1">
    <line x1="60" y1="30" x2="640" y2="30"/>
    <line x1="60" y1="85" x2="640" y2="85"/>
    <line x1="60" y1="140" x2="640" y2="140"/>
    <line x1="60" y1="195" x2="640" y2="195"/>
    <line x1="60" y1="250" x2="640" y2="250"/>
  </g>
  <g font-family="Yoga Sans for LUKB Light, Calibri, Arial, sans-serif" font-size="11" fill="#5A687C" text-anchor="end">
    <text x="50" y="34">125</text>
    <text x="50" y="89">115</text>
    <text x="50" y="144">105</text>
    <text x="50" y="199">95</text>
    <text x="50" y="254">85</text>
  </g>
  <!-- Bar chart sectors -->
  <g font-family="Yoga Sans for LUKB Medium, Calibri, Arial, sans-serif" font-size="11" fill="#1A2433" text-anchor="middle">
    <rect x="95" y="62" width="65" height="188" fill="#002855" rx="2"/>
    <text x="127" y="54" fill="#002855">+14.2 %</text>
    <text x="127" y="272">Industrie CH</text>

    <rect x="205" y="84" width="65" height="166" fill="#005A9C" rx="2"/>
    <text x="237" y="76" fill="#005A9C">+11.8 %</text>
    <text x="237" y="272">Finanzwerte</text>

    <rect x="315" y="98" width="65" height="152" fill="#009FE3" rx="2"/>
    <text x="347" y="90" fill="#009FE3">+9.6 %</text>
    <text x="347" y="272">Gesundheit</text>

    <rect x="425" y="125" width="65" height="125" fill="#6482A6" rx="2"/>
    <text x="457" y="117" fill="#5A687C">+6.4 %</text>
    <text x="457" y="272">Basiskonsum</text>

    <rect x="535" y="75" width="65" height="175" fill="#C59B27" rx="2"/>
    <text x="567" y="67" fill="#9A7615">+12.9 %</text>
    <text x="567" y="272">SMI Dividenden</text>
  </g>
</svg>"""


def _ensure_schema_columns() -> None:
    """Ergänzt nachträglich hinzugekommene Spalten in bestehenden Datenbanken (SQLite & MSSQL)."""
    try:
        from sqlalchemy import inspect, text

        with engine.connect() as conn:
            def _exec_ddl(sql_str: str) -> None:
                try:
                    conn.execute(text(sql_str))
                    conn.commit()
                except Exception as col_exc:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    logger.warning("Schema-DDL übersprungen (%s): %s", sql_str, col_exc)

            inspector = inspect(conn)
            if "io_articles" in inspector.get_table_names():
                cols = {c["name"] for c in inspector.get_columns("io_articles")}
                if "header_series" not in cols:
                    _exec_ddl(
                        "ALTER TABLE io_articles ADD COLUMN header_series VARCHAR(200) NOT NULL DEFAULT 'Investment Office News'"
                        if engine.dialect.name == "sqlite"
                        else "ALTER TABLE io_articles ADD header_series NVARCHAR(200) NOT NULL DEFAULT 'Investment Office News'"
                    )
                if "tags_json" not in cols:
                    _exec_ddl(
                        "ALTER TABLE io_articles ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]'"
                        if engine.dialect.name == "sqlite"
                        else "ALTER TABLE io_articles ADD tags_json NVARCHAR(MAX) NOT NULL DEFAULT '[]'"
                    )
                if "version" not in cols:
                    _exec_ddl(
                        "ALTER TABLE io_articles ADD COLUMN version INTEGER NOT NULL DEFAULT 1"
                        if engine.dialect.name == "sqlite"
                        else "ALTER TABLE io_articles ADD version INT NOT NULL DEFAULT 1"
                    )
                extra_article_cols = {
                    "submitted_revision_id": "INTEGER NULL",
                    "submitted_by": ("VARCHAR(150) NULL" if engine.dialect.name == "sqlite" else "NVARCHAR(150) NULL"),
                    "approved_revision_id": "INTEGER NULL",
                    "approved_by": ("VARCHAR(150) NULL" if engine.dialect.name == "sqlite" else "NVARCHAR(150) NULL"),
                    "approved_at": ("DATETIME NULL" if engine.dialect.name == "sqlite" else "DATETIMEOFFSET NULL"),
                    "live_snapshot_id": "INTEGER NULL",
                    "content_hash": ("VARCHAR(64) NULL" if engine.dialect.name == "sqlite" else "NVARCHAR(64) NULL"),
                }
                add_kw = "COLUMN " if engine.dialect.name == "sqlite" else ""
                for col_name, col_def in extra_article_cols.items():
                    if col_name not in cols:
                        _exec_ddl(f"ALTER TABLE io_articles ADD {add_kw}{col_name} {col_def}")
            if "io_published_snapshots" in inspector.get_table_names():
                snap_cols = {c["name"] for c in inspector.get_columns("io_published_snapshots")}
                extra_snap_cols = {
                    "revision_id": "INTEGER NULL",
                    "content_hash": ("VARCHAR(64) NULL" if engine.dialect.name == "sqlite" else "NVARCHAR(64) NULL"),
                    "html_sha256": ("VARCHAR(64) NULL" if engine.dialect.name == "sqlite" else "NVARCHAR(64) NULL"),
                    "pdf_sha256": ("VARCHAR(64) NULL" if engine.dialect.name == "sqlite" else "NVARCHAR(64) NULL"),
                }
                add_kw = "COLUMN " if engine.dialect.name == "sqlite" else ""
                for col_name, col_def in extra_snap_cols.items():
                    if col_name not in snap_cols:
                        _exec_ddl(f"ALTER TABLE io_published_snapshots ADD {add_kw}{col_name} {col_def}")
            if "io_user_roles" in inspector.get_table_names():
                role_cols = {c["name"] for c in inspector.get_columns("io_user_roles")}
                if "is_active" not in role_cols:
                    _exec_ddl(
                        "ALTER TABLE io_user_roles ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"
                        if engine.dialect.name == "sqlite"
                        else "ALTER TABLE io_user_roles ADD is_active BIT NOT NULL DEFAULT 1"
                    )
    except Exception as exc:
        logger.warning("Schema-Migration io_articles übersprungen: %s", exc)


def _ensure_local_dev_article_ownership() -> None:
    """Ordnet im lokalen Dev-Modus (ohne Connect) unzugewiesene Bestandsartikel dem LOCAL_DEV_USER zu."""
    from config import LOCAL_DEV_USER, is_connect_environment

    if is_connect_environment() or is_technical_session_user(LOCAL_DEV_USER):
        return
    with get_db_session() as session:
        assigned_ids = {
            str(aid)
            for aid in session.scalars(select(ArticlePermissionModel.article_id).distinct()).all()
            if aid
        }
        unassigned_ids = session.scalars(
            select(ArticleModel.id).where(ArticleModel.status != "archived")
        ).all()
        for aid in unassigned_ids:
            if str(aid) not in assigned_ids:
                session.add(
                    ArticlePermissionModel(
                        article_id=str(aid),
                        user_id=LOCAL_DEV_USER,
                        role="owner",
                        granted_by="system_local_dev",
                    )
                )


def init_db_and_seed() -> None:
    """Erstellt alle MSSQL/SQLAlchemy-Tabellen und legt initiale Beispielartikel an, falls leer."""
    Base.metadata.create_all(bind=engine)
    _ensure_schema_columns()
    _seed_sample_timeseries()

    # Lege Beispiel-Assets an, falls noch nicht vorhanden
    existing_sample_assets = get_assets_by_ids(["asset_sample_rates", "asset_sample_equity"])
    if "asset_sample_rates" not in existing_sample_assets:
        save_asset(
            filename="lukb_leitzinsen_vergleich.svg",
            mime_type="image/svg+xml",
            data=SAMPLE_SVG_RATES.encode("utf-8"),
            asset_id="asset_sample_rates",
        )
    if "asset_sample_equity" not in existing_sample_assets:
        save_asset(
            filename="lukb_schweizer_sektoren.svg",
            mime_type="image/svg+xml",
            data=SAMPLE_SVG_EQUITY.encode("utf-8"),
            asset_id="asset_sample_equity",
        )

    has_existing = False
    has_factsheet = False
    with get_db_session() as session:
        all_rows = session.execute(
            select(
                ArticleModel.id,
                ArticleModel.template_id,
                ArticleModel.disclaimer,
            ).where(ArticleModel.status != "archived")
        ).all()
        if all_rows:
            has_existing = True
            has_factsheet = any((row.template_id or "") == "factsheet" for row in all_rows)
            empty_ids = [
                str(aid)
                for aid in session.scalars(
                    select(ArticleModel.id).where(
                        ArticleModel.status != "archived",
                        or_(ArticleModel.blocks_json == "", ArticleModel.blocks_json == "[]"),
                    )
                ).all()
            ]
            revs_by_aid: dict[str, list[str]] = {}
            if empty_ids:
                for chunk in _chunked(empty_ids):
                    rev_rows = session.execute(
                        select(ArticleRevisionModel.article_id, ArticleRevisionModel.snapshot_json)
                        .where(ArticleRevisionModel.article_id.in_(chunk))
                        .order_by(desc(ArticleRevisionModel.saved_at))
                    ).all()
                    for aid, snap_json in rev_rows:
                        revs_by_aid.setdefault(aid, []).append(snap_json)
            for row in all_rows:
                update_vals: dict[str, Any] = {}
                if not row.disclaimer or row.disclaimer.strip() == LEGACY_LUKB_DISCLAIMER:
                    update_vals["disclaimer"] = DEFAULT_LUKB_DISCLAIMER
                if row.id in revs_by_aid:
                    for snap_json in revs_by_aid[row.id]:
                        try:
                            snap = json.loads(snap_json)
                            if snap.get("blocks"):
                                update_vals["blocks_json"] = json.dumps(snap["blocks"], ensure_ascii=False)
                                break
                        except Exception:
                            pass
                if update_vals:
                    session.execute(
                        update(ArticleModel).where(ArticleModel.id == row.id).values(**update_vals)
                    )

    if has_existing:
        if not has_factsheet:
            factsheet_json_path = TEMPLATES_DIR / "factsheet" / "default_article.json"
            if factsheet_json_path.exists():
                try:
                    raw_data = json.loads(factsheet_json_path.read_text(encoding="utf-8"))
                    fs_doc = ArticleDocument.model_validate(raw_data)
                    fs_doc.id = "art-lukb-factsheet-expert-ertrag"
                    fs_doc.status = "published"
                    save_article(
                        fs_doc,
                        user="LUKB Expert Fondsleitung AG",
                        create_revision=True,
                        revision_note="Initiales Factsheet Expert-Ertrag",
                        assign_creator_ownership=False,
                    )
                except Exception as exc:
                    logger.warning(f"Factsheet seed fehlgeschlagen: {exc}")
        _ensure_local_dev_article_ownership()
        return

    # Beispiel-Artikel 1: Investment Focus (2-spaltiges Flaggschiff-Layout)
    art1 = ArticleDocument(
        id="art-lukb-focus-2026-q4",
        template_id="investment_focus",
        status="published",
        metadata=ArticleMetadata(
            title="Zinswende und Schweizer Qualitätsaktien im Fokus",
            subtitle="Anlagepolitik & Marktausblick — 4. Quartal 2026",
            lead=(
                "Das globale Wachstum stabilisiert sich auf moderatem Niveau, während das tiefere Zinsumfeld "
                "in der Schweiz dividendenstarke Qualitätsaktien und erstklassige Unternehmensanleihen "
                "gegenüber Liquidität deutlich begünstigt."
            ),
            publication_date="2026-11-05",
            category="Anlagepolitik & Märkte",
            authors=[
                AuthorItem(name="Titel Vorname Name", role="Chief Investment Officer"),
                AuthorItem(name="Sabine Lustenberger, CFA", role="Leiterin Aktienanalyse"),
            ],
        ),
        blocks=[
            {
                "id": "blk_intro_callout",
                "type": "callout",
                "title": "Kernaussagen des Anlageausschusses",
                "html": (
                    "<ul>"
                    "<li><strong>Geldpolitik:</strong> Die Schweizerische Nationalbank (SNB) hält das Zinsniveau "
                    "nahe null, wodurch reale Renditen auf Kontoguthaben negativ bleiben.</li>"
                    "<li><strong>Aktienquote:</strong> Wir bestätigen unser Übergewicht in Schweizer Qualitäts- "
                    "und Dividendentiteln mit hoher Preissetzungsmacht.</li>"
                    "<li><strong>Obligationen:</strong> Mittlere Laufzeiten (5 bis 7 Jahre) bieten das attraktivste "
                    "Risiko-Ertrags-Profil in Schweizer Franken.</li>"
                    "</ul>"
                ),
            },
            {
                "id": "blk_h1_macro",
                "type": "heading",
                "level": 1,
                "text": "Geldpolitisches Umfeld: Stabilisierung auf tieferem Niveau",
            },
            {
                "id": "blk_p1_macro",
                "type": "richtext",
                "html": (
                    "<p>Nach dem ausgeprägten Zinssenkungszyklus der vergangenen Quartale befinden sich die "
                    "grossen Notenbanken in einer Phase der geldpolitischen Feinjustierung. In der Schweiz liegt "
                    "die Teuerung weiterhin komfortabel im Zielband der SNB unterhalb von 1,0 Prozent. Für "
                    "Anlegerinnen und Anleger bedeutet dies, dass kurzfristige Geldmarktanlagen kaum noch "
                    "nominale Erträge abwerfen.</p>"
                    "<p>In den USA und der Eurozone nähern sich die Leitzinsen schrittweise dem neutralen "
                    "Gleichgewichtszins an. Davon profitieren insbesondere Unternehmen mit solider Bilanzstruktur "
                    "und planbaren Cashflows.</p>"
                ),
            },
            {
                "id": "blk_fig_rates",
                "type": "figure",
                "title": "Leitzinsentwicklung im internationalen Vergleich",
                "subtitle": "Leitzinsen von Fed, EZB und SNB in Prozent (ab Q4 2025 Prognose LUKB)",
                "source": "Quelle: Bloomberg, SNB, LUKB Investment Office",
                "asset_id": "asset_sample_rates",
                "layout": "column",
            },
            {
                "id": "blk_h1_alloc",
                "type": "heading",
                "level": 1,
                "text": "Taktische Positionierung im Portfolio",
            },
            {
                "id": "blk_p2_alloc",
                "type": "richtext",
                "html": (
                    "<p>Im Rahmen unserer jüngsten Sitzung des Anlageausschusses haben wir die "
                    "Übergewichtung in Schweizer Aktien zulasten der Liquiditätsquote um weitere 1,5 Prozentpunkte "
                    "ausgebaut. Zyklische Industriewerte mit globaler Nischenführerschaft sowie defensive "
                    "Dividendentitel weisen für 2027 ein attraktives Gewinnwachstum von rund 8 Prozent auf.</p>"
                ),
            },
            {
                "id": "blk_tbl_taa",
                "type": "table",
                "title": "Taktische Asset Allocation (Ausgewogenes Mandat CHF)",
                "subtitle": "Aktuelle Gewichtung im Vergleich zur strategischen Benchmark",
                "source": "Quelle: LUKB Anlageausschuss, Stand November 2026",
                "layout": "full",
                "highlight_last_row": True,
                "columns": [
                    {"field": "asset", "title": "Anlageklasse", "align": "left"},
                    {"field": "saa", "title": "Strategisch (SAA)", "align": "right"},
                    {"field": "taa", "title": "Taktisch (TAA)", "align": "right"},
                    {"field": "diff", "title": "Abweichung", "align": "right"},
                    {"field": "view", "title": "Einschätzung", "align": "center"},
                ],
                "rows": [
                    {
                        "asset": "Liquidität & Geldmarkt",
                        "saa": "5.0 %",
                        "taa": "2.5 %",
                        "diff": "-2.5 %",
                        "view": "Untergewicht",
                    },
                    {
                        "asset": "Obligationen CHF & Global (Hedged)",
                        "saa": "38.0 %",
                        "taa": "37.5 %",
                        "diff": "-0.5 %",
                        "view": "Neutral",
                    },
                    {
                        "asset": "Aktien Schweiz",
                        "saa": "22.0 %",
                        "taa": "25.0 %",
                        "diff": "+3.0 %",
                        "view": "Übergewicht",
                    },
                    {
                        "asset": "Aktien Welt (Industrie- & Schwellenländer)",
                        "saa": "23.0 %",
                        "taa": "23.0 %",
                        "diff": "0.0 %",
                        "view": "Neutral",
                    },
                    {
                        "asset": "Immobilien Schweiz & Alternative Anlagen",
                        "saa": "12.0 %",
                        "taa": "12.0 %",
                        "diff": "0.0 %",
                        "view": "Neutral",
                    },
                    {
                        "asset": "Gesamtportfolio Mandat Ausgewogen",
                        "saa": "100.0 %",
                        "taa": "100.0 %",
                        "diff": "0.0 %",
                        "view": "Investiert",
                    },
                ],
            },
        ],
    )
    save_article(art1, user="Dr. Reto Krähenbühl", create_revision=True, revision_note="Erstpublikation Q4", assign_creator_ownership=False)

    # Beispiel-Artikel 2: Market Flash (Kompakter 1-Seiter)
    art2 = ArticleDocument(
        id="art-lukb-flash-ch-equities",
        template_id="market_flash",
        status="review",
        metadata=ArticleMetadata(
            title="Schweizer Dividendentitel vor starker Berichtssaison",
            subtitle="Market Flash — Fokus Aktien Schweiz",
            lead=(
                "Trotz eines starken Schweizer Frankens überzeugen heimische Qualitätsunternehmen "
                "mit steigenden operativen Margen und nachhaltigen Ausschüttungsrenditen von über 3,2 Prozent."
            ),
            publication_date="2026-11-04",
            category="Market Flash",
            authors=[
                AuthorItem(name="Sabine Lustenberger, CFA", role="Leiterin Aktienanalyse"),
            ],
        ),
        blocks=[
            {
                "id": "blk_f2_h1",
                "type": "heading",
                "level": 1,
                "text": "Hohe Preissetzungsmacht schützt operative Margen",
            },
            {
                "id": "blk_f2_p1",
                "type": "richtext",
                "html": (
                    "<p>Schweizer Unternehmen aus den Bereichen Spezialchemie, Medizintechnik und "
                    "Versicherungen profitieren von ihrer ausgeprägten Innovationskraft. Währungseffekte "
                    "werden durch globale Produktionsstandorte natürlich abgesichert.</p>"
                ),
            },
            {
                "id": "blk_f2_fig",
                "type": "figure",
                "title": "Gesamtrendite Schweizer Aktiensektoren (Laufendes Jahr)",
                "subtitle": "Indexierte Performance inkl. reinvestierter Dividenden in CHF",
                "source": "Quelle: SIX Swiss Exchange, LUKB Investment Office",
                "asset_id": "asset_sample_equity",
                "layout": "full",
            },
        ],
    )
    save_article(art2, user="Sabine Lustenberger, CFA", create_revision=True, revision_note="Entwurf zur Prüfung", assign_creator_ownership=False)
    _ensure_local_dev_article_ownership()
