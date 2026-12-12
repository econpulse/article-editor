"""
services/connect_client.py
===========================
Client für die Posit Connect REST API zur automatischen Bereitstellung des
statischen Content-Portals als unabhängiges, login-freies Posit-Connect-Deployment.
"""

from __future__ import annotations

import json
import logging
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from config import (
    CONNECT_API_KEY,
    CONNECT_PORTAL_GUID,
    CONNECT_PORTAL_URL,
    CONNECT_SERVER_URL,
)

logger = logging.getLogger(__name__)


def is_connect_configured() -> bool:
    """Prüft, ob die Zugangsdaten für das Posit Connect API-Deployment vorliegen."""
    return bool(CONNECT_SERVER_URL and CONNECT_API_KEY and CONNECT_PORTAL_GUID)


def get_portal_target_url() -> str:
    """
    Liefert die Ziel-URL des statischen Portals:
    1. Explizit konfigurierte CONNECT_PORTAL_URL (z. B. https://connect.lukb.ch/investment-views/)
    2. Ermittelte URL aus Server + GUID
    3. Lokaler / relativer Fallback ("portal/")
    """
    if CONNECT_PORTAL_URL:
        return CONNECT_PORTAL_URL.rstrip("/") + "/"
    if CONNECT_SERVER_URL and CONNECT_PORTAL_GUID:
        return f"{CONNECT_SERVER_URL}/content/{CONNECT_PORTAL_GUID}/"
    return "portal/"


