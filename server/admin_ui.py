"""
server/admin_ui.py
==================
Reine Shiny-UI-Builder für Admin-Tabellen, Benutzer-Datalists und Publikations-/Audit-Ansichten.
Ausgelagert aus server/admin_handlers.py zur Trennung von Darstellung und Event-Logik.
"""

from __future__ import annotations

import json
from typing import Any

from shiny import ui


def format_user_label(uid: str, display_name: str | None) -> str:
    name = (display_name or "").strip()
    if name and name.lower() != uid.lower():
        return f"{name} ({uid})"
    return uid


def build_known_users_datalist(
    users: list[dict[str, Any]],
    datalist_id: str = "lukb-known-users-datalist",
    *,
    ui_mod: Any = ui,
) -> Any:
    opts = []
    for u in users:
        if not u.get("is_active", True):
            continue
        uid = u["user_id"]
        label = format_user_label(uid, u.get("display_name"))
        opts.append(ui_mod.tags.option(value=uid, label=label))
    return ui_mod.tags.datalist(*opts, id=datalist_id)


def build_admin_articles_table(articles: list[dict[str, Any]], *, ui_mod: Any = ui) -> Any:
    art_rows = []
    for a in articles[:40]:
        perm_badges = ", ".join(f"{p['user_id']} ({p['role']})" for p in a["permissions"]) or "⚠️ Verwaist (keine Zuordnung)"
        art_rows.append(
            ui_mod.tags.tr(
                ui_mod.tags.td(
                    ui_mod.div(a["title"], style="font-weight:600;color:#002855;"),
                    ui_mod.div(f"ID: {a['id']} · Status: {a['status']} · v{a['version']}", style="font-size:11.5px;color:#5A687C;"),
                    style="padding:6px 8px;",
                ),
                ui_mod.tags.td(perm_badges, style="padding:6px 8px;font-size:12px;"),
                ui_mod.tags.td(
                    ui_mod.tags.button(
                        "Verantwortung übernehmen / zuweisen",
                        type="button",
                        class_="btn-lukb btn-lukb-ghost btn-lukb-sm",
                        onclick=f"Shiny.setInputValue('lukb_admin_select_article_for_assign', {json.dumps(a['id'])}, {{priority:'event'}});",
                    ),
                    style="padding:6px 8px;text-align:right;",
                ),
            )
        )
    if not art_rows:
        art_rows.append(
            ui_mod.tags.tr(ui_mod.tags.td("Keine passenden Artikel gefunden.", colspan="3", style="padding:10px;color:#5A687C;"))
        )

    return ui_mod.div(
        ui_mod.tags.table(
            ui_mod.tags.thead(
                ui_mod.tags.tr(
                    ui_mod.tags.th("Artikel", style="text-align:left;padding:6px 8px;border-bottom:1px solid #D6DEE8;"),
                    ui_mod.tags.th("Zugewiesene Benutzer", style="text-align:left;padding:6px 8px;border-bottom:1px solid #D6DEE8;"),
                    ui_mod.tags.th("Aktion", style="text-align:right;padding:6px 8px;border-bottom:1px solid #D6DEE8;"),
                )
            ),
            ui_mod.tags.tbody(*art_rows),
            style="width:100%;border-collapse:collapse;font-size:13px;",
        ),
        style="max-height:220px;overflow-y:auto;border:1px solid #D6DEE8;border-radius:6px;margin-bottom:12px;",
    )


