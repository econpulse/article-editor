"""
tests/test_review_fixes.py
==========================
Gezielte Regressionstests für die im systematischen Code-Review behobenen
Sicherheits-, Stabilitäts-, Performance- und Frontend-Funde (K1–K18 excl. K8,
plus K8-Schutztest und zentrale Wichtig-Fixes).
"""

from __future__ import annotations

import io
import json
import math
import shutil
import subprocess
import sys
import urllib.error
import uuid
import zipfile
from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import docx
import pytest
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config
from database.models import (
    ArticleModel,
    AuditLogModel,
    PublishedSnapshotModel,
    UserRoleModel,
)
from database.permissions import check_article_permission, set_global_user_role
from database.repository import (
    ConcurrentModificationError,
    create_new_article,
    get_article,
    init_db_and_seed,
    rollback_to_snapshot,
    save_article,
    save_published_snapshot,
)
from schemas.article import (
    ArticleDocument,
    ArticleMetadata,
    CustomChartBlock,
    DbChartBlock,
    FigureBlock,
    MediaTextBlock,
    PublicationsBlock,
    QuoteBlock,
    TableBlock,
)
from services.chart_common import _compute_nice_ticks, parse_number, render_timeseries_svg
from services.connect_client import deploy_bundle_to_connect
from services.custom_chart_generator import generate_custom_chart_svg
from services.document_importer import import_docx_bytes
from services.media_library import (
    add_media_version,
    clone_shared_block_for_insert,
    create_media_entry,
    revoke_media_release,
    search_media_library,
    sync_article_shared_media,
    validate_article_media_for_channel,
)
from services.publication_service import cancel_stuck_publication_job, execute_publish_job
from services.renderer import (
    _reorder_blocks_for_anchors,
    render_docx_bytes,
    render_web_html,
)
from services.suggestion_diff import _summarize_block_changes, apply_suggestion_item
from services.svg_sanitize import is_safe_url, sanitize_svg_bytes, validate_uploaded_image_bytes
from services.timeseries_metrics import _ensure_clean_sorted_points, _pct_change


# ============================================================================
# K8 Guard: TrustServerCertificate=yes MUSS unverändert erhalten bleiben
# ============================================================================

def test_k8_mssql_trust_server_certificate_preserved(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSSQL_SERVER", "sql.internal.lukb.ch")
    monkeypatch.setenv("MSSQL_DATABASE", "cms_db")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("MSSQL_TRUST_SERVER_CERTIFICATE", raising=False)
    url, label = config.build_database_url()
    assert "MS SQL Server" in label
    assert "TrustServerCertificate=yes" in url


# ============================================================================
# K1 / K2: SVG-Sanitizer, Bild-Magic-Bytes, URL-Validierung & Mediathek
# ============================================================================

def test_svg_sanitizer_and_image_upload_validation() -> None:
    dirty_svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
        b"<script>alert(1)</script>"
        b'<a href="javascript:alert(2)"><rect width="10" height="10" onclick="evil()"/></a>'
        b'<use href="http://evil.example/x.svg#id"/>'
        b"</svg>"
    )
    cleaned_mime, cleaned = validate_uploaded_image_bytes("image/svg+xml", dirty_svg)
    assert cleaned_mime == "image/svg+xml"
    text = cleaned.decode("utf-8")
    assert "<script" not in text.lower()
    assert "onload" not in text.lower()
    assert "onclick" not in text.lower()
    assert "javascript:" not in text.lower()
    assert "evil.example" not in text.lower()

    # Fake PNG (falscher Dateiheader) muss abgewiesen werden
    with pytest.raises(ValueError):
        validate_uploaded_image_bytes("image/png", b"NOT_A_REAL_PNG_FILE")

    assert is_safe_url("https://www.lukb.ch/report", allow_relative=True) is True
    assert is_safe_url("/portal/articles/test", allow_relative=True) is True
    assert is_safe_url("//evil.example/phish", allow_relative=True) is False
    assert is_safe_url("javascript:alert(1)", allow_relative=True) is False
    assert is_safe_url("data:text/html,<script>", allow_relative=True) is False