def create_content_item(
    name: str = "investment-office-portal",
    title: str = "LUKB Investment Office Portal",
    access_type: str = "all",
) -> dict[str, Any]:
    """
    Erstellt ein neues statisches Content-Item auf Posit Connect (app_mode='static')
    und schaltet es für 'access_type' frei ('all' = login-frei zugänglich).
    """
    if not (CONNECT_SERVER_URL and CONNECT_API_KEY):
        raise ValueError("CONNECT_SERVER_URL und CONNECT_API_KEY müssen in der Konfiguration gesetzt sein.")

    base_api = f"{CONNECT_SERVER_URL}/__api__/v1"
    headers = {
        "Authorization": f"Key {CONNECT_API_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "LUKB-Article-Editor-CMS/1.0",
    }
    ctx = _make_ssl_context()
    payload = json.dumps({
        "name": name,
        "title": title,
        "app_mode": "static",
        "access_type": access_type,
    }).encode("utf-8")

    req = urllib.request.Request(
        f"{base_api}/content",
        data=payload,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        if "CERTIFICATE_VERIFY_FAILED" in str(exc):
            raise ssl.SSLCertVerificationError(
                f"SSL-Zertifikatsprüfung fehlgeschlagen ({exc}). "
                "In Firmennetzen (Zscaler/interne CA) bitte CONNECT_VERIFY_SSL=false in .env setzen oder '--insecure' verwenden."
            ) from exc
        raise


def _make_ssl_context() -> ssl.SSLContext:
    """
    Erstellt den SSL-Kontext für HTTPS-Anfragen an Posit Connect.
    Unterstützt interne Firmennetzwerke (Zscaler/Root-CAs) sowie CONNECT_VERIFY_SSL=false.
    """
    import config

    verify = getattr(config, "CONNECT_VERIFY_SSL", True)
    if not verify:
        logger.warning(
            "CONNECT_VERIFY_SSL=false aktiv: TLS-Zertifikatsprüfung für Posit Connect ist deaktiviert."
        )
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    ca_bundle = str(getattr(config, "CONNECT_CA_BUNDLE", "") or "").strip()
    if ca_bundle:
        ca_path = Path(ca_bundle)
        if ca_path.exists():
            return ssl.create_default_context(cafile=str(ca_path))
        logger.warning(
            "CONNECT_CA_BUNDLE='%s' existiert nicht; verwende System-Zertifikatsspeicher.",
            ca_bundle,
        )

    ctx = ssl.create_default_context()
    try:
        ctx.load_default_certs()
    except Exception:
        pass
    return ctx


def deploy_bundle_to_connect(
    bundle_path: Path,
    *,
    on_task_started: Any = None,
) -> dict[str, Any]:
    """
    Lädt das .tar.gz Bundle über die offizielle Posit Connect REST API hoch
    und aktiviert das neue Deployment atomar auf dem statischen Content-Item.
    """
    if not is_connect_configured():
        return {
            "success": True,
            "deployed": False,
            "reason": "Connect API nicht konfiguriert (CONNECT_SERVER_URL, CONNECT_API_KEY oder CONNECT_PORTAL_GUID fehlt).",
            "url": get_portal_target_url(),
        }

    if not bundle_path.exists():
        raise FileNotFoundError(f"Bundle-Datei nicht gefunden: {bundle_path}")

    base_api = f"{CONNECT_SERVER_URL}/__api__/v1"
    headers = {
        "Authorization": f"Key {CONNECT_API_KEY}",
        "User-Agent": "LUKB-Article-Editor-CMS/1.0",
    }
    ctx = _make_ssl_context()

    logger.info(f"Starte Upload des Bundles {bundle_path.name} zu Posit Connect (GUID: {CONNECT_PORTAL_GUID})...")

    # 1. Bundle streamend hochladen (ohne das gesamte Archiv in den RAM zu laden)
    upload_url = f"{base_api}/content/{CONNECT_PORTAL_GUID}/bundles"
    bundle_size = bundle_path.stat().st_size

    try:
        with open(bundle_path, "rb") as bundle_fh:
            upload_req = urllib.request.Request(
                upload_url,
                data=bundle_fh,
                headers={
                    **headers,
                    "Content-Type": "application/x-gzip",
                    "Content-Length": str(bundle_size),
                },
                method="POST",
            )
            with urllib.request.urlopen(upload_req, context=ctx, timeout=60) as resp:
                upload_resp = json.loads(resp.read().decode("utf-8"))
                bundle_id = upload_resp.get("id") or upload_resp.get("bundle_id")
    except urllib.error.HTTPError as exc:
        err_msg = exc.read().decode("utf-8", errors="replace")
        logger.error(f"Connect Bundle Upload fehlgeschlagen: HTTP {exc.code} - {err_msg}")
        return {
            "success": False,
            "deployed": False,
            "error": f"Upload fehlgeschlagen (HTTP {exc.code}): {err_msg}",
        }
    except urllib.error.URLError as exc:
        if "CERTIFICATE_VERIFY_FAILED" in str(exc):
            err_msg = (
                f"SSL-Zertifikatsfehler beim Zugriff auf Posit Connect ({exc}). "
                "In Firmennetzen (Zscaler/interne CA) bitte CONNECT_VERIFY_SSL=false in Vars/.env setzen."
            )
        elif "Name or service not known" in str(exc) or "getaddrinfo failed" in str(exc):
            err_msg = (
                f"DNS-Fehler beim Auflösen des Connect-Servers ({CONNECT_SERVER_URL}): {exc}. "
                "Bitte CONNECT_SERVER prüfen (Tippfehler, Anführungszeichen oder interner Port http://localhost:3939)."
            )
        else:
            err_msg = str(exc)
        logger.error(f"Verbindungsfehler beim Connect Bundle Upload: {err_msg}")
        return {"success": False, "deployed": False, "error": err_msg}
    except Exception as exc:
        logger.error(f"Verbindungsfehler beim Connect Bundle Upload: {exc}")
        return {"success": False, "deployed": False, "error": str(exc)}

    if not bundle_id:
        return {
            "success": False,
            "deployed": False,
            "error": "Connect Bundle Upload lieferte keine gültige bundle_id zurück.",
        }

    logger.info(f"Bundle erfolgreich hochgeladen (Bundle ID: {bundle_id}). Starte Deployment...")

    # 2. Deployment aktivieren
    deploy_url = f"{base_api}/content/{CONNECT_PORTAL_GUID}/deploy"
    deploy_payload = json.dumps({"bundle_id": bundle_id}).encode("utf-8")
    deploy_req = urllib.request.Request(
        deploy_url,
        data=deploy_payload,
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(deploy_req, context=ctx, timeout=30) as resp:
            deploy_resp = json.loads(resp.read().decode("utf-8"))
            task_id = deploy_resp.get("task_id")
    except urllib.error.HTTPError as exc:
        err_msg = exc.read().decode("utf-8", errors="replace")
        logger.error(f"Connect Deploy-Trigger fehlgeschlagen: HTTP {exc.code} - {err_msg}")
        return {
            "success": False,
            "deployed": False,
            "error": f"Aktivierung fehlgeschlagen (HTTP {exc.code}): {err_msg}",
        }
    except TimeoutError as exc:
        logger.error(f"Timeout bei Connect Deploy (Status unbekannt): {exc}")
        return {
            "success": False,
            "deployed": False,
            "state": "unknown",
            "bundle_id": bundle_id,
            "task_id": None,
            "error": f"Timeout bei Deploy-Trigger: {exc}",
        }
    except urllib.error.URLError as exc:
        is_timeout = isinstance(getattr(exc, "reason", None), TimeoutError) or "timed out" in str(exc).lower()
        logger.error(f"Verbindungsfehler bei Connect Deploy: {exc}")
        return {
            "success": False,
            "deployed": False,
            "state": "unknown" if is_timeout else "failed",
            "bundle_id": bundle_id,
            "task_id": None,
            "error": str(exc),
        }
    except Exception as exc:
        logger.error(f"Verbindungsfehler bei Connect Deploy: {exc}")
        return {
            "success": False,
            "deployed": False,
            "state": "failed",
            "bundle_id": bundle_id,
            "task_id": None,
            "error": str(exc),
        }

    # 3. Task-Status abfragen (nur explizites finished=True & code=0 gilt als Erfolg!)
    if not task_id:
        logger.error("Connect Deploy lieferte keine task_id (Bundle ID: %s).", bundle_id)
        return {
            "success": False,
            "deployed": False,
            "state": "failed",
            "bundle_id": bundle_id,
            "task_id": None,
            "error": "Connect Deploy lieferte keine task_id zurück.",
        }

    if callable(on_task_started):
        try:
            on_task_started(str(bundle_id), str(task_id))
        except Exception:
            logger.exception("on_task_started Callback fehlgeschlagen")

    task_res = poll_connect_task(task_id, max_polls=20, interval_sec=1.5)
    if task_res["state"] == "failed":
        return {
            "success": False,
            "deployed": False,
            "state": "failed",
            "bundle_id": bundle_id,
            "task_id": task_id,
            "error": task_res.get("error") or "Connect Deployment-Task fehlgeschlagen.",
        }
    if task_res["state"] != "succeeded":
        return {
            "success": False,
            "deployed": False,
            "state": "unknown",
            "bundle_id": bundle_id,
            "task_id": task_id,
            "error": task_res.get("error") or "Connect Deployment-Task noch nicht abgeschlossen.",
        }

    target_url = get_portal_target_url()
    logger.info(f"Deployment auf Posit Connect erfolgreich abgeschlossen! Ziel-URL: {target_url}")

    return {
        "success": True,
        "deployed": True,
        "state": "succeeded",
        "bundle_id": bundle_id,
        "task_id": task_id,
        "url": target_url,
    }


def poll_connect_task(
    task_id: str,
    *,
    max_polls: int = 20,
    interval_sec: float = 1.5,
) -> dict[str, Any]:
    """
    Fragt den Status eines laufenden Posit-Connect-Tasks ab.
    Rückgabe-`state`:
      - 'succeeded': finished=True und code==0
      - 'failed': finished=True und code!=0
      - 'unknown': Task läuft noch oder Statusabfrage fehlgeschlagen
    """
    if not task_id or not is_connect_configured():
        return {"state": "unknown", "finished": False, "code": None, "error": "Task-ID oder Connect-Config fehlt"}

    base_api = f"{CONNECT_SERVER_URL}/__api__/v1"
    headers = {
        "Authorization": f"Key {CONNECT_API_KEY}",
        "User-Agent": "LUKB-Article-Editor-CMS/1.0",
    }
    ctx = _make_ssl_context()
    poll_url = f"{base_api}/tasks/{task_id}"
    poll_req = urllib.request.Request(poll_url, headers=headers, method="GET")

    last_err: str | None = None
    consecutive_errors = 0
    for idx in range(max(1, max_polls)):
        if idx > 0 and interval_sec > 0:
            time.sleep(interval_sec)
        try:
            with urllib.request.urlopen(poll_req, context=ctx, timeout=10) as resp:
                task_data = json.loads(resp.read().decode("utf-8"))
                consecutive_errors = 0
                last_err = None
                if task_data.get("finished", False):
                    code = int(task_data.get("code", 0) or 0)
                    if code == 0:
                        return {"state": "succeeded", "finished": True, "code": 0, "error": None}
                    err_lines = task_data.get("output") or []
                    err_tail = "\n".join(err_lines[-5:]) if isinstance(err_lines, list) else str(err_lines)
                    return {
                        "state": "failed",
                        "finished": True,
                        "code": code,
                        "error": f"Connect Task fehlgeschlagen (Code {code}): {err_tail}".strip(),
                    }
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code in (401, 403, 404, 410):
                hint = " (Auth-Fehler)" if exc.code in (401, 403) else " (Task nicht gefunden/abgelaufen)"
                return {
                    "state": "failed",
                    "finished": True,
                    "code": exc.code,
                    "error": f"Connect Task-Abfrage fehlgeschlagen{hint}: HTTP {exc.code} - {err_body}".strip(),
                }
            consecutive_errors += 1
            last_err = f"HTTP {exc.code}: {err_body}"
            logger.warning(
                "Statusabfrage für Connect Task %s fehlgeschlagen (Versuch %d): %s",
                task_id,
                consecutive_errors,
                last_err,
            )
            if consecutive_errors >= 3:
                return {"state": "unknown", "finished": False, "code": None, "error": last_err}
        except Exception as exc:
            consecutive_errors += 1
            last_err = str(exc)
            logger.warning(
                "Statusabfrage für Connect Task %s fehlgeschlagen (Versuch %d): %s",
                task_id,
                consecutive_errors,
                exc,
            )
            if consecutive_errors >= 3:
                return {"state": "unknown", "finished": False, "code": None, "error": last_err}

    return {
        "state": "unknown",
        "finished": False,
        "code": None,
        "error": last_err or f"Connect Task {task_id} nach {max_polls} Abfragen noch nicht beendet.",
    }
