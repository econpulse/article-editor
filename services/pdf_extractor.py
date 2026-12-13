"""
LUKB Investment Office — PDF-Blockextraktion & Spaltensortierung.
Basiert auf Blockblick_v3 (pdfplumber / pdfminer.six) ohne PyMuPDF-Abhängigkeit.
"""

from __future__ import annotations

import io
import re
from collections import Counter, namedtuple
from dataclasses import dataclass, field
from typing import Any

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect

MAX_PDF_IMPORT_PAGES = 50

_Rect = namedtuple("Rect", "x0 y0 x1 y1")
_BOLD_RE = re.compile(r"bold|black|heavy", re.I)


@dataclass
class PdfExtractionResult:
    """Ergebnis der mehrseitigen PDF-Blockextraktion."""

    pages: list[list[dict[str, Any]]] = field(default_factory=list)
    doc_title: str = ""
    warnings: list[str] = field(default_factory=list)


def _union(rects: list[_Rect]) -> _Rect:
    return _Rect(
        min(r.x0 for r in rects),
        min(r.y0 for r in rects),
        max(r.x1 for r in rects),
        max(r.y1 for r in rects),
    )


def _line_groups(page: Any):
    """Gruppiert aufrechte Zeichen einer PDF-Seite zu horizontalen Zeilenfragmenten."""
    rows: list[tuple[float, list[dict[str, Any]]]] = []
    chars = sorted(
        (c for c in page.chars if c.get("upright") and c.get("size", 0) > 0),
        key=lambda c: -c["matrix"][5],
    )
    for c in chars:
        y = page.height - c["matrix"][5]
        if not rows or y - rows[-1][0] > min(2, 0.23 * c["size"]):
            rows.append((y, []))
        rows[-1][1].append(c)

    for y, row in rows:
        group: list[dict[str, Any]] = []
        for c in sorted(row, key=lambda c: c["x0"]):
            if not c["text"].strip():
                continue
            if group and c["x0"] - group[-1]["x1"] > 0.95 * c["size"]:
                yield y, group
                group = []
            group.append(c)
        if group:
            yield y, group


def extract_page_blocks(page: Any, clean: bool = True) -> list[dict[str, Any]]:
    """Extrahiert und klassifiziert Textblöcke (Titel, Text, Textfeld) einer PDF-Seite."""
    ox, oy = page.bbox[:2]

    def rect(c: dict[str, Any]) -> _Rect:
        return _Rect(c["x0"] - ox, c["top"] - oy, c["x1"] - ox, c["bottom"] - oy)

    shapes = page.rects + [c for c in page.curves if c.get("fill") and len(c.get("pts", [])) <= 8]
    boxes = sorted(
        [
            rect(c)
            for c in shapes
            if c["width"] > 45
            and c["height"] > 19
            and c["width"] * c["height"] < 0.85 * page.width * page.height
        ],
        key=lambda r: (r.x1 - r.x0) * (r.y1 - r.y0),
    )
    rules = [rect(c) for c in page.lines + page.rects if c["height"] < 2 and c["width"] > 35]

    lines: list[dict[str, Any]] = []
    for y, group in _line_groups(page):
        r = _union([rect(c) for c in group])
        s, font = Counter((round(c["size"], 1), c["fontname"]) for c in group).most_common(1)[0][0]
        text = group[0]["text"]
        for prev, c in zip(group, group[1:]):
            if c["x0"] - prev["x1"] > 0.13 * s:
                text += " "
            text += c["text"]
        box = next(
            (
                i
                for i, b in enumerate(boxes, 1)
                if b.x0 - 2 <= r.x0 and b.x1 + 2 >= r.x1 and b.y0 <= (r.y0 + r.y1) / 2 <= b.y1
            ),
            0,
        )
        lines.append(
            dict(
                r=r,
                text=text,
                size=max(1, s),
                box=box,
                y=y,
                bold=bool(_BOLD_RE.search(font)),
            )
        )

    weights: Counter[float] = Counter()
    for line in lines:
        weights[line["size"]] += sum(c.isalpha() for c in line["text"])
    base = weights.most_common(1)[0][0] if weights else 10

    groups: list[list[dict[str, Any]]] = []
    for line in sorted(lines, key=lambda a: (a["y"], a["r"].x0)):
        r, s, t = line["r"], line["size"], line["text"]
        letters = sum(c.isalpha() for c in t)
        if clean and (
            not letters
            or (s < 0.87 * base and len(t) < 19)
            or (letters < 5 and sum(c.isdigit() for c in t) >= 3)
        ):
            continue
        title = s >= base * 1.15 or (line["bold"] and s >= 0.98 * base)
        line["title"] = title
        for g in reversed(groups):
            prev = g[-1]
            a = prev["r"]
            dy = line["y"] - prev["y"]
            if not 0.65 * s < dy < 1.78 * s or abs(prev["size"] - s) > 0.09 * s:
                continue
            if line["box"] != prev["box"] or title != prev["title"]:
                continue
            if abs(a.x0 - r.x0) > 1.35 * s or min(a.x1, r.x1) - max(a.x0, r.x0) <= 0:
                continue
            if any(prev["y"] < h.y0 < line["y"] and h.x0 < r.x1 and h.x1 > r.x0 for h in rules):
                continue
            if t.startswith(("•", "▪", "– ")):
                continue
            g.append(line)
            break
        else:
            groups.append([line])

    out: list[dict[str, Any]] = []
    for g in groups:
        first = g[0]
        r_union = _union([l["r"] for l in g])
        raw = "\n".join(l["text"] for l in g)
        txt = re.sub(r"(?<=\w)[-\xad]\n(?=[a-zäöüß])", "", raw)
        txt = re.sub(r"(?<=-)\n(?=[A-ZÄÖÜ])", "", txt).replace("\n", " ")
        heading = first["title"] and len(txt) < 160 and len(g) <= 3
        kind = "Titel" if heading else ("Textfeld" if first["box"] else "Text")
        out.append(
            dict(
                id=len(out) + 1,
                typ=kind,
                text=txt,
                original=raw,
                box=first["box"],
                bbox=list(r_union),
            )
        )
    return out