def test_media_library_revoked_and_chart_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    init_db_and_seed()
    admin = f"admin.{uuid.uuid4().hex[:6]}@lukb.ch"
    editor = f"editor.{uuid.uuid4().hex[:6]}@lukb.ch"
    monkeypatch.setattr(config, "PORTAL_ADMINS", [admin])
    set_global_user_role(editor, is_admin=False, can_publish=False, actor_user=admin)

    art = create_new_article(user=editor)
    doc = get_article(art.id)
    assert doc is not None

    # Ungültige / nicht existierende Version liefert None statt Crash
    assert clone_shared_block_for_insert("asset_does_not_exist", user_id=editor) is None

    # Extern geteilter Block durch Editor -> muss 'pending' bleiben
    tbl_blk = TableBlock(title="Shared-Ext", share_in_media_library="external").model_dump()
    doc.blocks.append(tbl_blk)
    save_article(doc, user=editor)
    res_sync = sync_article_shared_media(doc, user_id=editor)
    assert len(res_sync) == 1
    assert res_sync[0]["approval_status"] == "pending"
    save_article(doc, user=editor)

    # Widerrufen -> Editor darf nicht reaktivieren
    revoke_media_release(res_sync[0]["media_id"], user_id=admin)
    doc_re = get_article(art.id)
    assert doc_re is not None
    res_reactivate = sync_article_shared_media(doc_re, user_id=editor)
    assert any("error" in item for item in res_reactivate)

    # Widerrufene Media-Asset-ID in map / db_chart Block muss vor Publikation blockiert werden
    up = create_media_entry(
        title="Revoked Map SVG",
        filename="map.svg",
        mime_type="image/svg+xml",
        data=b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="5" height="5"/></svg>',
        user_id=editor,
        origin_article_id=art.id,
        usage_channel="external",
    )
    revoke_media_release(up["media_id"], user_id=admin)
    doc_re.blocks.append({"id": "blk_map_test", "type": "map", "title": "Welt", "asset_id": up["asset_id"]})
    val = validate_article_media_for_channel(doc_re, target_channel="external_portal")
    assert val["valid"] is False
    assert val["errors"]


# ============================================================================
# K3 / K4 / K12: Fail-Closed Rechte, Single-Session Check & OCC
# ============================================================================

def test_fail_closed_rights_and_occ_expected_version(monkeypatch: pytest.MonkeyPatch) -> None:
    init_db_and_seed()
    admin = f"adm.{uuid.uuid4().hex[:6]}@lukb.ch"
    norm = f"usr.{uuid.uuid4().hex[:6]}@lukb.ch"
    monkeypatch.setattr(config, "PORTAL_ADMINS", [admin])

    # DB-Ausfall -> normaler Benutzer erhält keine Rechte, PORTAL_ADMIN behält Notfall-Admin
    with patch("database.permissions.is_user_active", side_effect=RuntimeError("DB offline")):
        assert config.get_global_rights(norm) == {"is_admin": False, "can_publish": False}
        assert config.get_global_rights(admin)["is_admin"] is True

    # Deaktivierter Benutzer verliert Artikelleserecht
    art = create_new_article(user=norm)
    assert check_article_permission(art.id, norm, "read") is True
    set_global_user_role(norm, is_admin=False, can_publish=False, is_active=False, actor_user=admin)
    assert check_article_permission(art.id, norm, "read") is False

    # Reaktivieren & OCC expected_version prüfen
    set_global_user_role(norm, is_admin=False, can_publish=False, is_active=True, actor_user=admin)
    doc = get_article(art.id)
    assert doc is not None
    doc.metadata.title = "Geändert v2"
    save_info = save_article(doc, user=norm, expected_version=doc.version)
    assert save_info["version"] > doc.version

    with pytest.raises(ConcurrentModificationError):
        save_article(doc, user=norm, expected_version=1)


# ============================================================================
# K13 / Connect-Client / Bulk-Rollback / Publikations-Sperre
# ============================================================================

