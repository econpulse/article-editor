// ============================================================================
// LUKB Pilatus Club — Exklusives zweispaltiges Publikations-Template (Typst 0.15+)
// Headlines: Yoga for LUKB Light (eigenständiger, exklusiver Club-Charakter)
// Spitzmarken & Fliesstext: Yoga Sans for LUKB (Verwandtschaft zur LUKB)
// Farbpalette: Berry 900 (#2F0823), Berry 700 (#590E40), Berry 500 (#7D1B54),
//              Gold (#6A5646), Black (#000000), Anthrazit (#4D4D4D)
// ============================================================================

#import "../_common/lukb_base.typ": *

#let payload = json(bytes(sys.inputs.at("article_json")))
#let meta = payload.metadata
#let blocks = payload.blocks

#set document(
  title: single-line-title(meta.title),
  author: if meta.authors.len() > 0 { meta.authors.map(a => a.name) } else { ("LUKB Pilatus Club",) }
)

#set text(
  font: font-body,
  weight: "light",
  size: 10pt,
  fill: pilatus-anthrazit,
  lang: "de",
  region: "CH",
  costs: (orphan: 10000%, widow: 10000%)
)

#show strong: set text(font: font-heading, weight: "medium", fill: pilatus-berry-900)

#set par(
  justify: true,
  leading: 0.70em,
  spacing: 2.0em
)

#set list(spacing: 1.0em)
#set enum(spacing: 1.0em)

#set page(
  paper: "a4",
  margin: (top: page-top-margin, bottom: page-bottom-margin, left: page-side-margin, right: page-side-margin),
  background: render-pilatus-page-background(height-ratio: 0.25),
  footer-descent: 12pt,
  footer: render-page-footer(meta, page-font-size: 9.5pt)
)

// Seite 1: Exklusiver Pilatus-Club Hero-Banner (Berry 900 + Pilatus-Relief + Yoga for LUKB Light)
#render-pilatus-header(meta)

// Schutz-Zone auf Seite 1: hält Mengentext, Grafiken und Boxen oberhalb des Pilatus-Reliefs
#place(bottom, scope: "parent", float: true, clearance: 6pt, block(width: 100%, height: 5.0cm)[])

// Zweispaltiger Hauptteil mit Yoga for LUKB Light Headlines, Gold-/Berry-Akzenten & O(N)-Spaltenausgleich
#render-two-column-body(
  blocks,
  gutter: 16pt,
  callout-accent: pilatus-gold,
  callout-bg: rgb("#EFEAE5"),
  callout-border: rgb("#DDD4CB"),
  callout-title-fill: pilatus-berry-900,
  callout-body-fill: pilatus-berry-900,
  textbox-bg: rgb("#E3DDD7"),
  textbox-text-fill: pilatus-anthrazit,
  textbox-heading-fill: pilatus-berry-900,
  quote-accent: pilatus-berry-700,
  heading-below: 0.70em,
  heading-font: font-serif,
  h1-fill: pilatus-berry-900,
  h2-fill: pilatus-berry-700,
  box-title-fill: pilatus-berry-900,
  first-page-bottom-reserve: 5.25cm,
)
