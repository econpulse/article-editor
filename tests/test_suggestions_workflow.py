"""
tests/test_suggestions_workflow.py
==================================
Tests für Vorschlagsmodus (Reviewer & Co-Editoren), Diff-Berechnung,
Sichtbarkeitsregeln, selektives Annehmen/Ablehnen, Konflikterkennung und Vorschau-Builder.
"""

from __future__ import annotations

import uuid
import pytest
from sqlalchemy import select

from database.connection import get_db_session
from database.models import ArticleSuggestionModel, AuditLogModel
from database.permissions import (
    ARTICLE_ROLE_CAPABILITIES,
    check_article_permission,
    grant_article_permission,
    has_multiple_collaborators,
    revoke_article_permission,
)
from database.repository import get_article, init_db_and_seed, save_article
from database.suggestions_repo import (
    build_suggestion_preview_doc,
    decide_suggestion_all,
    decide_suggestion_item,
    list_article_suggestions_for_user,
    save_article_suggestion,
    withdraw_article_suggestion,
)
from schemas.article import ArticleDocument, ArticleMetadata
from services.suggestion_diff import SuggestionConflictError, compute_word_diff_html


def _make_sample_article(article_id: str) -> ArticleDocument:
    return ArticleDocument(
        id=article_id,
        template_id="investment_focus",
        status="review",
        metadata=ArticleMetadata(
            title="Ursprünglicher Titel",
            subtitle="Untertitel Alt",
            lead="Einleitender Lead-Text für den Artikel.",
            tags=["Aktien", "Schweiz"],
        ),
        blocks=[
            {"id": "blk_h1", "type": "heading", "level": 2, "text": "Marktausblick"},
            {"id": "blk_p1", "type": "richtext", "html": "<p>Die Konjunktur zeigt sich robust.</p>"},
            {"id": "blk_p2", "type": "richtext", "html": "<p>Zweiter Absatz zum Löschen.</p>"},
        ],
    )


def test_has_multiple_collaborators_ignores_viewers() -> None:
    init_db_and_seed()
    aid = f"art_solo_{uuid.uuid4().hex[:8]}"
    owner_u = f"owner.{uuid.uuid4().hex[:5]}@lukb.ch"
    viewer_u = f"viewer.{uuid.uuid4().hex[:5]}@lukb.ch"
    reviewer_u = f"rev.{uuid.uuid4().hex[:5]}@lukb.ch"

    save_article(_make_sample_article(aid), user=owner_u)
    grant_article_permission(aid, owner_u, "owner", actor_user="system", allow_system=True)
    assert has_multiple_collaborators(aid) is False

    # Ein reiner Viewer zählt nicht als Bearbeiter/Prüfer
    grant_article_permission(aid, viewer_u, "viewer", actor_user=owner_u)
    assert has_multiple_collaborators(aid) is False

    # Sobald ein Reviewer oder Editor hinzukommt -> True
    grant_article_permission(aid, reviewer_u, "reviewer", actor_user=owner_u)
    assert has_multiple_collaborators(aid) is True

    revoke_article_permission(aid, reviewer_u, actor_user=owner_u)
    assert has_multiple_collaborators(aid) is False


def test_role_capabilities_include_suggest() -> None:
    assert "suggest" in ARTICLE_ROLE_CAPABILITIES["owner"]
    assert "suggest" in ARTICLE_ROLE_CAPABILITIES["editor"]
    assert "suggest" in ARTICLE_ROLE_CAPABILITIES["reviewer"]
    assert "edit" not in ARTICLE_ROLE_CAPABILITIES["reviewer"]
    assert "suggest" not in ARTICLE_ROLE_CAPABILITIES["viewer"]


def test_word_diff_html_escaping_and_markers() -> None:
    diff_html = compute_word_diff_html(
        "<p>Die Konjunktur ist <b>schwach</b> &lt;script&gt;.</p>",
        "<p>Die Konjunktur ist sehr robust.</p>",
        is_html=True,
    )
    assert '<del class="lukb-diff-del">' in diff_html
    assert '<ins class="lukb-diff-ins">' in diff_html
    assert "<script>" not in diff_html


