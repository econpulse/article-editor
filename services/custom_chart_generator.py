"""
LUKB Corporate Design SVG-Generator für den Inhaltsblock `custom_chart` (Daten-Diagramm aus Zwischenablage).
Erzeugt verzögerungsfrei und ohne externe Plotting-Abhängigkeiten druckfertige Vektor-SVGs
mit `Yoga Sans for LUKB` für Typst-PDF und Web-HTML5.

Unterstützt Wide-Format-Daten aus Excel / Zwischenablage:
1. `doughnut` & `pie` : Kuchen- & Ringdiagramme mit Prozentangaben und Legende
2. `category_bar`     : Kategorie-Säulendiagramme (gruppiert oder gestapelt) mit Legende
3. `timeseries`       : Zeitreihen-Visualisierungen mit Datumsachse und variablen Serien-Stilen
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import logging
import math
from datetime import date
from typing import Any

from services.chart_common import (
    CHART_AXIS_COLOR,
    CHART_CATEGORY_COLOR,
    CHART_LEGEND_COLOR,
    FONT_BODY,
    FONT_HEADING,
    LegendLayout,
    ThreadSafeSvgCache,
    _build_embedded_font_face_defs,
    _compute_nice_ticks,
    _estimate_label_width_px,
    _format_ch_number,
    _render_empty_state_svg,
    compute_plot_height_px,
    extract_series_chart_types,
    format_axis_ticks,
    get_chart_font_sizes,
    layout_legend_items,
    normalize_y_axis_config,
    open_svg_document,
    parse_flexible_date,
    parse_number,
    render_timeseries_svg,
    resolve_chart_palette,
    resolve_explicit_legend_columns,
    resolve_legend_columns,
    resolve_show_legend,
    wrap_label_lines,
)


def parse_wide_tsv_data(raw_text: str, has_header: bool = True) -> tuple[list[str], list[list[str]]]:
    """
    Parst Tabellendaten im Wide-Format (Zwischenablage, TSV, CSV).
    Liefert (columns, rows).
    """
    text = (raw_text or "").strip()
    if not text:
        return [], []

    # Delimiter ermitteln (Tab, Semikolon oder Komma)
    first_line = text.split("\n")[0]
    if "\t" in first_line:
        delimiter = "\t"
    elif ";" in first_line:
        delimiter = ";"
    elif "," in first_line:
        delimiter = ","
    else:
        delimiter = "\t"

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    all_rows: list[list[str]] = []
    for row in reader:
        # Leere Zeilen überspringen
        if not row or all(not str(c).strip() for c in row):
            continue
        all_rows.append([str(c).strip() for c in row])

    if not all_rows:
        return [], []

    # Maximale Spaltenbreite ermitteln
    max_cols = max(len(r) for r in all_rows)
    # Alle Zeilen auf max_cols auffüllen
    normalized_rows = [r + [""] * (max_cols - len(r)) for r in all_rows]

    if has_header and len(normalized_rows) > 0:
        header_row = normalized_rows[0]
        data_rows = normalized_rows[1:]
        columns = [
            header_row[i] if header_row[i] else f"Spalte {i+1}"
            for i in range(max_cols)
        ]
    else:
        columns = [f"Spalte {i+1}" for i in range(max_cols)]
        data_rows = normalized_rows

    return columns, data_rows


def infer_chart_configuration(columns: list[str], rows: list[list[str]]) -> dict[str, Any]:
    """
    Analysiert Spalten und Werte, um intelligente Defaults vorzuschlagen:
    - Spalte 1 = Datum -> 'timeseries'
    - 2 Spalten und Werte summiert ~100% -> 'doughnut'
    - Textspalte gefolgt von Werten -> 'category_bar'
    """
    if not columns or not rows:
        return {
            "chart_type": "category_bar",
            "x_col": "",
            "series": [],
        }

    x_col = columns[0]
    sample_col0 = [r[0] for r in rows[:15] if len(r) > 0 and r[0]]
    date_matches = sum(1 for v in sample_col0 if parse_flexible_date(v) is not None)
    is_timeseries = len(sample_col0) > 0 and (date_matches / len(sample_col0)) >= 0.6

    value_cols = columns[1:] if len(columns) > 1 else []

    if is_timeseries:
        chart_type = "timeseries"
    elif len(columns) == 2:
        # Prüfen ob Anteile/Summe ~ 100
        sample_vals = [parse_number(r[1]) for r in rows if len(r) > 1]
        valid_vals = [v for v in sample_vals if v is not None]
        total = sum(valid_vals)
        if len(valid_vals) >= 2 and (90.0 <= total <= 110.0 or 0.90 <= total <= 1.10):
            chart_type = "doughnut"
        else:
            chart_type = "category_bar"
    else:
        chart_type = "category_bar"

    series_items = [
        {
            "field": col,
            "label": col,
            "chart_type": "line" if chart_type == "timeseries" else "bar",
            "enabled": True,
        }
        for col in value_cols
    ]

    return {
        "chart_type": chart_type,
        "x_col": x_col,
        "series": series_items,
    }


def _render_doughnut_pie_svg(
    block_data: dict[str, Any],
    columns: list[str],
    rows: list[list[str]],
    embed_fonts: bool = True,
) -> str:
    """Rendert ein Kuchen- oder Ringdiagramm (Pie/Doughnut) im LUKB Corporate Design."""
    # Loch-Prozentzahl berechnen: 0 = Klassischer Kuchen / Pie, >0 = Ringdiagramm / Doughnut
    raw_hole = block_data.get("doughnut_hole_pct")
    if raw_hole is not None:
        try:
            hole_pct = int(raw_hole)
        except (ValueError, TypeError):
            hole_pct = 0 if block_data.get("chart_type") == "pie" else 55
    else:
        hole_pct = 0 if block_data.get("chart_type") == "pie" else 55
    hole_pct = max(0, min(85, hole_pct))

    layout_mode = str(block_data.get("layout") or "column").strip()
    is_column = layout_mode != "full"
    active_palette = resolve_chart_palette(block_data)

    x_col = str(block_data.get("x_col") or (columns[0] if columns else "")).strip()
    x_idx = columns.index(x_col) if x_col in columns else 0

    # Wert-Spalte identifizieren (entweder erste aktivierte Serie oder Spalte nach X)
    val_idx = 1
    series_cfg = block_data.get("series") or []
    for s in series_cfg:
        field = s.get("field") if isinstance(s, dict) else getattr(s, "field", "")
        enabled = s.get("enabled", True) if isinstance(s, dict) else getattr(s, "enabled", True)
        if enabled and field in columns:
            val_idx = columns.index(field)
            break
    if val_idx == x_idx:
        val_idx = 1 if len(columns) > 1 else 0

    slices_raw: list[tuple[str, float]] = []
    for r in rows:
        if len(r) <= max(x_idx, val_idx):
            continue
        cat_label = str(r[x_idx]).strip()
        num_val = parse_number(r[val_idx])
        if num_val is not None and num_val > 0:
            slices_raw.append((cat_label if cat_label else "–", num_val))

    if not slices_raw:
        return _render_empty_state_svg(
            "Keine positiven Zahlenwerte für Kreisdiagramm gefunden",
            f"Spalte '{columns[val_idx] if val_idx < len(columns) else 'Wert'}' enthält keine positiven Zahlen.",
            embed_fonts=embed_fonts,
        )

    total_sum = sum(v for _, v in slices_raw)
    if total_sum <= 1e-9:
        total_sum = 1.0

    # Bis zu 7 Segmente direkt darstellen, Rest in "Übrige" zusammenfassen
    max_segments = 7
    if len(slices_raw) > max_segments:
        sorted_slices = sorted(slices_raw, key=lambda x: x[1], reverse=True)
        top_slices = sorted_slices[: max_segments - 1]
        other_sum = sum(v for _, v in sorted_slices[max_segments - 1 :])
        slices = top_slices + [("Übrige", other_sum)]
    else:
        slices = slices_raw

    svg_w = 680

    show_legend = resolve_show_legend(block_data)
    legend_pos = str(block_data.get("legend_position") or ("right" if not is_column else "bottom")).strip().lower()
    is_legend_right = show_legend and (legend_pos == "right")
    legend_cols = resolve_legend_columns(block_data, default_columns=1 if is_legend_right else 2)
    explicit_leg_cols = resolve_explicit_legend_columns(block_data)

    # Typografie abgestimmt auf Corporate Design über zentrale Konstanten
    _, font_size_cat = get_chart_font_sizes(is_column)
    font_size_val = 19.5 if is_column else 13.5
    row_height = 29.0 if is_column else 24.0

    # Höhe der Chartfläche aus Blockdaten auslesen und skalieren
    _, target_plot_h = compute_plot_height_px(block_data, is_column)

    # Geometrie & Positionierung
    legend_line_h = round(font_size_cat * 1.25, 1)
    bottom_legend_layout: LegendLayout | None = None
    right_legend_lines: list[list[str]] = []
    right_row_y_offsets: dict[int, float] = {}
    if not show_legend:
        cx = 340.0
        r_outer = round(max(50.0, min(220.0, (target_plot_h - 30.0) / 2.0)), 1)
        cy = round(20.0 + r_outer, 1)
        svg_h = int(round(max(cy + r_outer + 20.0, target_plot_h + 24.0)))
    elif is_legend_right:
        left_pad = 16.0
        circle_gap = 20.0
        right_pad = 28.0
        max_legend_w = svg_w - left_pad - circle_gap - right_pad - 120.0

        # Spaltenanzahl ggf. automatisch reduzieren, damit Kreis + Legende in svg_w passen
        eff_right_cols = max(1, min(legend_cols, len(slices)))
        while eff_right_cols > 1:
            test_widths = []
            for c in range(eff_right_cols):
                c_items = [slices[i] for i in range(c, len(slices), eff_right_cols)]
                if c_items:
                    max_c_w = max(
                        _estimate_label_width_px(f"{l} ({(v / total_sum) * 100.0:.1f} %)", font_size_cat) * 1.05
                        for l, v in c_items
                    )
                    test_widths.append(max_c_w + 28.0)
                else:
                    test_widths.append(40.0)
            if sum(test_widths) + (eff_right_cols - 1) * 16.0 <= max_legend_w:
                break
            eff_right_cols -= 1

        legend_cols = eff_right_cols
        col_needed_widths = []
        for c in range(legend_cols):
            c_items = [slices[i] for i in range(c, len(slices), legend_cols)]
            if c_items:
                max_c_w = max(
                    _estimate_label_width_px(f"{l} ({(v / total_sum) * 100.0:.1f} %)", font_size_cat) * 1.05
                    for l, v in c_items
                )
                col_needed_widths.append(max_c_w + 28.0)
            else:
                col_needed_widths.append(40.0)

        legend_needed_w = sum(col_needed_widths) + max(0, legend_cols - 1) * 16.0
        if legend_needed_w > max_legend_w and legend_cols == 1:
            col_needed_widths = [max_legend_w]
            legend_needed_w = max_legend_w

        # Zeilenumbrüche pro Eintrag innerhalb seiner Spalte berechnen
        total_legend_rows = math.ceil(len(slices) / legend_cols)
        right_row_max_lines: dict[int, int] = {}
        for idx, (label, val) in enumerate(slices):
            c_idx = idx % legend_cols
            r_idx = idx // legend_cols
            pct_str = f"{(val / total_sum) * 100.0:.1f} %"
            avail_w = max(40.0, col_needed_widths[c_idx] - 28.0 + 1.0)
            wrap_input = f"{label} ({pct_str.replace(' ', '\u00a0')})"
            lines = [
                ln.replace("\u00a0", " ")
                for ln in (
                    wrap_label_lines(
                        wrap_input,
                        avail_w,
                        font_size_cat,
                        max_lines=3,
                        width_factor=1.05,
                    )
                    or [wrap_input]
                )
            ]
            right_legend_lines.append(lines)
            right_row_max_lines[r_idx] = max(right_row_max_lines.get(r_idx, 1), len(lines))

        acc_y = 0.0
        for r_idx in range(total_legend_rows):
            right_row_y_offsets[r_idx] = acc_y
            acc_y += row_height + max(0, right_row_max_lines.get(r_idx, 1) - 1) * legend_line_h

        max_circle_w = max(80.0, svg_w - left_pad - circle_gap - right_pad - legend_needed_w)
        max_r_from_w = max_circle_w / 2.0
        max_r_from_h = (target_plot_h - 24.0) / 2.0
        r_outer = round(max(35.0, min(max_r_from_h, max_r_from_w)), 1)

        cx = round(left_pad + r_outer, 1)
        lx = round(cx + r_outer + circle_gap, 1)

        legend_total_h = acc_y
        plot_h = max(target_plot_h, 2.0 * r_outer + 24.0, legend_total_h + 24.0)
        top_pad = 18.0
        center_y = top_pad + plot_h / 2.0

        cy = round(center_y, 1)
        legend_start_y = round(center_y - (legend_total_h / 2.0) + (row_height * 0.42), 1)
        svg_h = int(round(top_pad + plot_h + 16.0))
    else:
        # Kreis zentriert, Legende unterhalb
        cx = 340.0
        r_outer = round(max(50.0, min(220.0, (target_plot_h - 30.0) / 2.0)), 1)
        cy = round(20.0 + r_outer, 1)
        legend_start_y = round(cy + r_outer + 35.0, 1)

        legend_left_x = 0.0
        usable_w = svg_w - legend_left_x
        bottom_legend_layout = layout_legend_items(
            labels=[f"{l} ({((v / total_sum) * 100.0):.1f}\u00a0%)" for l, v in slices],
            font_size=font_size_cat,
            max_width=usable_w,
            icon_area_width=22.0,
            item_gap=24.0 if is_column else 18.0,
            row_gap=row_height,
            line_height=legend_line_h,
            explicit_columns=explicit_leg_cols,
            max_lines=3,
        )
        for item in bottom_legend_layout.items:
            item.lines = [ln.replace("\u00a0", " ") for ln in item.lines]
        legend_total_h = bottom_legend_layout.total_height + row_height
        svg_h = int(round(max(legend_start_y + legend_total_h + 16.0, target_plot_h + legend_total_h + 40.0)))

    r_inner = r_outer * (hole_pct / 100.0)

    # Segmente berechnen
    current_angle = -math.pi / 2.0  # Start oben bei 12 Uhr
    paths: list[str] = []

    for idx, (label, val) in enumerate(slices):
        fraction = val / total_sum
        sweep_angle = fraction * 2.0 * math.pi
        start_angle = current_angle
        end_angle = current_angle + sweep_angle
        current_angle = end_angle

        # Punkte auf Außen- und Innenkreis
        x1_out = cx + r_outer * math.cos(start_angle)
        y1_out = cy + r_outer * math.sin(start_angle)
        x2_out = cx + r_outer * math.cos(end_angle)
        y2_out = cy + r_outer * math.sin(end_angle)

        large_arc = 1 if sweep_angle > math.pi else 0
        color = active_palette[idx % len(active_palette)]

        if math.isclose(fraction, 1.0, abs_tol=1e-5):
            # Voller Kreis
            if r_inner > 0:
                d = (
                    f"M {cx} {cy - r_outer} "
                    f"A {r_outer} {r_outer} 0 1 1 {cx} {cy + r_outer} "
                    f"A {r_outer} {r_outer} 0 1 1 {cx} {cy - r_outer} "
                    f"M {cx} {cy - r_inner} "
                    f"A {r_inner} {r_inner} 0 1 0 {cx} {cy + r_inner} "
                    f"A {r_inner} {r_inner} 0 1 0 {cx} {cy - r_inner} Z"
                )
            else:
                d = (
                    f"M {cx} {cy - r_outer} "
                    f"A {r_outer} {r_outer} 0 1 1 {cx} {cy + r_outer} "
                    f"A {r_outer} {r_outer} 0 1 1 {cx} {cy - r_outer} Z"
                )
        else:
            if r_inner > 0:
                x1_in = cx + r_inner * math.cos(start_angle)
                y1_in = cy + r_inner * math.sin(start_angle)
                x2_in = cx + r_inner * math.cos(end_angle)
                y2_in = cy + r_inner * math.sin(end_angle)
                d = (
                    f"M {x1_in:.2f} {y1_in:.2f} "
                    f"L {x1_out:.2f} {y1_out:.2f} "
                    f"A {r_outer} {r_outer} 0 {large_arc} 1 {x2_out:.2f} {y2_out:.2f} "
                    f"L {x2_in:.2f} {y2_in:.2f} "
                    f"A {r_inner} {r_inner} 0 {large_arc} 0 {x1_in:.2f} {y1_in:.2f} Z"
                )
            else:
                d = (
                    f"M {cx:.2f} {cy:.2f} "
                    f"L {x1_out:.2f} {y1_out:.2f} "
                    f"A {r_outer} {r_outer} 0 {large_arc} 1 {x2_out:.2f} {y2_out:.2f} Z"
                )

        paths.append(
            f'    <path d="{d}" fill="{color}" stroke="#FFFFFF" stroke-width="2" stroke-linejoin="round"/>'
        )

    # Legende berechnen
    legend_elements: list[str] = []

    def _format_pie_legend_text(x_pos: float, y_pos: float, lines: list[str], raw_lbl: str, pct_str: str) -> str:
        pct_suffix = f"({pct_str})"
        if len(lines) <= 1:
            safe_lbl = html.escape(raw_lbl)
            return (
                f'    <text x="{x_pos:.1f}" y="{y_pos:.1f}" font-size="{font_size_cat}" fill="{CHART_LEGEND_COLOR}" font-family="{FONT_HEADING}">'
                f'{safe_lbl} <tspan font-family="{FONT_BODY}" fill="{CHART_AXIS_COLOR}">{pct_suffix}</tspan></text>'
            )
        tspans: list[str] = []
        for l_i, line in enumerate(lines):
            dy_attr = "0" if l_i == 0 else f"{legend_line_h:.1f}"
            if l_i == len(lines) - 1 and line.endswith(pct_suffix):
                prefix = line[: -len(pct_suffix)]
                if prefix:
                    tspans.append(f'<tspan x="{x_pos:.1f}" dy="{dy_attr}">{html.escape(prefix)}</tspan>')
                    tspans.append(
                        f'<tspan font-family="{FONT_BODY}" fill="{CHART_AXIS_COLOR}">{html.escape(pct_suffix)}</tspan>'
                    )
                else:
                    tspans.append(
                        f'<tspan x="{x_pos:.1f}" dy="{dy_attr}" font-family="{FONT_BODY}" fill="{CHART_AXIS_COLOR}">{html.escape(pct_suffix)}</tspan>'
                    )
            else:
                tspans.append(f'<tspan x="{x_pos:.1f}" dy="{dy_attr}">{html.escape(line)}</tspan>')
        return (
            f'    <text x="{x_pos:.1f}" y="{y_pos:.1f}" font-size="{font_size_cat}" fill="{CHART_LEGEND_COLOR}" font-family="{FONT_HEADING}">'
            f'{"".join(tspans)}</text>'
        )

    if not show_legend:
        pass
    elif is_legend_right:
        for idx, (label, val) in enumerate(slices):
            color = active_palette[idx % len(active_palette)]
            c_idx = idx % legend_cols
            r_idx = idx // legend_cols
            col_offset = sum(col_needed_widths[k] + 16.0 for k in range(c_idx))
            item_lx = lx + col_offset
            ly = legend_start_y + right_row_y_offsets.get(r_idx, r_idx * row_height)
            pct_str = f"{(val / total_sum) * 100.0:.1f} %"

            legend_elements.append(
                f'    <rect x="{item_lx:.1f}" y="{ly - 13:.1f}" width="14" height="14" rx="2" fill="{color}"/>'
            )
            legend_elements.append(
                _format_pie_legend_text(item_lx + 22.0, ly, right_legend_lines[idx], label, pct_str)
            )
        svg_h = max(svg_h, int(round(cy + r_outer + 25.0)), int(round(legend_start_y + legend_total_h + 20.0)))
    elif bottom_legend_layout and bottom_legend_layout.items:
        for idx, (label, val) in enumerate(slices):
            color = active_palette[idx % len(active_palette)]
            leg_item = bottom_legend_layout.items[idx]
            clx = legend_left_x + leg_item.x_offset
            ly = legend_start_y + leg_item.y_offset
            pct_str = f"{(val / total_sum) * 100.0:.1f} %"

            legend_elements.append(
                f'    <rect x="{clx:.1f}" y="{ly - 13:.1f}" width="14" height="14" rx="2" fill="{color}"/>'
            )
            legend_elements.append(
                _format_pie_legend_text(clx + 22.0, ly, leg_item.lines, label, pct_str)
            )
        svg_h = max(svg_h, int(round(legend_start_y + bottom_legend_layout.total_height + row_height + 15.0)))

    # SVG assembeln (Kein Text im Loch des Pie/Doughnut)
    svg_parts = open_svg_document(svg_w, svg_h, embed_fonts=embed_fonts)
    svg_parts.extend(paths)
    svg_parts.extend(legend_elements)
    svg_parts.append("</svg>")
    return "\n".join(svg_parts)


def _extract_active_category_series_and_rows(
    block_data: dict[str, Any],
    columns: list[str],
    rows: list[list[str]],
    active_palette: list[str],
    embed_fonts: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
    """Extrahiert aktive Wert-Serien und Kategorien-Zeilen für Säulen- und Balkendiagramme."""
    x_col = str(block_data.get("x_col") or (columns[0] if columns else "")).strip()
    x_idx = columns.index(x_col) if x_col in columns else 0

    series_cfg = block_data.get("series") or []
    active_series: list[dict[str, Any]] = []

    if series_cfg:
        for s in series_cfg:
            field = s.get("field") if isinstance(s, dict) else getattr(s, "field", "")
            enabled = s.get("enabled", True) if isinstance(s, dict) else getattr(s, "enabled", True)
            label = s.get("label") if isinstance(s, dict) else getattr(s, "label", "")
            if enabled and field in columns and field != x_col:
                active_series.append(
                    {
                        "field": field,
                        "col_idx": columns.index(field),
                        "label": label if label else field,
                        "color": active_palette[len(active_series) % len(active_palette)],
                    }
                )

    if not active_series:
        for col_i, col in enumerate(columns):
            if col_i != x_idx:
                active_series.append(
                    {
                        "field": col,
                        "col_idx": col_i,
                        "label": col,
                        "color": active_palette[len(active_series) % len(active_palette)],
                    }
                )

    if not active_series:
        return [], [], _render_empty_state_svg(
            "Keine Wert-Spalten ausgewählt",
            "Bitte wählen Sie mindestens eine Spalte für die Werte aus.",
            embed_fonts=embed_fonts,
        )

    categories: list[dict[str, Any]] = []
    for r in rows:
        if len(r) <= x_idx:
            continue
        cat_name = str(r[x_idx]).strip()
        if not cat_name:
            continue
        vals: list[float] = []
        for s in active_series:
            c_idx = s["col_idx"]
            val_f = parse_number(r[c_idx]) if len(r) > c_idx else None
            vals.append(val_f if val_f is not None else 0.0)
        categories.append({"category": cat_name, "values": vals})

    if not categories:
        return [], [], _render_empty_state_svg(
            "Keine Datenzeilen vorhanden",
            "Fügen Sie Tabellendaten mit Kategorien und Werten ein.",
            embed_fonts=embed_fonts,
        )

    return active_series, categories, None


def _build_category_chart_legend(
    block_data: dict[str, Any],
    categories: list[dict[str, Any]],
    active_series: list[dict[str, Any]],
    active_palette: list[str],
    is_column: bool,
    color_by_cat: bool,
    plot_right: float,
    axis_labels_bottom_y: float,
    legend_font_size: float,
    fallback_svg_h: int,
) -> tuple[list[str], int]:
    """Erstellt die SVG-Legende für Kategorie-Säulen- und Balkendiagramme und berechnet `svg_h`."""
    legend_elements: list[str] = []
    if not resolve_show_legend(block_data):
        return legend_elements, fallback_svg_h

    legend_items: list[tuple[str, str]] = []
    if color_by_cat and len(active_series) == 1:
        legend_items = [
            (active_palette[idx % len(active_palette)], cat["category"])
            for idx, cat in enumerate(categories)
        ]
    elif len(active_series) > 1:
        legend_items = [(s["color"], s["label"]) for s in active_series]

    if not legend_items:
        return legend_elements, fallback_svg_h

    legend_left_x = 0.0
    explicit_leg_cols = resolve_explicit_legend_columns(block_data)
    legend_row_gap = 28.0 if is_column else 22.0
    legend_line_h = round(legend_font_size * 1.25, 1)
    legend_layout = layout_legend_items(
        labels=[lbl for _, lbl in legend_items],
        font_size=legend_font_size,
        max_width=plot_right - legend_left_x,
        icon_area_width=22.0,
        item_gap=24.0 if is_column else 18.0,
        row_gap=legend_row_gap,
        line_height=legend_line_h,
        explicit_columns=explicit_leg_cols,
        max_lines=3,
    )

    desired_gap = 32.0 if is_column else 22.0
    external_gap = 12.0 if is_column else 8.0
    legend_top = axis_labels_bottom_y + desired_gap
    legend_start_y = round(legend_top + 13.0, 1)

    for idx, (item_color, raw_lbl) in enumerate(legend_items):
        leg_item = legend_layout.items[idx]
        lx = legend_left_x + leg_item.x_offset
        ly = legend_start_y + leg_item.y_offset
        text_x = lx + 22.0
        legend_elements.append(
            f'    <rect x="{lx:.1f}" y="{ly - 12:.1f}" width="14" height="14" rx="2" fill="{item_color}"/>'
        )
        if len(leg_item.lines) <= 1:
            safe_lbl = html.escape(leg_item.lines[0] if leg_item.lines else raw_lbl)
            legend_elements.append(
                f'    <text x="{text_x:.1f}" y="{ly:.1f}" font-size="{legend_font_size}" fill="{CHART_LEGEND_COLOR}" font-family="{FONT_HEADING}">'
                f'{safe_lbl}</text>'
            )
        else:
            tspans = [
                f'<tspan x="{text_x:.1f}" dy="{0 if l_i == 0 else legend_line_h:.1f}">{html.escape(line)}</tspan>'
                for l_i, line in enumerate(leg_item.lines)
            ]
            legend_elements.append(
                f'    <text x="{text_x:.1f}" y="{ly:.1f}" font-size="{legend_font_size}" fill="{CHART_LEGEND_COLOR}" font-family="{FONT_HEADING}">'
                f'{"".join(tspans)}</text>'
            )

    legend_bottom = legend_start_y + legend_layout.total_height + 4.0
    internal_bottom_pad = max(10.0, desired_gap - external_gap)
    svg_h = int(round(legend_bottom + internal_bottom_pad))
    return legend_elements, svg_h


def _render_vertical_category_bar_svg(
    block_data: dict[str, Any],
    columns: list[str],
    rows: list[list[str]],
    embed_fonts: bool = True,
) -> str:
    """Rendert ein vertikales Kategorie-Säulendiagramm (gruppiert oder gestapelt) mit Legende."""
    layout_mode = str(block_data.get("layout") or "column").strip()
    is_column = layout_mode != "full"
    bar_mode = str(block_data.get("bar_mode") or "grouped").strip()
    color_by_cat = bool(block_data.get("color_by_category", False))
    active_palette = resolve_chart_palette(block_data)

    active_series, categories, empty_svg = _extract_active_category_series_and_rows(
        block_data, columns, rows, active_palette, embed_fonts=embed_fonts
    )
    if empty_svg is not None:
        return empty_svg

    # Y-Wertebereich ermitteln
    y_candidates: list[float] = [0.0]
    if bar_mode == "stacked":
        for cat in categories:
            pos_sum = sum(v for v in cat["values"] if v >= 0)
            neg_sum = sum(v for v in cat["values"] if v < 0)
            y_candidates.append(pos_sum)
            if neg_sum < 0:
                y_candidates.append(neg_sum)
    else:
        for cat in categories:
            for v in cat["values"]:
                y_candidates.append(v)

    raw_min_y = min(y_candidates)
    raw_max_y = max(y_candidates)
    y_ticks = _compute_nice_ticks(raw_min_y, raw_max_y, target_ticks=5)
    y_min = y_ticks[0]
    y_max = y_ticks[-1]
    y_span = max(1e-9, y_max - y_min)
    y_step = y_ticks[1] - y_ticks[0] if len(y_ticks) > 1 else 1.0

    # Geometrie & Typografie
    axis_font_size, legend_font_size = get_chart_font_sizes(is_column)

    y_tick_labels = format_axis_ticks(y_ticks, y_step)
    max_y_label_w = max(
        (_estimate_label_width_px(lbl, axis_font_size) for lbl in y_tick_labels),
        default=16.0,
    )
    y_label_right_x = max(12.0, round(max_y_label_w, 1))
    y_axis_gap = 10.0 if is_column else 8.0

    _, plot_h = compute_plot_height_px(block_data, is_column)

    svg_w = 680
    plot_left = y_label_right_x + y_axis_gap
    plot_right = 676.0
    plot_top = 18.0
    plot_bottom = plot_top + plot_h
    plot_w = plot_right - plot_left

    def y_px(val: float) -> float:
        clamped = max(y_min, min(y_max, val))
        return plot_bottom - ((clamped - y_min) / y_span) * plot_h

    zero_y = y_px(0.0)

    # Säulen-Geometrie
    n_cats = len(categories)
    cat_width = plot_w / max(1, n_cats)
    bar_padding = cat_width * 0.22
    usable_cat_w = cat_width - bar_padding * 2.0

    # Kategorienbeschriftung & Zeilenumbruch vorbereiten
    max_label_w = max(40.0, min(cat_width * 0.82, cat_width - 24.0))
    cat_label_font_size = axis_font_size - 1.0  # z.B. 19.5px in column, 13.0px in full
    label_line_h = round(cat_label_font_size * 1.15, 1)

    wrapped_categories: list[list[str]] = [
        wrap_label_lines(cat["category"], max_label_w, cat_label_font_size, max_lines=3)
        for cat in categories
    ]
    max_label_lines = max((len(lines) for lines in wrapped_categories), default=1)
    first_label_y = plot_bottom + 23.0
    axis_labels_bottom_y = first_label_y + (max_label_lines - 1) * label_line_h + 5.0

    use_cat_colors = color_by_cat and len(active_series) == 1
    bar_elements: list[str] = []
    x_axis_labels: list[str] = []

    for c_idx, cat in enumerate(categories):
        cx_left = plot_left + c_idx * cat_width + bar_padding
        center_x = cx_left + usable_cat_w / 2.0

        # Kategorien-Beschriftung (mit mehrzeiligem Umbruch statt Abschneiden)
        lines = wrapped_categories[c_idx]
        for l_idx, line_txt in enumerate(lines):
            line_y = first_label_y + l_idx * label_line_h
            safe_line = html.escape(line_txt)
            x_axis_labels.append(
                f'    <text x="{center_x:.1f}" y="{line_y:.1f}" text-anchor="middle" '
                f'font-size="{cat_label_font_size}" fill="{CHART_CATEGORY_COLOR}" font-family="{FONT_HEADING}">{safe_line}</text>'
            )

        if bar_mode == "stacked":
            pos_base_y = zero_y
            neg_base_y = zero_y
            for s_idx, s in enumerate(active_series):
                v = cat["values"][s_idx]
                if abs(v) < 1e-9:
                    continue
                color = active_palette[c_idx % len(active_palette)] if use_cat_colors else s["color"]
                v_y = y_px(v)
                b_h = abs(zero_y - v_y)
                if v >= 0:
                    by = pos_base_y - b_h
                    pos_base_y = by
                else:
                    by = neg_base_y
                    neg_base_y = by + b_h
                bar_elements.append(
                    f'    <rect x="{cx_left:.1f}" y="{by:.1f}" width="{usable_cat_w:.1f}" height="{b_h:.1f}" '
                    f'fill="{color}" rx="1"/>'
                )
        else:
            # Gruppierte Säulen
            n_series = len(active_series)
            single_bar_w = usable_cat_w / max(1, n_series)
            for s_idx, s in enumerate(active_series):
                v = cat["values"][s_idx]
                color = active_palette[c_idx % len(active_palette)] if use_cat_colors else s["color"]
                bx = cx_left + s_idx * single_bar_w
                b_h = abs(zero_y - y_px(v))
                by = y_px(v) if v >= 0 else zero_y
                bar_elements.append(
                    f'    <rect x="{bx:.1f}" y="{by:.1f}" width="{max(2.0, single_bar_w - 2.0):.1f}" height="{max(1.0, b_h):.1f}" '
                    f'fill="{color}" rx="2"/>'
                )

    # Legende (exakt vertikal zentriert zwischen Achsenbeschriftung und Quellenangabe)
    legend_elements, svg_h = _build_category_chart_legend(
        block_data=block_data,
        categories=categories,
        active_series=active_series,
        active_palette=active_palette,
        is_column=is_column,
        color_by_cat=color_by_cat,
        plot_right=plot_right,
        axis_labels_bottom_y=axis_labels_bottom_y,
        legend_font_size=legend_font_size,
        fallback_svg_h=int(round(axis_labels_bottom_y + (20.0 if is_column else 14.0))),
    )

    # SVG assembeln
    svg_parts = open_svg_document(svg_w, svg_h, embed_fonts=embed_fonts)

    # Gitterlinien & Y-Achsen-Ticks
    for tick, lbl in zip(y_ticks, y_tick_labels):
        yp = y_px(tick)
        is_zero = math.isclose(tick, 0.0, abs_tol=1e-6)
        line_col = "#002855" if is_zero else "#E2E8F0"
        stroke_w = "1.5" if is_zero else "1.0"

        svg_parts.append(
            f'  <line x1="{plot_left:.1f}" y1="{yp:.1f}" x2="{plot_right:.1f}" y2="{yp:.1f}" stroke="{line_col}" stroke-width="{stroke_w}"/>'
        )
        svg_parts.append(
            f'  <text x="{y_label_right_x:.1f}" y="{yp + 6:.1f}" text-anchor="end" font-size="{axis_font_size}" fill="{CHART_AXIS_COLOR}">{lbl}</text>'
        )

    # Säulen & X-Labels
    svg_parts.extend(bar_elements)
    svg_parts.extend(x_axis_labels)
    svg_parts.extend(legend_elements)
    svg_parts.append("</svg>")
    return "\n".join(svg_parts)


def _render_horizontal_bar_svg(
    block_data: dict[str, Any],
    columns: list[str],
    rows: list[list[str]],
    embed_fonts: bool = True,
) -> str:
    """Rendert ein horizontales Balkendiagramm (Balken von links nach rechts) mit Legende."""
    layout_mode = str(block_data.get("layout") or "column").strip()
    is_column = layout_mode != "full"
    bar_mode = str(block_data.get("bar_mode") or "grouped").strip()
    color_by_cat = bool(block_data.get("color_by_category", False))
    active_palette = resolve_chart_palette(block_data)

    active_series, categories, empty_svg = _extract_active_category_series_and_rows(
        block_data, columns, rows, active_palette, embed_fonts=embed_fonts
    )
    if empty_svg is not None:
        return empty_svg

    x_candidates: list[float] = [0.0]
    if bar_mode == "stacked":
        for cat in categories:
            pos_sum = sum(v for v in cat["values"] if v >= 0)
            neg_sum = sum(v for v in cat["values"] if v < 0)
            x_candidates.append(pos_sum)
            if neg_sum < 0:
                x_candidates.append(neg_sum)
    else:
        for cat in categories:
            for v in cat["values"]:
                x_candidates.append(v)

    raw_min_x = min(x_candidates)
    raw_max_x = max(x_candidates)
    x_ticks = _compute_nice_ticks(raw_min_x, raw_max_x, target_ticks=5)
    x_min = x_ticks[0]
    x_max = x_ticks[-1]
    x_span = max(1e-9, x_max - x_min)
    x_step = x_ticks[1] - x_ticks[0] if len(x_ticks) > 1 else 1.0

    axis_font_size, legend_font_size = get_chart_font_sizes(is_column)
    cat_label_font_size = 20.0 if is_column else 14.0

    # Breitenabschätzung der Kategorienamen auf der linken Seite
    max_cat_w = max(
        (_estimate_label_width_px(cat["category"], cat_label_font_size) for cat in categories),
        default=40.0,
    )
    plot_left = max(70.0, min(260.0, round(max_cat_w, 1) + 14.0))
    plot_right = 672.0
    plot_w = plot_right - plot_left
    plot_top = 18.0

    n_cats = max(1, len(categories))
    _, target_plot_h = compute_plot_height_px(block_data, is_column)

    min_needed_h = n_cats * (24.0 if is_column else 18.0)
    plot_h = max(target_plot_h, min_needed_h)
    row_band_h = plot_h / n_cats
    plot_bottom = plot_top + plot_h

    def x_px(val: float) -> float:
        clamped = max(x_min, min(x_max, val))
        return plot_left + ((clamped - x_min) / x_span) * plot_w

    zero_x = x_px(0.0)
    svg_w = 680

    bar_elements: list[str] = []
    y_axis_labels: list[str] = []

    for c_idx, cat in enumerate(categories):
        band_top = plot_top + c_idx * row_band_h
        cat_center_y = band_top + row_band_h / 2.0
        safe_cat = html.escape(cat["category"])

        y_axis_labels.append(
            f'    <text x="{plot_left - 10:.1f}" y="{cat_center_y + 6:.1f}" text-anchor="end" '
            f'font-size="{cat_label_font_size}" fill="{CHART_CATEGORY_COLOR}" font-family="{FONT_HEADING}">{safe_cat}</text>'
        )

        n_series = len(active_series)
        use_cat_colors = color_by_cat and n_series == 1

        if bar_mode == "stacked":
            stacked_bar_h = max(6.0, min(row_band_h * 0.68, 28.0 if is_column else 22.0))
            by = band_top + (row_band_h - stacked_bar_h) / 2.0
            pos_base_x = zero_x
            neg_base_x = zero_x
            for s_idx, s in enumerate(active_series):
                v = cat["values"][s_idx]
                if abs(v) < 1e-9:
                    continue
                color = active_palette[c_idx % len(active_palette)] if use_cat_colors else s["color"]
                bw = abs(x_px(v) - zero_x)
                if v >= 0:
                    bx = pos_base_x
                    pos_base_x = bx + bw
                else:
                    bx = neg_base_x - bw
                    neg_base_x = bx
                bar_elements.append(
                    f'    <rect x="{bx:.1f}" y="{by:.1f}" width="{max(1.0, bw):.1f}" height="{stacked_bar_h:.1f}" '
                    f'fill="{color}" rx="1"/>'
                )
        else:
            single_bar_h = max(5.0, (row_band_h * 0.72) / max(1, n_series))
            for s_idx, s in enumerate(active_series):
                v = cat["values"][s_idx]
                color = active_palette[c_idx % len(active_palette)] if use_cat_colors else s["color"]
                bx = min(zero_x, x_px(v))
                bw = abs(x_px(v) - zero_x)
                by = band_top + (row_band_h - n_series * single_bar_h) / 2.0 + s_idx * single_bar_h
                bar_elements.append(
                    f'    <rect x="{bx:.1f}" y="{by:.1f}" width="{max(1.0, bw):.1f}" height="{max(2.0, single_bar_h - 2.0):.1f}" '
                    f'fill="{color}" rx="2"/>'
                )

    # Legende (exakt vertikal zentriert zwischen Achsenbeschriftung und Quellenangabe)
    legend_elements, svg_h = _build_category_chart_legend(
        block_data=block_data,
        categories=categories,
        active_series=active_series,
        active_palette=active_palette,
        is_column=is_column,
        color_by_cat=color_by_cat,
        plot_right=plot_right,
        axis_labels_bottom_y=plot_bottom + 28.0,
        legend_font_size=legend_font_size,
        fallback_svg_h=int(round(plot_bottom + (42.0 if is_column else 32.0))),
    )

    svg_parts = open_svg_document(svg_w, svg_h, embed_fonts=embed_fonts)

    # Vertikale Gitterlinien & X-Ticks
    x_tick_labels = format_axis_ticks(x_ticks, x_step)
    for tick, lbl in zip(x_ticks, x_tick_labels):
        xp = x_px(tick)
        is_zero = math.isclose(tick, 0.0, abs_tol=1e-6)
        line_col = "#002855" if is_zero else "#E2E8F0"
        stroke_w = "1.5" if is_zero else "1.0"
        svg_parts.append(
            f'  <line x1="{xp:.1f}" y1="{plot_top:.1f}" x2="{xp:.1f}" y2="{plot_bottom:.1f}" stroke="{line_col}" stroke-width="{stroke_w}"/>'
        )
        svg_parts.append(
            f'  <text x="{xp:.1f}" y="{plot_bottom + 23:.1f}" text-anchor="middle" font-size="{axis_font_size}" fill="{CHART_AXIS_COLOR}">{lbl}</text>'
        )

    svg_parts.extend(bar_elements)
    svg_parts.extend(y_axis_labels)
    svg_parts.extend(legend_elements)
    svg_parts.append("</svg>")
    return "\n".join(svg_parts)


def _render_category_bar_svg(
    block_data: dict[str, Any],
    columns: list[str],
    rows: list[list[str]],
    embed_fonts: bool = True,
) -> str:
    """Rendert ein Kategorie-Diagramm (vertikal als Säulen oder horizontal als Balken) mit Legende."""
    orientation = str(block_data.get("orientation") or "vertical").strip().lower()
    if orientation == "horizontal":
        return _render_horizontal_bar_svg(block_data, columns, rows, embed_fonts=embed_fonts)
    return _render_vertical_category_bar_svg(block_data, columns, rows, embed_fonts=embed_fonts)


def _render_timeseries_svg(
    block_data: dict[str, Any],
    columns: list[str],
    rows: list[list[str]],
    embed_fonts: bool = True,
) -> str:
    """Rendert ein Zeitreihendiagramm aus Wide-Format-Daten über die gemeinsame Timeseries-Engine."""
    layout_mode = str(block_data.get("layout") or "column").strip()
    is_column = layout_mode != "full"
    active_palette = resolve_chart_palette(block_data)

    x_col = str(block_data.get("x_col") or (columns[0] if columns else "")).strip()
    x_idx = columns.index(x_col) if x_col in columns else 0

    series_cfg = block_data.get("series") or []
    configured_series: list[dict[str, Any]] = []

    if series_cfg:
        for s in series_cfg:
            field = s.get("field") if isinstance(s, dict) else getattr(s, "field", "")
            enabled = s.get("enabled", True) if isinstance(s, dict) else getattr(s, "enabled", True)
            label = s.get("label") if isinstance(s, dict) else getattr(s, "label", "")
            ctypes = extract_series_chart_types(s)
            l_style_raw = s.get("line_style") if isinstance(s, dict) else getattr(s, "line_style", "solid")
            l_style = "dashed" if str(l_style_raw or "solid").strip().lower() == "dashed" else "solid"
            y_ax_raw = s.get("y_axis") if isinstance(s, dict) else getattr(s, "y_axis", "left")
            y_ax = "right" if str(y_ax_raw or "left").strip().lower() == "right" else "left"
            if enabled and field in columns and field != x_col:
                configured_series.append(
                    {
                        "field": field,
                        "col_idx": columns.index(field),
                        "label": label if label else field,
                        "chart_type": ctypes[0],
                        "chart_types": ctypes,
                        "line_style": l_style,
                        "y_axis": y_ax,
                        "color": active_palette[len(configured_series) % len(active_palette)],
                    }
                )

    if not configured_series:
        for col_i, col in enumerate(columns):
            if col_i != x_idx:
                configured_series.append(
                    {
                        "field": col,
                        "col_idx": col_i,
                        "label": col,
                        "chart_type": "line",
                        "chart_types": ["line"],
                        "line_style": "solid",
                        "y_axis": "left",
                        "color": active_palette[len(configured_series) % len(active_palette)],
                    }
                )

    if not configured_series:
        return _render_empty_state_svg(
            "Keine Zeitreihen-Spalten ausgewählt",
            "Wählen Sie mindestens eine Spalte für die Zeitreihe aus.",
            embed_fonts=embed_fonts,
        )

    series_points: dict[str, list[tuple[date, float]]] = {s["field"]: [] for s in configured_series}
    all_dates_set: set[date] = set()

    for r in rows:
        if len(r) <= x_idx:
            continue
        d_val = parse_flexible_date(r[x_idx])
        if not d_val:
            continue
        all_dates_set.add(d_val)
        for s in configured_series:
            c_idx = s["col_idx"]
            val_f = parse_number(r[c_idx]) if len(r) > c_idx else None
            if val_f is not None:
                series_points[s["field"]].append((d_val, val_f))

    if len(all_dates_set) < 2:
        return _render_empty_state_svg(
            "Nicht genügend Datums-Punkte vorhanden",
            f"Spalte '{x_col}' muss mindestens 2 gültige Datumsangaben enthalten.",
            embed_fonts=embed_fonts,
        )

    resolved_series: list[dict[str, Any]] = []
    for s in configured_series:
        pts = sorted(series_points[s["field"]], key=lambda x: x[0])
        if not pts:
            continue
        ctypes = s.get("chart_types") or [s["chart_type"]]
        resolved_series.append(
            {
                "label": s["label"],
                "color": s["color"],
                "chart_type": ctypes[0],
                "chart_types": ctypes,
                "chart_types_set": set(ctypes),
                "line_style": s.get("line_style", "solid"),
                "y_axis": s.get("y_axis", "left"),
                "points": pts,
                "points_map": {d: v for d, v in pts},
            }
        )

    if not resolved_series:
        return _render_empty_state_svg(
            "Keine numerischen Werte in den Zeitreihen",
            "Bitte prüfen Sie das Zahlenformat in den ausgewählten Wert-Spalten.",
            embed_fonts=embed_fonts,
        )

    return render_timeseries_svg(
        resolved_series,
        block_data,
        is_column_layout=is_column,
        embed_fonts=embed_fonts,
        rebasing="none",
    )


_logger = logging.getLogger("lukb_cms.custom_chart_generator")
_CUSTOM_CHART_SVG_CACHE = ThreadSafeSvgCache(max_size=256)


def clear_custom_chart_cache() -> None:
    """Leert den In-Memory-SVG-Cache für Custom-Charts."""
    _CUSTOM_CHART_SVG_CACHE.clear()


def _compute_custom_chart_cache_key(
    block_data: dict[str, Any],
    embed_fonts: bool,
) -> str:
    raw_tsv = str(block_data.get("raw_tsv") or "").strip()
    raw_series = block_data.get("series") or []
    normalized_series = []
    for s in raw_series:
        ctypes = extract_series_chart_types(s)
        if isinstance(s, dict):
            normalized_series.append(
                {
                    "field": str(s.get("field") or ""),
                    "label": str(s.get("label") or ""),
                    "chart_type": ctypes[0],
                    "chart_types": ctypes,
                    "line_style": "dashed" if str(s.get("line_style") or "solid").strip().lower() == "dashed" else "solid",
                    "enabled": bool(s.get("enabled", True)),
                    "y_axis": "right" if str(s.get("y_axis") or "left").strip().lower() == "right" else "left",
                }
            )
        else:
            normalized_series.append(
                {
                    "field": str(getattr(s, "field", "") or ""),
                    "label": str(getattr(s, "label", "") or ""),
                    "chart_type": ctypes[0],
                    "chart_types": ctypes,
                    "line_style": "dashed" if str(getattr(s, "line_style", "solid") or "solid").strip().lower() == "dashed" else "solid",
                    "enabled": bool(getattr(s, "enabled", True)),
                    "y_axis": "right" if str(getattr(s, "y_axis", "left") or "left").strip().lower() == "right" else "left",
                }
            )

    user_leg_cols = block_data.get("legend_columns")
    if user_leg_cols is not None and user_leg_cols not in ("", "auto", 0):
        try:
            leg_cols_str = str(int(user_leg_cols))
        except (ValueError, TypeError):
            leg_cols_str = "auto"
    else:
        leg_cols_str = "auto"

    key_payload = {
        "raw_tsv": raw_tsv,
        "has_header": bool(block_data.get("has_header", True)),
        "data_columns": [] if raw_tsv else list(block_data.get("data_columns") or []),
        "data_rows": [] if raw_tsv else [list(r) for r in (block_data.get("data_rows") or [])],
        "chart_type": str(block_data.get("chart_type") or "category_bar").strip().lower(),
        "x_col": str(block_data.get("x_col") or "").strip(),
        "series": normalized_series,
        "layout": str(block_data.get("layout") or "column").strip(),
        "chart_height_mm": str(block_data.get("chart_height_mm") if block_data.get("chart_height_mm") is not None else "36").strip(),
        "palette": resolve_chart_palette(block_data),
        "doughnut_hole_pct": block_data.get("doughnut_hole_pct"),
        "legend_position": str(block_data.get("legend_position") or "").strip().lower(),
        "legend_columns": leg_cols_str,
        "show_legend": resolve_show_legend(block_data),
        "orientation": str(block_data.get("orientation") or "vertical").strip().lower(),
        "color_by_category": bool(block_data.get("color_by_category", False)),
        "bar_mode": str(block_data.get("bar_mode") or "grouped").strip(),
        "y_axis_left": normalize_y_axis_config(block_data.get("y_axis_left")),
        "y_axis_right": normalize_y_axis_config(block_data.get("y_axis_right")),
        "embed_fonts": bool(embed_fonts),
    }
    raw_json = json.dumps(key_payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw_json.encode("utf-8")).hexdigest()


def generate_custom_chart_svg(
    block_data: dict[str, Any],
    embed_fonts: bool = True,
) -> str:
    """
    Haupteinstiegspunkt: Generiert ein druckfertiges LUKB Corporate Design Vektor-SVG
    aus den Wide-Format-Daten eines `custom_chart`-Blocks.
    Nutzt einen Content-Hash-Cache (`_CUSTOM_CHART_SVG_CACHE`), sodass unveränderte
    `custom_chart`-Blöcke bei Autosave und Rendering in 0 ms bedient werden.
    """
    cache_key = _compute_custom_chart_cache_key(block_data, embed_fonts)
    cached_svg = _CUSTOM_CHART_SVG_CACHE.get(cache_key)
    if cached_svg is not None:
        return cached_svg

    try:
        raw_tsv = str(block_data.get("raw_tsv") or "").strip()
        has_header = bool(block_data.get("has_header", True))

        # Daten parsen (entweder neu aus raw_tsv oder aus vorab gespeicherten Feldern)
        if raw_tsv:
            columns, rows = parse_wide_tsv_data(raw_tsv, has_header=has_header)
        else:
            columns = list(block_data.get("data_columns") or [])
            rows = list(block_data.get("data_rows") or [])

        if not columns or not rows:
            result_svg = _render_empty_state_svg(
                "Keine Diagrammdaten vorhanden",
                "Kopieren Sie Daten aus Excel oder einer Tabelle in den Zwischenablagen-Bereich.",
                embed_fonts=embed_fonts,
            )
        else:
            chart_type = str(block_data.get("chart_type") or "category_bar").strip().lower()
            if chart_type in ("doughnut", "pie"):
                result_svg = _render_doughnut_pie_svg(block_data, columns, rows, embed_fonts=embed_fonts)
            elif chart_type == "timeseries":
                result_svg = _render_timeseries_svg(block_data, columns, rows, embed_fonts=embed_fonts)
            else:
                # category_bar (Standard)
                result_svg = _render_category_bar_svg(block_data, columns, rows, embed_fonts=embed_fonts)
    except Exception as exc:
        _logger.warning("Custom-Chart-Rendering fehlgeschlagen: %s", exc)
        return _render_empty_state_svg(
            "Diagramm konnte nicht gerendert werden",
            "Bitte Datenformat und Einstellungen prüfen.",
            embed_fonts=embed_fonts,
        )

    _CUSTOM_CHART_SVG_CACHE.set(cache_key, result_svg)
    return result_svg