def test_connect_client_deploy_failure_states(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = tmp_path / "portal.tar.gz"
    bundle.write_bytes(b"fake-targz")

    monkeypatch.setattr("services.connect_client.CONNECT_SERVER_URL", "https://connect.test")
    monkeypatch.setattr("services.connect_client.CONNECT_API_KEY", "test-key")
    monkeypatch.setattr("services.connect_client.CONNECT_PORTAL_GUID", "guid-1234")

    # 1. Fehlende task_id beim Deploy -> success=False
    class _MockResp:
        def __init__(self, obj: dict):
            self._payload = json.dumps(obj).encode("utf-8")

        def read(self) -> bytes:
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    calls = {"n": 0}

    def _fake_open_no_task(req, context=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return _MockResp({"id": "bundle_1"})
        return _MockResp({})  # fehlende task_id

    with patch("urllib.request.urlopen", side_effect=_fake_open_no_task):
        res = deploy_bundle_to_connect(bundle)
    assert res["success"] is False
    assert "task_id" in res["error"].lower()

    # 2. HTTP 404 beim Task-Polling -> finaler Fehler statt unknown
    poll_calls = {"n": 0}

    def _fake_open_404_poll(req, context=None, timeout=None):
        poll_calls["n"] += 1
        if poll_calls["n"] == 1:
            return _MockResp({"id": "bundle_2"})
        if poll_calls["n"] == 2:
            return _MockResp({"task_id": "task_99"})
        raise urllib.error.HTTPError(
            req.full_url, 404, "Not Found", hdrs=None, fp=io.BytesIO(b"missing task")
        )

    with patch("urllib.request.urlopen", side_effect=_fake_open_404_poll):
        res2 = deploy_bundle_to_connect(bundle)
    assert res2["success"] is False
    assert res2["state"] == "failed"


def test_bulk_snapshot_rollback_preserves_publisher_and_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    init_db_and_seed()
    orig_pub = f"orig.pub.{uuid.uuid4().hex[:6]}@lukb.ch"
    rollback_actor = f"adm.rb.{uuid.uuid4().hex[:6]}@lukb.ch"
    monkeypatch.setattr(config, "PORTAL_ADMINS", [orig_pub, rollback_actor])

    art = create_new_article(user=orig_pub)
    v1 = save_published_snapshot(
        article_id=art.id,
        slug=f"slug-{art.id}",
        title="Snap V1",
        publication_date="2026-10-01",
        metadata_dict={"title": "Snap V1"},
        html_content="<html>v1</html>",
        pdf_bytes=b"%PDF-1.4",
        user=orig_pub,
    )
    v2 = save_published_snapshot(
        article_id=art.id,
        slug=f"slug-{art.id}",
        title="Snap V2",
        publication_date="2026-10-02",
        metadata_dict={"title": "Snap V2"},
        html_content="<html>v2</html>",
        pdf_bytes=b"%PDF-1.4",
        user=orig_pub,
    )
    assert v2 > v1

    with patch("services.portal_publisher.restore_portal_from_snapshots", return_value={"restored_count": 1}):
        rb_res = rollback_to_snapshot(art.id, v1, user=rollback_actor)
    assert rb_res["success"] is True

    from database.connection import get_db_session
    from sqlalchemy import select

    with get_db_session() as session:
        snaps = session.scalars(
            select(PublishedSnapshotModel).where(PublishedSnapshotModel.article_id == art.id)
        ).all()
        by_ver = {s.version: s for s in snaps}
        assert by_ver[v1].is_active is True
        assert by_ver[v2].is_active is False
        # Original-Publisher des Snapshots darf nicht überschrieben werden
        assert by_ver[v1].published_by == orig_pub

        art_row = session.get(ArticleModel, art.id)
        assert art_row is not None
        assert art_row.live_snapshot_id == by_ver[v1].id

        audit = session.scalars(
            select(AuditLogModel).where(
                AuditLogModel.article_id == art.id,
                AuditLogModel.action == "rollback_snapshot",
            )
        ).first()
        assert audit is not None
        assert audit.actor_user == rollback_actor


# ============================================================================
# K10 / K11 / K16 / K17 + Rendering / Charts / Metrics / Diff / Schema
# ============================================================================

def test_schema_finite_float_and_validators() -> None:
    fig = FigureBlock(scale_pct=float("nan"))
    assert fig.scale_pct == 100

    pub = PublicationsBlock(
        items=[
            {"title": None, "url": "javascript:alert(1)", "article_id": None},
            {"title": "Valid", "url": "https://www.lukb.ch/a", "article_id": "a1"},
        ]
    )
    assert pub.items[0]["url"] == ""
    assert pub.items[0]["title"] == ""
    assert pub.items[1]["url"] == "https://www.lukb.ch/a"

    tbl = TableBlock(rows=[{"col_1": 123, "col_2": None}])
    assert tbl.rows == [{"col_1": "123", "col_2": ""}]

    mt = MediaTextBlock(media_width_pct=float("inf"), aside_width_pct=float("nan"))
    assert mt.media_width_pct == 30
    assert mt.aside_width_pct == 26


def test_suggestion_diff_quote_columns_and_order() -> None:
    diff_html, _ = _summarize_block_changes(
        {"id": "q1", "type": "quote", "quote": "Alter Satz"},
        {"id": "q1", "type": "quote", "quote": "Neuer Satz"},
    )
    assert "lukb-diff-del" in diff_html and "lukb-diff-ins" in diff_html

    _, tbl_details = _summarize_block_changes(
        {"id": "t1", "type": "table", "columns": [{"field": "c1", "title": "A"}], "rows": []},
        {"id": "t1", "type": "table", "columns": [{"field": "c1", "title": "B"}], "rows": []},
    )
    assert any("Spaltenköpfe" in d for d in tbl_details)

    base = ArticleDocument(id="d1", blocks=[{"id": "b1", "type": "divider"}, {"id": "b2", "type": "divider"}])
    prop = ArticleDocument(id="d1", blocks=[{"id": "b2", "type": "divider"}, {"id": "b1", "type": "divider"}])
    curr = ArticleDocument(
        id="d1",
        blocks=[
            {"id": "b1", "type": "divider"},
            {"id": "b_new", "type": "divider"},
            {"id": "b2", "type": "divider"},
        ],
    )
    merged = apply_suggestion_item(curr, base, prop, "order")
    merged_ids = [b["id"] for b in merged.blocks]
    assert merged_ids == ["b2", "b1", "b_new"]


def test_renderer_anchors_cycles_web_table_html_and_docx_parser() -> None:
    # Zyklische anchor_to Referenzen dürfen keinen Block verlieren
    cyclic = [
        {"id": "a", "type": "figure", "layout": "column", "anchor_to": "b"},
        {"id": "b", "type": "table", "layout": "column", "anchor_to": "a"},
    ]
    reordered = _reorder_blocks_for_anchors(cyclic)
    assert {b["id"] for b in reordered} == {"a", "b"}

    # Web HTML Tabellenzelle rendert sichere Inline-Tags, neutralisiert <script> & javascript:
    doc = ArticleDocument(
        id="web_tbl_xss",
        metadata=ArticleMetadata(title="Web Tabellenzellen"),
        blocks=[
            TableBlock(
                id="tbl1",
                rows=[
                    {
                        "col_1": "<b>Qualität</b> <script>alert(1)</script>",
                        "col_2": "<a href='javascript:evil()'>Link</a> Hinweis",
                        "col_3": "5 < 10 / 10'000",
                    }
                ],
            ).model_dump()
        ],
    )
    html_out = render_web_html(doc)
    assert "<b>Qualität</b>" in html_out
    assert "<script>alert(1)</script>" not in html_out
    assert "javascript:evil" not in html_out
    assert "5 &lt; 10" in html_out
    assert "10&#39;000" in html_out

    # DOCX Export mit verschachtelten ul/ol Listen über re-exportierten Wrapper
    doc_ol = ArticleDocument(
        id="docx_ol",
        metadata=ArticleMetadata(title="DOCX Parser"),
        blocks=[
            {"id": "rt1", "type": "richtext", "html": "<ol><li>Erstens</li><li>Zweitens</li></ol><ul><li>Punkt</li></ul>"}
        ],
    )
    docx_bytes = render_docx_bytes(doc_ol)
    assert len(docx_bytes) > 1000
    d_loaded = docx.Document(io.BytesIO(docx_bytes))
    full_txt = "\n".join(p.text for p in d_loaded.paragraphs)
    assert "Erstens" in full_txt and "Zweitens" in full_txt and "Punkt" in full_txt


def test_docx_importer_handles_sdt_content_controls() -> None:
    d = docx.Document()
    body = d.element.body
    sdt = parse_xml(
        f'<w:sdt {nsdecls("w")}>'
        "<w:sdtContent>"
        "<w:p><w:r><w:t>Inhalt aus Content Control</w:t></w:r></w:p>"
        "</w:sdtContent>"
        "</w:sdt>"
    )
    body.append(sdt)
    buf = io.BytesIO()
    d.save(buf)

    res = import_docx_bytes(buf.getvalue(), filename="sdt_test.docx")
    texts = [b.get("html", "") for b in res.document.blocks if b.get("type") == "richtext"]
    assert any("Inhalt aus Content Control" in t for t in texts)


def test_timeseries_and_charts_edge_cases() -> None:
    # datetime vs date comparison
    pts = [
        (datetime(2026, 5, 1, 14, 30), 100.0),
        (datetime(2026, 5, 10, 9, 0), 110.0),
    ]
    cleaned = _ensure_clean_sorted_points(pts, max_date=date(2026, 5, 5))
    assert cleaned == [(date(2026, 5, 1), 100.0)]

    assert _pct_change(10.0, 0.0) is None
    assert _pct_change(10.0, float("nan")) is None
    assert parse_number(True) is None
    assert parse_number("#DIV/0!") is None
    assert _compute_nice_ticks(float("nan"), 10.0) == [0.0, 1.0]

    # Leere points im timeseries renderer -> Empty-State SVG statt IndexError
    empty_svg = render_timeseries_svg([{"label": "A", "color": "#002855", "chart_types_set": {"line"}, "points": []}], {}, True, False)
    assert "<svg" in empty_svg

    # Horizontal stacked bar + color_by_category mit mehreren Serien -> Serienfarben bleiben erhalten
    svg_hbar = generate_custom_chart_svg(
        {
            "id": "hbar_stack",
            "type": "custom_chart",
            "chart_type": "category_bar",
            "orientation": "horizontal",
            "bar_mode": "stacked",
            "color_by_category": True,
            "x_col": "Kat",
            "raw_tsv": "Kat\tA\tB\nQ1\t10\t20\nQ2\t15\t-5",
            "series": [
                {"col": "A", "label": "Serie A", "enabled": True},
                {"col": "B", "label": "Serie B", "enabled": True},
            ],
        },
        embed_fonts=False,
    )
    assert "<svg" in svg_hbar
    assert svg_hbar.count("#0181DF") >= 2 and svg_hbar.count("#64BEFF") >= 2


# ============================================================================
# Frontend Node Regression Checks
# ============================================================================

def test_frontend_js_review_fixes_with_node() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js nicht installiert")

    root = Path(__file__).resolve().parent.parent.as_posix()
    script = f"""
const fs = require('fs');
const assert = require('assert');
global.window = global;
global.Shiny = {{ setInputValue: () => {{}}, addCustomMessageHandler: () => {{}} }};
global.document = {{
  readyState: 'complete',
  getElementById: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener: () => {{}},
  createElement: () => ({{ style: {{}}, classList: {{ add: () => {{}}, remove: () => {{}} }}, appendChild: () => {{}}, addEventListener: () => {{}} }}),
}};

eval(fs.readFileSync('{root}/www/js/modules/state.js', 'utf8'));
eval(fs.readFileSync('{root}/www/js/modules/table-editor.js', 'utf8'));
const E = window.LUKBEditor;

// 1. handleAutosaveAck darf currentFocusedTarget und isIdle NICHT leeren
E.state.article = {{ id: 'a1', version: 1, status: 'draft', blocks: [] }};
E.state.currentFocusedTarget = 'blk_focus_1';
E.state.isIdle = true;
E.state.editSeq = 1;
E.state.lastSavedSeq = 0;
E.handleAutosaveAck({{ id: 'a1', client_edit_seq: 1, article: {{ id: 'a1', version: 2, status: 'draft', blocks: [] }} }});
assert.strictEqual(E.state.currentFocusedTarget, 'blk_focus_1');
assert.strictEqual(E.state.isIdle, true);

// 2. isSafeHref blockt javascript: und //
assert.strictEqual(E.isSafeHref('https://www.lukb.ch'), true);
assert.strictEqual(E.isSafeHref('javascript:alert(1)'), false);
assert.strictEqual(E.isSafeHref('//evil.com'), false);

// 3. editor.js Zeilenlimit < 3000 & getAdjacentBlockCard vorhanden
const editorSrc = fs.readFileSync('{root}/www/js/editor.js', 'utf8');
assert(editorSrc.split('\\n').length < 3000, 'editor.js must stay < 3000 lines');
assert(editorSrc.includes('getAdjacentBlockCard'), 'getAdjacentBlockCard must exist');
console.log('FRONTEND_NODE_OK');
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    assert "FRONTEND_NODE_OK" in proc.stdout