def test_suggestion_visibility_and_selective_accept_reject() -> None:
    init_db_and_seed()
    aid = f"art_sug_{uuid.uuid4().hex[:8]}"
    owner_u = f"owner.{uuid.uuid4().hex[:5]}@lukb.ch"
    editor_u = f"editor.{uuid.uuid4().hex[:5]}@lukb.ch"
    rev_a = f"rev.a.{uuid.uuid4().hex[:5]}@lukb.ch"
    rev_b = f"rev.b.{uuid.uuid4().hex[:5]}@lukb.ch"
    viewer_u = f"viewer.{uuid.uuid4().hex[:5]}@lukb.ch"

    base_doc = _make_sample_article(aid)
    save_article(base_doc, user=owner_u)
    grant_article_permission(aid, owner_u, "owner", actor_user="system", allow_system=True)
    grant_article_permission(aid, editor_u, "editor", actor_user=owner_u)
    grant_article_permission(aid, rev_a, "reviewer", actor_user=owner_u)
    grant_article_permission(aid, rev_b, "reviewer", actor_user=owner_u)
    grant_article_permission(aid, viewer_u, "viewer", actor_user=owner_u)

    assert check_article_permission(aid, rev_a, "suggest") is True
    assert check_article_permission(aid, rev_a, "edit") is False
    assert has_multiple_collaborators(aid) is True

    # Reviewer A schlägt Metadaten-Änderung, Text-Änderung, Block-Löschung und neuen Block vor
    prop_a = base_doc.model_copy(deep=True)
    prop_a.metadata.title = "Neuer Titel von Reviewer A"
    prop_a.blocks = [
        {"id": "blk_h1", "type": "heading", "level": 2, "text": "Marktausblick"},
        {"id": "blk_p1", "type": "richtext", "html": "<p>Die Konjunktur zeigt sich sehr dynamisch.</p>"},
        {"id": "blk_new", "type": "richtext", "html": "<p>Neuer Einschub von Reviewer A.</p>"},
    ]
    sug_a = save_article_suggestion(aid, rev_a, "Reviewer A", base_doc, prop_a, comment="Bitte prüfen")
    assert sug_a["open_count"] == 4  # meta:title, blk_p1 (modified), blk_new (added), blk_p2 (deleted)

    # Reviewer B schlägt ebenfalls etwas vor
    prop_b = base_doc.model_copy(deep=True)
    prop_b.metadata.subtitle = "Untertitel von B"
    save_article_suggestion(aid, rev_b, "Reviewer B", base_doc, prop_b)

    # Hauptentwurf in io_articles bleibt völlig unberührt!
    db_doc = get_article(aid)
    assert db_doc is not None
    assert db_doc.metadata.title == "Ursprünglicher Titel"
    assert len(db_doc.blocks) == 3

    # Sichtbarkeitsregel:
    # - Owner & Editor sehen beide Vorschläge
    assert len(list_article_suggestions_for_user(aid, owner_u)) == 2
    assert len(list_article_suggestions_for_user(aid, editor_u)) == 2
    # - Reviewer A sieht NUR seinen eigenen Vorschlag
    vis_a = list_article_suggestions_for_user(aid, rev_a)
    assert len(vis_a) == 1
    assert vis_a[0]["author_user"] == rev_a
    # - Viewer sieht nichts
    assert list_article_suggestions_for_user(aid, viewer_u) == []

    # Reviewer A darf eigene Vorschläge NICHT selbst annehmen
    with pytest.raises(PermissionError):
        decide_suggestion_item(aid, sug_a["id"], "meta:title", "accept", rev_a, "Reviewer A")

    # Vorschau-Toggle liefert Dokument mit allen offenen Änderungen von A
    preview_doc = build_suggestion_preview_doc(aid, sug_a["id"], editor_u)
    assert preview_doc is not None
    assert preview_doc.metadata.title == "Neuer Titel von Reviewer A"
    assert [b["id"] for b in preview_doc.blocks] == ["blk_h1", "blk_p1", "blk_new"]

    # Editor nimmt nur blk_p1 an -> Hauptentwurf wird partiell aktualisiert
    res1 = decide_suggestion_item(aid, sug_a["id"], "block:blk_p1", "accept", editor_u, "Editor")
    assert res1["doc"].blocks[1]["html"] == "<p>Die Konjunktur zeigt sich sehr dynamisch.</p>"
    assert res1["doc"].metadata.title == "Ursprünglicher Titel"  # noch nicht angenommen
    assert res1["suggestion"]["status"] == "partially_resolved"
    assert res1["suggestion"]["open_count"] == 3

    # Editor lehnt meta:title ab
    res2 = decide_suggestion_item(aid, sug_a["id"], "meta:title", "reject", editor_u, "Editor")
    assert res2["doc"].metadata.title == "Ursprünglicher Titel"
    assert res2["suggestion"]["open_count"] == 2

    # Editor nimmt die restlichen 2 (blk_new + blk_p2 delete) gesammelt an
    res3 = decide_suggestion_all(aid, sug_a["id"], "accept_all", editor_u, "Editor")
    assert [b["id"] for b in res3["doc"].blocks] == ["blk_h1", "blk_p1", "blk_new"]
    assert res3["suggestion"]["open_count"] == 0
    assert res3["suggestion"]["status"] == "accepted"

    # Audit-Log wurde geschrieben
    with get_db_session() as session:
        actions = session.scalars(
            select(AuditLogModel.action).where(AuditLogModel.article_id == aid)
        ).all()
        assert "suggestion_saved" in actions
        assert "suggestion_item_accepted" in actions
        assert "suggestion_item_rejected" in actions
        assert "suggestion_all_accepted" in actions