def _split(items: list[dict[str, Any]], gap: float, depth: int = 0) -> list[dict[str, Any]]:
    """Lokale XY-Partitionierung zur spaltenweisen Lesereihenfolge."""
    if len(items) < 2 or depth >= 16 or len(items) > 500:
        return items

    def bounds(b: dict[str, Any]) -> list[float]:
        return b["bbox"]

    def recurse(group: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return _split(group, gap, depth + 1)

    best = None
    for edge in sorted({bounds(b)[0] for b in items}):
        left, right, across = [], [], []
        for b in items:
            x, _, end, _ = bounds(b)
            if x >= edge:
                right.append(b)
            elif end <= edge - gap:
                left.append(b)
            else:
                across.append(b)
        if not left or not right:
            continue
        top = max(min(bounds(b)[1] for b in col) for col in (left, right))
        bottom = min(max(bounds(b)[3] for b in col) for col in (left, right))
        if bottom - top < 4:
            continue
        if any(bounds(b)[0] > edge - gap for b in across):
            continue
        width = edge - max(bounds(b)[2] for b in left)
        score = (-len(across), width, bottom - top)
        if best is None or score > best[0]:
            best = score, left, right, across
    if best is None:
        return items

    _, left, right, across = best
    if not across:
        return recurse(left) + recurse(right)

    for divider in across:
        _, y, _, end = bounds(divider)
        before = [b for b in items if b is not divider and bounds(b)[3] <= y + 1]
        after = [b for b in items if b is not divider and bounds(b)[1] >= end - 1]
        if len(before) + len(after) == len(items) - 1:
            return recurse(before) + [divider] + recurse(after)

    low = 0.0
    cuts: list[tuple[float, int]] = []
    for i, b in enumerate(items[:-1], 1):
        low = max(low, bounds(b)[3])
        space = bounds(items[i])[1] - low
        if space >= gap:
            cuts.append((space, i))
    if cuts:
        _, i = max(cuts)
        return recurse(items[:i]) + recurse(items[i:])
    return items


def order_blocks(
    blocks: list[dict[str, Any]],
    width: float,
    columns: bool = True,
    height: float | None = None,
) -> list[dict[str, Any]]:
    """Sortiert extrahierte Blöcke bei columns=True spaltenweise in Lesereihenfolge."""
    if columns:
        by_height = sorted(blocks, key=lambda b: (b["bbox"][1], b["bbox"][0]))
        limit = 0.95 * height if height else float("inf")
        main = [b for b in by_height if b["bbox"][1] < limit]
        blocks = _split(main, min(10, max(4, width * 0.009))) + by_height[len(main):]
    return [dict(b, id=i) for i, b in enumerate(blocks, 1)]


def _strip_repeating_edge_headers_footers(
    pages_with_heights: list[tuple[float, list[dict[str, Any]]]],
) -> list[list[dict[str, Any]]]:
    """Entfernt wiederkehrende Kopf-/Fusszeilen, die auf mehreren Seiten am Rand stehen."""
    total_pages = len(pages_with_heights)
    if total_pages < 3:
        return [blocks for _, blocks in pages_with_heights]

    edge_counts: Counter[str] = Counter()
    for page_h, blocks in pages_with_heights:
        seen_on_page: set[str] = set()
        for b in blocks:
            _, y0, _, y1 = b["bbox"]
            txt = re.sub(r"\s+", " ", b["text"]).strip()
            if not txt or len(txt) > 120:
                continue
            if y1 <= 0.08 * page_h or y0 >= 0.92 * page_h:
                seen_on_page.add(txt)
        for txt in seen_on_page:
            edge_counts[txt] += 1

    min_repeats = max(2, total_pages // 2)
    repeating = {txt for txt, cnt in edge_counts.items() if cnt >= min_repeats}
    if not repeating:
        return [blocks for _, blocks in pages_with_heights]

    cleaned_pages: list[list[dict[str, Any]]] = []
    for page_h, blocks in pages_with_heights:
        kept = []
        for b in blocks:
            _, y0, _, y1 = b["bbox"]
            txt = re.sub(r"\s+", " ", b["text"]).strip()
            if txt in repeating and (y1 <= 0.08 * page_h or y0 >= 0.92 * page_h):
                continue
            kept.append(b)
        cleaned_pages.append(kept)
    return cleaned_pages


def extract_pdf_bytes(
    data: bytes,
    filename: str = "import.pdf",
    *,
    columns: bool = True,
    clean: bool = True,
    max_pages: int = MAX_PDF_IMPORT_PAGES,
) -> PdfExtractionResult:
    """Extrahiert alle Seiten eines PDFs (aus Bytes) in spaltenweise sortierte Textblöcke."""
    warnings: list[str] = []
    try:
        with pdfplumber.open(io.BytesIO(data)) as doc:
            total_pages = len(doc.pages)
            if total_pages == 0:
                raise ValueError(f"Die PDF-Datei '{filename}' enthält keine Seiten.")

            if total_pages > max_pages:
                warnings.append(
                    f"Das PDF hat {total_pages} Seiten; es wurden die ersten {max_pages} Seiten importiert."
                )

            meta = doc.metadata or {}
            raw_title = meta.get("Title") or meta.get("title") or ""
            doc_title = str(raw_title).strip() if isinstance(raw_title, str) else ""
            if doc_title.lower() in ("untitled", "unbenannt", "document", "dokument"):
                doc_title = ""

            pages_with_heights: list[tuple[float, list[dict[str, Any]]]] = []
            for page in doc.pages[:max_pages]:
                extracted = extract_page_blocks(page, clean=clean)
                ordered = order_blocks(extracted, float(page.width), columns=columns, height=float(page.height))
                pages_with_heights.append((float(page.height), ordered))
    except ValueError:
        raise
    except PDFPasswordIncorrect as exc:
        raise ValueError(
            f"Die PDF-Datei '{filename}' ist passwortgeschützt und kann nicht importiert werden."
        ) from exc
    except Exception as exc:
        raise ValueError(
            f"Die PDF-Datei '{filename}' ist beschädigt oder konnte nicht gelesen werden: {exc}"
        ) from exc

    cleaned_pages = _strip_repeating_edge_headers_footers(pages_with_heights)
    return PdfExtractionResult(pages=cleaned_pages, doc_title=doc_title, warnings=warnings)
