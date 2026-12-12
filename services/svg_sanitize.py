"""
services/svg_sanitize.py
========================
Zentrale Sicherheits-Hilfsfunktionen für URL-Validierung, Bild-Upload-MIME-/Magic-Byte-Prüfung
und SVG-Bereinigung (Schutz vor Stored/Reflected XSS über hochgeladene Grafiken & Links).
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlparse

ALLOWED_IMAGE_MIMES = frozenset({
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/svg+xml",
})

_DANGEROUS_SVG_TAGS = frozenset({
    "script",
    "foreignobject",
    "iframe",
    "object",
    "embed",
    "applet",
    "meta",
    "link",
})

_HREF_ATTR_NAMES = ("href", "xlink:href")
_URL_FUNC_RE = re.compile(r"url\s*\(\s*['\"]?\s*([^)'\"\s]+)", re.IGNORECASE)


def is_safe_url(
    url: str | None,
    *,
    allow_fragment: bool = True,
    allow_relative: bool = False,
) -> bool:
    """
    Prüft case-insensitiv, ob eine URL sicher verlinkt werden darf.
    Erlaubt nur http://, https://, mailto:, tel: sowie optional #fragment und relative Pfade (ohne //).
    """
    val = (url or "").strip()
    if not val:
        return False
    # Steuerzeichen / Whitespace-Obfuskation (z.B. java\tscript:) ablehnen
    cleaned = re.sub(r"[\x00-\x20]+", "", val)
    lower = cleaned.lower()
    if lower.startswith("//") or lower.startswith("\\\\"):
        return False
    if lower.startswith("#"):
        return allow_fragment
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme in ("http", "https", "mailto", "tel"):
        return True
    if not scheme:
        # Nur relative Pfade ohne Schema zulassen, wenn explizit erlaubt
        return allow_relative and not lower.startswith("//")
    return False


def _local_tag_name(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    if ":" in tag:
        return tag.split(":", 1)[1].lower()
    return tag.lower()


def _is_safe_svg_attr_url(val: str) -> bool:
    v = (val or "").strip()
    if not v:
        return True
    if v.startswith("#"):
        return True
    # Interne Data-URIs für Rasterbilder in SVG sind tolerierbar, SVG-in-SVG/HTML/JS nicht
    lower = re.sub(r"[\x00-\x20]+", "", v).lower()
    if lower.startswith("data:image/png;") or lower.startswith("data:image/jpeg;") or lower.startswith("data:image/webp;") or lower.startswith("data:image/gif;"):
        return True
    return False


def sanitize_svg_bytes(data: bytes) -> bytes:
    """
    Bereinigt ein SVG-Dokument von Skripten, Event-Handlern (`on*`), `<foreignObject>`,
    gefährlichen URIs (`javascript:`, externe `href`/`url(...)`) und XML-Entities/DOCTYPE.
    """
    if not data or not data.strip():
        raise ValueError("Leere SVG-Datei.")
    text = data.decode("utf-8", errors="replace")
    # Entferne DOCTYPE / ENTITY-Deklarationen (XXE/Billion-Laughs-Schutz)
    text = re.sub(r"<!DOCTYPE[^>]*?(?:\[[\s\S]*?\])?>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<!ENTITY[^>]*>", "", text, flags=re.IGNORECASE)

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"Ungültiges SVG-XML: {exc}") from exc

    if _local_tag_name(root.tag) != "svg":
        raise ValueError("SVG-Dokument besitzt kein <svg>-Root-Element.")

    # Registriere gängige Namespaces, um sauberes XML zu serialisieren
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

    def _clean_elem(elem: ET.Element) -> None:
        # Gefährliche Kindelemente entfernen
        to_remove = [child for child in list(elem) if _local_tag_name(child.tag) in _DANGEROUS_SVG_TAGS]
        for child in to_remove:
            elem.remove(child)

        # Gefährliche Attribute auf dem aktuellen Element entfernen
        for attr_name in list(elem.attrib.keys()):
            local_attr = _local_tag_name(attr_name)
            attr_val = elem.attrib.get(attr_name, "")
            if local_attr.startswith("on"):
                del elem.attrib[attr_name]
                continue
            if local_attr in ("href", "src", "action", "formaction") or attr_name.lower() in _HREF_ATTR_NAMES:
                if not _is_safe_svg_attr_url(attr_val):
                    del elem.attrib[attr_name]
                continue
            if local_attr == "style":
                if "expression(" in attr_val.lower() or "javascript:" in attr_val.lower():
                    del elem.attrib[attr_name]
                    continue
                # Prüfe url(...) in style-Attributen: nur #id erlauben
                bad_url = False
                for m in _URL_FUNC_RE.finditer(attr_val):
                    if not _is_safe_svg_attr_url(m.group(1)):
                        bad_url = True
                        break
                if bad_url:
                    elem.attrib[attr_name] = _URL_FUNC_RE.sub("url(#invalid", attr_val)

        # Inline-<style>-Elemente prüfen
        if _local_tag_name(elem.tag) == "style" and elem.text:
            css = elem.text
            css = re.sub(r"@import\b[^;]*;?", "", css, flags=re.IGNORECASE)
            css = re.sub(r"expression\s*\([^)]*\)", "", css, flags=re.IGNORECASE)
            css = re.sub(r"javascript\s*:", "", css, flags=re.IGNORECASE)
            elem.text = css

        for child in list(elem):
            _clean_elem(child)

    _clean_elem(root)
    buf = io.BytesIO()
    ET.ElementTree(root).write(buf, encoding="utf-8", xml_declaration=False)
    return buf.getvalue()


def validate_uploaded_image_bytes(mime_type: str, data: bytes) -> tuple[str, bytes]:
    """
    Validiert MIME-Typ gegen Allowlist, prüft Magic-Bytes und bereinigt SVGs.
    Gibt (normalisierter_mime_type, bereinigte_bytes) zurück.
    """
    norm_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    if norm_mime == "image/jpg":
        norm_mime = "image/jpeg"
    if norm_mime not in ALLOWED_IMAGE_MIMES:
        raise ValueError(f"Nicht unterstützter Bildtyp: {mime_type}")
    if not data:
        raise ValueError("Leere Bilddatei.")

    if norm_mime == "image/png":
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("PNG-Header ungültig.")
        return norm_mime, data

    if norm_mime == "image/jpeg":
        if not data.startswith(b"\xff\xd8\xff"):
            raise ValueError("JPEG-Header ungültig.")
        return norm_mime, data

    if norm_mime == "image/gif":
        if not (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
            raise ValueError("GIF-Header ungültig.")
        return norm_mime, data

    if norm_mime == "image/webp":
        if not (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            raise ValueError("WebP-Header ungültig.")
        return norm_mime, data

    # image/svg+xml
    cleaned_svg = sanitize_svg_bytes(data)
    return norm_mime, cleaned_svg