def test_suggestion_conflict_detection_and_withdraw() -> None:
    init_db_and_seed()
    aid = f"art_conf_{uuid.uuid4().hex[:8]}"
    owner_u = f"owner.{uuid.uuid4().hex[:5]}@lukb.ch"
    editor_u = f"editor.{uuid.uuid4().hex[:5]}@lukb.ch"

    base_doc = _make_sample_article(aid)
    save_article(base_doc, user=owner_u)
    grant_article_permission(aid, owner_u, "owner", actor_user="system", allow_system=True)
    grant_article_permission(aid, editor_u, "editor", actor_user=owner_u)

    # Co-Editor im Vorschlagsmodus ändert blk_p1
    prop_doc = base_doc.model_copy(deep=True)
    prop_doc.blocks[1]["html"] = "<p>Vorschlag von Co-Editor.</p>"
    sug = save_article_suggestion(aid, editor_u, "Co-Editor", base_doc, prop_doc)

    # Owner ändert zwischenzeitlich denselben Block direkt im Hauptentwurf
    direct_doc = get_article(aid)
    assert direct_doc is not None
    direct_doc.blocks[1]["html"] = "<p>Direkte Änderung durch Owner.</p>"
    save_article(direct_doc, user=owner_u)

    # Konflikt wird im Diff erkannt
    listed = list_article_suggestions_for_user(aid, owner_u)
    assert len(listed) == 1
    assert listed[0]["conflict_count"] == 1
    assert listed[0]["items"][0]["has_conflict"] is True

    # Ohne force_overwrite wird SuggestionConflictError ausgelöst
    with pytest.raises(SuggestionConflictError):
        decide_suggestion_item(aid, sug["id"], "block:blk_p1", "accept", owner_u, "Owner", force_overwrite=False)

    # Mit force_overwrite=True wird der Vorschlag bewusst übernommen
    res = decide_suggestion_item(aid, sug["id"], "block:blk_p1", "accept", owner_u, "Owner", force_overwrite=True)
    assert res["doc"].blocks[1]["html"] == "<p>Vorschlag von Co-Editor.</p>"

    # Neuer Vorschlag und Rückzug testen
    cur = get_article(aid)
    assert cur is not None
    prop2 = cur.model_copy(deep=True)
    prop2.metadata.lead = "Geänderter Lead"
    sug2 = save_article_suggestion(aid, editor_u, "Co-Editor", cur, prop2)
    assert withdraw_article_suggestion(aid, sug2["id"], editor_u) is True
    assert list_article_suggestions_for_user(aid, owner_u) == []

    with get_db_session() as session:
        row2 = session.get(ArticleSuggestionModel, sug2["id"])
        assert row2 is not None
        assert row2.status == "withdrawn"