def build_admin_users_table(users: list[dict[str, Any]], *, ui_mod: Any = ui) -> Any:
    user_rows = []
    for u in users:
        uid = u["user_id"]
        is_act = bool(u.get("is_active", True))
        can_del = bool(u.get("can_delete", False))
        alias_txt = u.get("display_name") or uid
        status_badge = (
            ui_mod.span("Aktiv", style="color:#065F46;background:#D1FAE5;padding:2px 7px;border-radius:999px;font-size:11px;font-weight:600;")
            if is_act
            else ui_mod.span("Deaktiviert", style="color:#991B1B;background:#FEE2E2;padding:2px 7px;border-radius:999px;font-size:11px;font-weight:600;")
        )
        toggle_btn = ui_mod.tags.button(
            "Deaktivieren" if is_act else "Reaktivieren",
            type="button",
            class_="btn-lukb btn-lukb-ghost btn-lukb-sm",
            onclick=f"Shiny.setInputValue('lukb_admin_toggle_user_active', {{user_id: {json.dumps(uid)}, is_active: {'false' if is_act else 'true'}, ts: Date.now()}}, {{priority:'event'}});",
        )
        del_reason = (
            "Konto endgültig löschen (nur möglich ohne zugewiesene/publizierte Artikel)"
            if can_del
            else (
                "Nicht löschbar: Benutzer hat noch publizierte Artikel auf dem Portal (bitte deaktivieren)"
                if u.get("active_published_count", 0) > 0
                else (
                    "Nicht löschbar: Benutzer hat noch zugewiesene Artikel (bitte deaktivieren)"
                    if u.get("assigned_article_count", 0) > 0
                    else "System-/Env-Konto kann nicht gelöscht werden"
                )
            )
        )
        del_btn = (
            ui_mod.tags.button(
                "Löschen",
                type="button",
                class_="btn-lukb btn-lukb-danger btn-lukb-sm",
                title=del_reason,
                onclick=f"Shiny.setInputValue('lukb_admin_delete_user', {{user_id: {json.dumps(uid)}, ts: Date.now()}}, {{priority:'event'}});",
            )
            if can_del
            else ui_mod.tags.button(
                "Löschen",
                type="button",
                disabled="disabled",
                class_="btn-lukb btn-lukb-ghost btn-lukb-sm",
                style="opacity:0.45;cursor:not-allowed;",
                title=del_reason,
            )
        )
        user_rows.append(
            ui_mod.tags.tr(
                ui_mod.tags.td(
                    ui_mod.tags.button(
                        uid,
                        type="button",
                        title="Klicken, um Benutzer zum Bearbeiten zu laden",
                        style="background:none;border:none;padding:0;color:#005A9C;font-weight:600;cursor:pointer;text-decoration:underline;text-align:left;",
                        onclick=f"Shiny.setInputValue('lukb_admin_select_user_for_role', {{user_id: {json.dumps(uid)}, ts: Date.now()}}, {{priority:'event'}});",
                    ),
                    style="padding:5px 8px;",
                ),
                ui_mod.tags.td(alias_txt, style="padding:5px 8px;"),
                ui_mod.tags.td("Ja" if u["is_admin"] else "Nein", style="padding:5px 8px;"),
                ui_mod.tags.td("Ja" if u["can_publish"] else "Nein", style="padding:5px 8px;"),
                ui_mod.tags.td(status_badge, style="padding:5px 8px;"),
                ui_mod.tags.td(u.get("source", ""), style="padding:5px 8px;color:#5A687C;font-size:12px;"),
                ui_mod.tags.td(
                    ui_mod.div(toggle_btn, del_btn, style="display:flex;gap:6px;justify-content:flex-end;"),
                    style="padding:5px 8px;text-align:right;",
                ),
            )
        )

    return ui_mod.div(
        build_known_users_datalist(users, "lukb-admin-users-datalist", ui_mod=ui_mod),
        ui_mod.tags.table(
            ui_mod.tags.thead(
                ui_mod.tags.tr(
                    ui_mod.tags.th("Benutzer", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    ui_mod.tags.th("Alias / Name", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    ui_mod.tags.th("Admin", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    ui_mod.tags.th("Publizieren", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    ui_mod.tags.th("Status", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    ui_mod.tags.th("Quelle", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    ui_mod.tags.th("Aktionen", style="text-align:right;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                )
            ),
            ui_mod.tags.tbody(*user_rows),
            style="width:100%;border-collapse:collapse;font-size:12.5px;",
        ),
    )


def build_admin_publications_audit(
    audit_entries: list[dict[str, Any]],
    pub_overview: list[dict[str, Any]],
    pub_jobs: list[dict[str, Any]],
    *,
    ui_mod: Any = ui,
) -> Any:
    audit_rows = []
    for log in audit_entries:
        audit_rows.append(
            ui_mod.tags.tr(
                ui_mod.tags.td(log["created_at"], style="padding:5px 8px;font-size:12px;white-space:nowrap;"),
                ui_mod.tags.td(log["actor_user"], style="padding:5px 8px;font-size:12px;font-weight:600;"),
                ui_mod.tags.td(log["action"], style="padding:5px 8px;font-size:12px;"),
                ui_mod.tags.td(log["target_user"] or "—", style="padding:5px 8px;font-size:12px;"),
                ui_mod.tags.td(log["article_id"] or "—", style="padding:5px 8px;font-size:11.5px;color:#5A687C;"),
            )
        )
    if not audit_rows:
        audit_rows.append(
            ui_mod.tags.tr(ui_mod.tags.td("Noch keine Protokolleinträge.", colspan="5", style="padding:10px;color:#5A687C;"))
        )

    pub_rows = []
    for po in pub_overview[:30]:
        draft_badge = f"v{po['draft_version']} ({po['status']})" + (" · ⚠️ neuer Entwurf" if po["has_newer_draft"] else "")
        rev_badge = f"Rev #{po['approved_revision_id']}" if po["approved_revision_id"] else "—"
        live_badge = f"Snap #{po['live_snapshot_id']} (v{po['live_version']})" if po["live_snapshot_id"] else "Offline"
        job_badge = f"#{po['latest_job_id']} {po['latest_job_action']} ({po['latest_job_status']})" if po["latest_job_id"] else "—"
        pub_rows.append(
            ui_mod.tags.tr(
                ui_mod.tags.td(po["title"], style="font-weight:600;padding:5px 8px;"),
                ui_mod.tags.td(draft_badge, style="padding:5px 8px;font-size:12px;"),
                ui_mod.tags.td(rev_badge, style="padding:5px 8px;font-size:12px;"),
                ui_mod.tags.td(live_badge, style="padding:5px 8px;font-size:12px;"),
                ui_mod.tags.td(job_badge, style="padding:5px 8px;font-size:12px;"),
            )
        )

    job_rows = []
    for jb in pub_jobs:
        action_btns = []
        if jb["status"] in ("unknown", "deploying") and jb["connect_task_id"]:
            action_btns.append(
                ui_mod.tags.button(
                    "Task prüfen",
                    type="button",
                    class_="btn-lukb btn-lukb-ghost btn-lukb-sm",
                    onclick=f"Shiny.setInputValue('lukb_admin_poll_job', {jb['id']}, {{priority:'event'}});",
                )
            )
        if jb["status"] in ("unknown", "pending", "rendering", "uploading", "deploying"):
            action_btns.append(
                ui_mod.tags.button(
                    "Zurücksetzen",
                    type="button",
                    class_="btn-lukb btn-lukb-ghost btn-lukb-sm",
                    style="color:#B91C1C;border-color:#FCA5A5;margin-left:4px;",
                    onclick=f"Shiny.setInputValue('lukb_admin_cancel_job', {jb['id']}, {{priority:'event'}});",
                )
            )
        elif jb["status"] == "failed":
            action_btns.append(
                ui_mod.tags.button(
                    "Wiederholen",
                    type="button",
                    class_="btn-lukb btn-lukb-primary btn-lukb-sm",
                    onclick=f"Shiny.setInputValue('lukb_admin_retry_job', {jb['id']}, {{priority:'event'}});",
                )
            )
        action_btn = ui_mod.div(*action_btns, style="display:inline-flex;gap:4px;") if action_btns else ui_mod.span("")
        job_rows.append(
            ui_mod.tags.tr(
                ui_mod.tags.td(f"#{jb['id']} (Versuch {jb['attempt']})", style="padding:5px 8px;font-size:12px;"),
                ui_mod.tags.td(f"{jb['action']} · {jb['target_channel']}", style="padding:5px 8px;font-size:12px;"),
                ui_mod.tags.td(jb["status"], style="padding:5px 8px;font-size:12px;font-weight:600;"),
                ui_mod.tags.td(jb["error_message"][:100] or "—", style="padding:5px 8px;font-size:11.5px;color:#991B1B;"),
                ui_mod.tags.td(action_btn, style="padding:5px 8px;text-align:right;"),
            )
        )

    return ui_mod.div(
        ui_mod.h6("Publikationsstand (Entwurf · Freigabe · Live)", style="margin:8px 0 6px 0;color:#002855;font-weight:600;"),
        ui_mod.div(
            ui_mod.tags.table(
                ui_mod.tags.thead(
                    ui_mod.tags.tr(
                        ui_mod.tags.th("Artikel", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Entwurf", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Freigabe", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Live-Fassung", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Jüngster Auftrag", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    )
                ),
                ui_mod.tags.tbody(*pub_rows),
                style="width:100%;border-collapse:collapse;font-size:12.5px;",
            ),
            style="max-height:170px;overflow-y:auto;border:1px solid #D6DEE8;border-radius:6px;margin-bottom:12px;",
        ),
        ui_mod.h6("Publikationsaufträge & Fehlerdetails", style="margin:0 0 6px 0;color:#002855;font-weight:600;"),
        ui_mod.div(
            ui_mod.tags.table(
                ui_mod.tags.thead(
                    ui_mod.tags.tr(
                        ui_mod.tags.th("Auftrag", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Aktion / Ziel", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Status", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Fehler / Hinweis", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("", style="text-align:right;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    )
                ),
                ui_mod.tags.tbody(*job_rows),
                style="width:100%;border-collapse:collapse;font-size:12.5px;",
            ),
            style="max-height:160px;overflow-y:auto;border:1px solid #D6DEE8;border-radius:6px;margin-bottom:12px;",
        ),
        ui_mod.h6("Rollen- & Zuweisungsprotokoll", style="margin:0 0 6px 0;color:#002855;font-weight:600;"),
        ui_mod.div(
            ui_mod.tags.table(
                ui_mod.tags.thead(
                    ui_mod.tags.tr(
                        ui_mod.tags.th("Zeitpunkt", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Ausgeführt von", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Aktion", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Ziel-Konto", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                        ui_mod.tags.th("Artikel-ID", style="text-align:left;padding:5px 8px;border-bottom:1px solid #D6DEE8;"),
                    )
                ),
                ui_mod.tags.tbody(*audit_rows),
                style="width:100%;border-collapse:collapse;font-size:12.5px;",
            ),
            style="max-height:170px;overflow-y:auto;border:1px solid #D6DEE8;border-radius:6px;",
        ),
    )
