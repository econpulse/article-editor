// ============================================================================
// LUKB Gemeinsames Typst-Basismodul (`templates/_common/lukb_base.typ`)
// Zentrale Corporate-Design-Farben, Schriften, Kopf-/Fusszeilen,
// Inhaltsblock-Renderer sowie 2-Spalten- und Tufte-Layout-Algorithmen.
// ============================================================================

// LUKB Corporate Design Farbpalette
#let lukb-navy = rgb("#002855")
#let lukb-blue = rgb("#005A9C")
#let lukb-blue-50 = rgb("#E4F4FE")
#let lukb-blue-100 = rgb("#BCE2FE")
#let lukb-blue-300 = rgb("#64BEFF")
#let lukb-blue-600 = rgb("#0A94F2")
#let lukb-berry-600 = rgb("#70024C")
#let lukb-berry-800 = rgb("#480C34")
#let lukb-cyan = rgb("#009FE3")
#let lukb-gold = rgb("#C59B27")
#let lukb-text = rgb("#1A2433")
#let lukb-muted = rgb("#5A687C")
#let lukb-surface = rgb("#F4F7FA")
#let lukb-border = rgb("#D6DEE8")

// LUKB Pilatus Club Exklusiv-Farbpalette (Private Banking)
#let pilatus-berry-900 = rgb("#2F0823")
#let pilatus-berry-700 = rgb("#590E40")
#let pilatus-berry-500 = rgb("#7D1B54")
#let pilatus-gold = rgb("#6A5646")
#let pilatus-black = rgb("#000000")
#let pilatus-anthrazit = rgb("#4D4D4D")
#let pilatus-surface = rgb("#F9F7F8")
#let pilatus-border = rgb("#DDD6DA")

// Schriftfamilien gemäss LUKB Corporate Design Vorgabe
#let font-body = ("Yoga Sans for LUKB Light", "Yoga Sans for LUKB", "Calibri Light", "Calibri", "Arial")
#let font-heading = ("Yoga Sans for LUKB Medium", "Yoga Sans for LUKB", "Calibri", "Arial")

#let single-line-title(t) = str(t).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
#let render-title-with-breaks(t) = str(t).replace("\r\n", "\n").replace("\r", "\n").split("\n").map(line => [#line]).join(linebreak())
#let font-bold = ("Yoga Sans for LUKB Bold", "Yoga Sans for LUKB", "Calibri", "Arial")
#let font-serif = ("Yoga for LUKB Light", "Yoga for LUKB", "Georgia", "Cambria", "Times New Roman")

// A4 Seitengeometrie-Konstanten
#let page-w = 595.28pt
#let page-h = 841.89pt
#let page-top-margin = 2cm
#let page-bottom-margin = 2.4cm
#let page-side-margin = 1.5cm
#let page-content-w = page-w - 2 * page-side-margin
#let max-float-h = 520pt

// Tufte-Spaltenmasse (116mm + 8mm + 56mm = 180mm Satzspiegel auf A4 mit 2 x 15mm Rand)
#let tufte-main-w = 116mm
#let tufte-gutter = 8mm
#let tufte-margin-w = 56mm

// ============================================================================
// Hilfsfunktionen (Datum, Textbereinigung, Bildpfade)
// ============================================================================

#let format-pub-date(d) = {
  if d == none or d == "" { return "" }
  let s = str(d).trim()
  let months = ("", "Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")
  let parts = s.split("-")
  if parts.len() == 3 {
    let y = parts.at(0)
    let m-str = parts.at(1)
    let d-part = parts.at(2).slice(0, calc.min(2, parts.at(2).len()))
    if m-str.matches(regex("^\d+$")).len() > 0 and d-part.matches(regex("^\d+$")).len() > 0 {
      let m = int(m-str)
      let day = int(d-part)
      if m >= 1 and m <= 12 {
        return str(day) + ". " + months.at(m) + " " + y
      }
    }
  }
  return s
}

#let clean-pub-title(raw-title) = {
  if raw-title == none { return "" }
  let s = str(raw-title).trim()
  if s.starts-with("\"") and s.ends-with("\"") and s.len() >= 2 {
    s = s.slice(1, s.len() - 1)
  }
  if s.starts-with("«") and s.ends-with("»") and s.len() >= 2 {
    s = s.slice(1, s.len() - 1)
  }
  return s
}

#let resolve-asset-path(p) = {
  if p == none or p == "" { return "" }
  let s = str(p).trim()
  if s.starts-with("/") { s } else { "/" + s }
}

// Interaktive Vorschau-Links für PDF -> Editor-Fokus-Synchronisation
#let _cms-interactive-links = {
  let raw = sys.inputs.at("article_json", default: none)
  if raw == none { false } else { json(bytes(raw)).at("interactive_links", default: false) == true }
}

#let cms-link-block(blk, body) = {
  if not _cms-interactive-links { return body }
  let bid = str(blk.at("id", default: "")).trim()
  if bid == "" { return body }
  link("https://cms-block.invalid/block/" + bid, body)
}

#let cms-link-meta(field-id, body) = {
  if not _cms-interactive-links { return body }
  let fid = str(field-id).trim()
  if fid == "" { return body }
  link("https://cms-block.invalid/meta/" + fid, body)
}

// Misst die tatsächliche gerenderte Zeilenanzahl eines Absatzes in der realen
// Spaltenbreite: Absätze bis <= max-lines (Standard: 5 Zeilen) bleiben unteilbar
// (kein 2+2 / 2+3 Umbruch), längere Absätze fliessen normal und sind über
// `costs: (orphan: 10000%, widow: 10000%)` vor 1-zeiligen Witwen/Waisen geschützt.
#let smart-par(body, max-lines: 5) = layout(avail => context {
  if avail.width <= 0pt or avail.width >= 10000pt {
    body
  } else {
    let h1 = measure(block(width: avail.width)[Ag]).height
    let h2 = measure(block(width: avail.width)[Ag\ Ag]).height
    let line-step = calc.max(1pt, h2 - h1)
    let max-h = h1 + (max-lines - 1) * line-step + 1pt
    let body-h = measure(block(width: avail.width, body)).height
    if body-h <= max-h {
      block(width: 100%, breakable: false, body)
    } else {
      body
    }
  }
})

#let eval-richtext(markup-str, link-blk: none) = {
  let linked-smart-par(body, max-lines: 5) = smart-par(
    if link-blk != none { cms-link-block(link-blk, body) } else { body },
    max-lines: max-lines,
  )
  let res = eval(markup-str, mode: "markup", scope: (smart-par: linked-smart-par))
  if link-blk != none and not markup-str.contains("#smart-par[") {
    cms-link-block(link-blk, res)
  } else {
    res
  }
}

// ============================================================================
// Überlappungsfreie Fusszeile (Seite 1 mit Disclaimer + Seitenzahl im Grid)
// ============================================================================

#let render-page-footer(meta, page-font-size: 9.5pt) = context {
  let page-num = counter(page).get().first()
  let total-pages = counter(page).final().first()
  let page-str = text(font: font-body, weight: "light", size: page-font-size, fill: lukb-muted)[#page-num/#total-pages]
  let disclaimer = str(meta.at("disclaimer", default: "")).trim()

  if page-num == 1 and disclaimer != "" {
    align(top)[
      #block(
        width: 100%,
        inset: (top: 5pt),
        stroke: (top: 0.5pt + black)
      )[
        #grid(
          columns: (1fr, auto),
          column-gutter: 12pt,
          align: (left + bottom, right + bottom),
          [
            #set par(justify: false, leading: 0.25em)
            #cms-link-meta("meta-disclaimer")[
              #text(font: font-body, weight: "light", size: 6.8pt, fill: black)[#disclaimer]
            ]
          ],
          [#page-str]
        )
      ]
    ]
  } else {
    align(top)[
      #block(
        width: 100%,
        inset: (top: 5pt),
        stroke: (top: 0.5pt + lukb-border)
      )[
        #v(2pt)
        #align(right)[
          #page-str
        ]
      ]
    ]
  }
}

// ============================================================================
// Dokumenten-Kopf-Bausteine (Standard & Executive-Briefing)
// ============================================================================

#let render-brand-top-row(meta, inline-date: "") = {
  grid(
    columns: (1fr, auto),
    align(left + top)[
      #image(resolve-asset-path("LUKB-Logo.svg"), height: 30pt)
    ],
    align(right + top)[
      #pad(top: 3.5pt)[
        #let raw-header-series = meta.at("header_series", default: none)
        #let header-series-text = if raw-header-series != none and raw-header-series != "" { raw-header-series } else { "Investment Office News" }
        #cms-link-meta("meta-header-series")[
          // NOTIZ (vorherige Farbe): fill: rgb("#0093D1")
          #text(font: font-heading, weight: "medium", size: 14pt, fill: lukb-blue-600)[
            #header-series-text
          ]
        ]
        #if inline-date != "" [
          #v(3pt)
          #cms-link-meta("meta-pub-date")[
            #text(font: font-body, weight: "light", size: 11pt, fill: lukb-blue-600)[#inline-date]
          ]
        ]
      ]
    ]
  )
}

#let render-tags-row(meta, top-space: 6pt, bottom-space: 0pt) = {
  let tags = meta.at("tags", default: ())
  if tags.len() > 0 [
    #if top-space > 0pt [ #v(top-space) ]
    #cms-link-meta("meta-tags-container")[
      #stack(
        dir: ltr,
        spacing: 5pt,
        ..tags.map(tag => box(
          fill: rgb("#F1F5F9"),
          stroke: 0.5pt + rgb("#CBD5E1"),
          radius: 2pt,
          inset: (x: 5pt, y: 2.5pt),
          outset: 0pt,
          baseline: 0%,
          [#text(font: font-heading, size: 7.5pt, weight: "medium", fill: lukb-navy)[#tag]]
        ))
      )
    ]
    #if bottom-space > 0pt [ #v(bottom-space) ]
  ]
}

#let render-standard-header(meta, title-below: 2.2em, lead-below: 2.2em) = {
  v(-0.75cm)
  let sub-line = if meta.subtitle != "" { meta.subtitle } else if meta.at("category", default: "") != "" { meta.category } else { "" }
  let sub-field-id = if meta.subtitle != "" { "meta-subtitle" } else { "meta-category" }
  let display-date = format-pub-date(meta.publication_date)
  let has-sub = sub-line != ""

  block(
    width: 100%,
    inset: (bottom: 6pt),
  )[
    #render-brand-top-row(meta, inline-date: if not has-sub { display-date } else { "" })
    #if has-sub [
      #v(14pt)
      #grid(
        columns: (1fr, auto),
        gutter: 10pt,
        align(left + bottom)[
          #cms-link-meta(sub-field-id)[
            // NOTIZ (vorherige Farbe): fill: lukb-blue (#005A9C)
            #text(font: font-heading, weight: "medium", size: 10.5pt, fill: lukb-blue-600)[#sub-line]
          ]
        ],
        align(right + bottom)[
          #if display-date != "" [
            #cms-link-meta("meta-pub-date")[
              // NOTIZ (vorherige Farbe): fill: lukb-muted (#5A687C)
              #text(font: font-body, weight: "light", size: 11pt, fill: lukb-blue-600)[#display-date]
            ]
          ]
        ]
      )
      #v(4pt)
    ]

    #block(above: 12pt, below: title-below)[
      #align(left)[
        #set par(justify: false, leading: 0.42em)
        #set text(hyphenate: false)
        #cms-link-meta("meta-title")[
          // NOTIZ (vorherige Farbe): fill: lukb-navy (#002855)
          #text(font: font-heading, weight: "medium", size: 22pt, fill: lukb-blue-600, tracking: -0.015em)[#render-title-with-breaks(meta.title)]
        ]
      ]
    ]

    #if meta.lead != "" [
      #block(above: 0pt, below: lead-below)[
        #align(left)[
          #set par(justify: false, leading: 0.68em)
          #set text(hyphenate: true)
          #cms-link-meta("meta-lead")[
            // NOTIZ (vorherige Farbe/Schrift): fill: lukb-text (#1A2433), font: font-body, weight: "light"
            #text(font: font-bold, weight: "bold", size: 10.8pt, fill: lukb-blue-600)[#meta.lead]
          ]
        ]
      ]
    ]

    #if meta.authors.len() > 0 [
      #cms-link-meta("meta-authors-container")[
        #block(
          width: 100%,
          // NOTIZ (vorherige Farbe): fill: lukb-surface (#F4F7FA)
          fill: lukb-blue-50,
          inset: (x: 10pt, y: 6pt),
          radius: 2pt
        )[
          #text(font: font-heading, weight: "medium", size: 8pt, fill: lukb-navy)[Verfasst von: ]
          #h(4pt)
          #for (idx, a) in meta.authors.enumerate() [
            #if idx > 0 [ #text(fill: lukb-muted)[ · ] ]
            #text(font: font-heading, weight: "medium", size: 8.2pt, fill: lukb-text)[#a.name]
            #if a.role != "" [
              #text(font: font-body, weight: "light", size: 8pt, fill: lukb-muted)[ (#a.role)]
            ]
          ]
        ]
      ]
    ]

    #render-tags-row(meta, top-space: 6pt, bottom-space: 0pt)
  ]
  v(4pt)
}

#let render-executive-header(meta) = {
  v(-0.75cm)
  render-brand-top-row(meta)
  v(12pt)

  // NOTIZ (vorherige Hintergrundfarbe): fill: lukb-navy (#002855)
  block(
    width: 100%,
    fill: lukb-berry-800,
    inset: (x: 16pt, y: 14pt),
    radius: 3pt
  )[
    #grid(
      columns: (1fr, auto),
      align(left + horizon)[
        #let cat-text = meta.at("category", default: "")
        #cms-link-meta("meta-category")[
          // NOTIZ (vorherige Farbe): fill: lukb-blue-600 / lukb-cyan
          #text(font: font-heading, weight: "medium", size: 9pt, fill: lukb-blue-300, tracking: 0.8pt)[
            #if cat-text != "" [LUKB INVESTMENT OFFICE · #upper(cat-text)] else [LUKB INVESTMENT OFFICE]
          ]
        ]
      ],
      align(right + horizon)[
        #cms-link-meta("meta-pub-date")[
          // NOTIZ (vorherige Farbe): fill: lukb-blue-600 / rgb("#D6DEE8")
          #text(font: font-body, weight: "light", size: 10.5pt, fill: lukb-blue-300)[
            #format-pub-date(meta.publication_date)
          ]
        ]
      ]
    )
    #v(6pt)
    #if meta.subtitle != "" [
      #cms-link-meta("meta-subtitle")[
        // NOTIZ (vorherige Farbe): fill: lukb-blue-600 / rgb("#B8C7D9")
        #text(font: font-body, weight: "light", size: 10pt, fill: lukb-blue-300)[#meta.subtitle]
      ]
      #v(3pt)
    ]
    #align(left)[
      #set par(justify: false, leading: 0.42em)
      #set text(hyphenate: false)
      #cms-link-meta("meta-title")[
        // NOTIZ (vorherige Farbe): fill: white (#FFFFFF) / lukb-blue-600
        #text(font: font-heading, weight: "medium", size: 20.5pt, fill: lukb-blue-300, tracking: -0.015em)[#render-title-with-breaks(meta.title)]
      ]
    ]
  ]

  v(0.85em)

  if meta.lead != "" [
    #cms-link-meta("meta-lead")[
      #block(
        width: 100%,
        stroke: (left: 3pt + lukb-cyan),
        inset: (left: 12pt, y: 4pt)
      )[
        #align(left)[
          #set par(justify: false, leading: 0.68em)
          #set text(hyphenate: true)
          // NOTIZ (vorherige Farbe/Schrift): fill: lukb-navy (#002855), font: font-heading, weight: "medium"
          #text(font: font-bold, weight: "bold", size: 10.8pt, fill: lukb-blue-600)[#meta.lead]
        ]
      ]
    ]
    #v(0.85em)
  ]

  if meta.authors.len() > 0 [
    #cms-link-meta("meta-authors-container")[
      #text(font: font-body, weight: "light", size: 8.5pt, fill: lukb-muted)[
        Verfasst von:
        #for (idx, a) in meta.authors.enumerate() [
          #if idx > 0 [ · ]
          #text(font: font-heading, weight: "medium", fill: lukb-text)[#a.name]
          #if a.role != "" [ (#a.role) ]
        ]
      ]
    ]
    #v(3pt)
  ]

  render-tags-row(meta, top-space: 0pt, bottom-space: 6pt)
  line(length: 100%, stroke: 0.6pt + lukb-border)
  v(3pt)
}

// ============================================================================
// Pilatus Club Exklusiv-Header & Pilatus-Relief (Vertikale Strichillustration)
// ============================================================================

#let render-lukb-logo-white(height: 24pt) = {
  let svg-white = "<svg width=\"137\" height=\"32\" viewBox=\"0 0 137 32\" fill=\"none\" xmlns=\"http://www.w3.org/2000/svg\"><path d=\"M40.6068 4H42.7193V12.6632H46.78V14.4615H40.6055V4H40.6068ZM47.7399 11.6444V6.74325H49.7183V10.7446C49.7183 12.093 50.0027 12.9928 51.1717 12.9928C52.3407 12.9928 52.9997 11.9289 52.9997 10.5942V6.74188H54.9932V12.1668C54.9932 12.9764 54.9932 13.8161 55.0684 14.4602H53.1953C53.1652 14.1456 53.1351 13.6957 53.1351 13.1856H53.105C52.6101 13.9802 51.8157 14.6393 50.4525 14.6393C48.8186 14.6393 47.7399 13.455 47.7399 11.6417V11.6444ZM56.3427 12.7822C59.2194 9.50017 60.1792 8.52513 60.4636 8.24068H56.4781V6.74188H62.7415V8.34598C60.0288 11.494 59.0102 12.5579 58.6206 12.9477H62.8769V14.4615H56.3427V12.7822ZM63.5537 10.5641C63.5537 8.24068 65.0973 6.56274 67.4203 6.56274C69.7433 6.56274 70.807 7.89607 70.807 10.6844C70.807 10.8048 70.792 11.0591 70.7769 11.1644H65.6073C65.6374 12.3487 66.5958 13.1132 67.9904 13.1132C68.845 13.1132 69.5942 12.8889 70.2382 12.4841L70.2683 14.1333C69.6093 14.4479 68.7247 14.6434 67.7512 14.6434C65.219 14.6434 63.555 13.1597 63.555 10.5668L63.5537 10.5641ZM68.9626 9.78462C68.9626 8.52513 68.3336 7.98633 67.3437 7.98633C66.4591 7.98633 65.6798 8.5853 65.5758 9.78462H68.9626ZM72.1606 9.03521C72.1606 8.22564 72.1455 7.38598 72.0854 6.74188H73.9736C74.0037 7.0865 74.0337 7.79077 74.0337 8.2106H74.0638C74.4685 7.1918 75.1877 6.56137 76.2815 6.56137C76.5208 6.56137 76.7314 6.57641 76.9405 6.65162L76.8954 8.3747C76.6712 8.29949 76.4606 8.2694 76.2063 8.2694C74.8582 8.2694 74.1978 9.30325 74.1978 11.3121V14.4602H72.1592V9.03385L72.1606 9.03521ZM78.0002 9.14051C78.0002 8.39111 77.9851 7.5665 77.925 6.74188H79.8282C79.8583 7.07145 79.8884 7.62667 79.8884 8.03145H79.9185C80.4872 7.10154 81.3719 6.56274 82.4807 6.56274C84.5343 6.56274 85.2535 7.89607 85.2535 9.96513V14.4615H83.2751V10.7446C83.2751 9.26085 83.1999 8.16684 81.8818 8.16684C81.2228 8.16684 80.6226 8.57162 80.3081 9.1706C80.0839 9.60547 79.9786 10.2044 79.9786 10.9689V14.4615H78.0002V9.14051ZM86.5934 10.5641C86.5934 8.24068 88.1371 6.56274 90.4601 6.56274C92.7831 6.56274 93.8468 7.89607 93.8468 10.6844C93.8468 10.8048 93.8317 11.0591 93.8167 11.1644H88.6471C88.6772 12.3487 89.6356 13.1132 91.0302 13.1132C91.8848 13.1132 92.634 12.8889 93.278 12.4841L93.3081 14.1333C92.6491 14.4479 91.7644 14.6434 90.7909 14.6434C88.2588 14.6434 86.5948 13.1597 86.5948 10.5668L86.5934 10.5641ZM92.0037 9.78462C92.0037 8.52513 91.3748 7.98633 90.3849 7.98633C89.5003 7.98633 88.7209 8.5853 88.617 9.78462H92.0037ZM95.2017 9.03521C95.2017 8.22564 95.1867 7.38598 95.1265 6.74188H97.0147C97.0448 7.0865 97.0749 7.79077 97.0749 8.2106H97.105C97.5097 7.1918 98.2289 6.56137 99.3227 6.56137C99.562 6.56137 99.7725 6.57641 99.9817 6.65162L99.9366 8.3747C99.7124 8.29949 99.5018 8.2694 99.2475 8.2694C97.8994 8.2694 97.239 9.30325 97.239 11.3121V14.4602H95.2004V9.03385L95.2017 9.03521ZM40.6068 17.5385H42.7193V22.095H42.7493C43.1691 21.5549 44.1576 20.3268 44.5623 19.8468L46.5257 17.5385H49.1481L44.7278 22.4246L49.5679 28H46.7212L44.4133 25.1829C44.0236 24.7179 43.3045 23.7593 42.7493 22.9648H42.7193V28.0014H40.6068V17.5398V17.5385ZM49.6144 25.7518C49.6144 24.1327 51.0377 23.2342 53.5849 23.2342C53.8994 23.2342 54.3191 23.2492 54.6787 23.2793V23.2342C54.6637 22.08 54.11 21.5699 52.8657 21.5699C52.0563 21.5699 51.1867 21.8544 50.5127 22.2591L50.4375 20.7002C51.2168 20.2954 52.2956 20.1012 53.2103 20.1012C55.6085 20.1012 56.5519 21.3306 56.5519 23.2492C56.5519 23.8332 56.5218 24.9573 56.5218 25.5426C56.5218 26.4574 56.582 27.4913 56.6271 28H54.8743C54.8592 27.8797 54.8442 27.6103 54.8442 27.386C54.8442 27.2068 54.8592 26.9511 54.8743 26.7118H54.8442C54.3191 27.5815 53.481 28.1504 52.1917 28.1504C50.6932 28.1504 49.6144 27.2506 49.6144 25.7518ZM54.3943 25.827C54.5885 25.4824 54.7088 25.0174 54.7088 24.4485C54.4244 24.4185 54.274 24.4185 54.0498 24.4185C52.461 24.4185 51.5928 24.748 51.5928 25.6479C51.5928 26.3221 52.0276 26.6968 52.7919 26.6968C53.466 26.6968 54.0512 26.4274 54.3957 25.827H54.3943ZM58.2528 22.679C58.2528 21.9296 58.2377 21.105 58.1776 20.2803H60.0808C60.1109 20.6099 60.141 21.1651 60.141 21.5699H60.171C60.7398 20.64 61.6244 20.1012 62.7333 20.1012C64.7869 20.1012 65.5061 21.4345 65.5061 23.5036V28H63.5277V24.2831C63.5277 22.7993 63.4525 21.7053 62.1344 21.7053C61.4754 21.7053 60.8752 22.1101 60.5607 22.7091C60.3365 23.1439 60.2312 23.7429 60.2312 24.5074V28H58.2528V22.679ZM67.8674 25.1829V21.7655H66.3839V20.2817H67.8975V18.6626L69.7857 18.0185V20.2817H71.6287V21.7655H69.7857V24.7781C69.7857 25.9474 70.0099 26.4711 70.9847 26.4711C71.224 26.4711 71.4947 26.426 71.719 26.3508L71.7641 27.8947C71.3895 28.0301 70.8945 28.0889 70.3859 28.0889C68.618 28.0889 67.8687 27.2191 67.8687 25.1815L67.8674 25.1829ZM72.4081 24.1477C72.4081 21.6602 74.057 20.1012 76.529 20.1012C79.001 20.1012 80.5296 21.7053 80.5296 24.1627C80.5296 26.6202 78.8807 28.1791 76.4688 28.1791C74.057 28.1791 72.4081 26.545 72.4081 24.1477ZM78.4172 24.0875C78.4172 22.4985 77.683 21.585 76.4688 21.585C75.2547 21.585 74.5506 22.5149 74.5506 24.1627C74.5506 25.6766 75.2998 26.6503 76.4538 26.6503C77.6078 26.6503 78.4172 25.6766 78.4172 24.0875ZM81.875 22.679C81.875 21.9296 81.86 21.105 81.7998 20.2803H83.703C83.7331 20.6099 83.7632 21.1651 83.7632 21.5699H83.7933C84.3621 20.64 85.2467 20.1012 86.3555 20.1012C88.4092 20.1012 89.1284 21.4345 89.1284 23.5036V28H87.1499V24.2831C87.1499 22.7993 87.0747 21.7053 85.7567 21.7053C85.0976 21.7053 84.4974 22.1101 84.183 22.7091C83.9587 23.1439 83.8534 23.7429 83.8534 24.5074V28H81.875V22.679ZM90.4067 25.7518C90.4067 24.1327 91.8301 23.2342 94.3773 23.2342C94.6918 23.2342 95.1115 23.2492 95.4711 23.2793V23.2342C95.4561 22.08 94.9023 21.5699 93.6581 21.5699C92.8487 21.5699 91.9791 21.8544 91.305 22.2591L91.2298 20.7002C92.0092 20.2954 93.088 20.1012 94.0027 20.1012C96.4008 20.1012 97.3442 21.3306 97.3442 23.2492C97.3442 23.8332 97.3142 24.9573 97.3142 25.5426C97.3142 26.4574 97.3743 27.4913 97.4195 28H95.6666C95.6516 27.8797 95.6365 27.6103 95.6365 27.386C95.6365 27.2068 95.6516 26.9511 95.6666 26.7118H95.6365C95.1115 27.5815 94.2734 28.1504 92.984 28.1504C91.4855 28.1504 90.4067 27.2506 90.4067 25.7518ZM95.1867 25.827C95.3809 25.4824 95.5012 25.0174 95.5012 24.4485C95.2168 24.4185 95.0664 24.4185 94.8422 24.4185C93.2534 24.4185 92.3852 24.748 92.3852 25.6479C92.3852 26.3221 92.82 26.6968 93.5843 26.6968C94.2583 26.6968 94.8435 26.4274 95.1881 25.827H95.1867ZM99.1039 16.6687H101.112V28H99.1039V16.6687ZM104.969 26.7556H104.939C104.939 27.1904 104.909 27.6991 104.879 28H103.021C103.081 27.3559 103.096 26.5012 103.096 25.6916V16.6687H105.075V19.3368C105.075 20.0862 105.06 20.8957 105.03 21.4797H105.06C105.644 20.5949 106.513 20.1012 107.652 20.1012C109.63 20.1012 110.858 21.7504 110.858 24.0725C110.858 26.3945 109.584 28.1791 107.502 28.1791C106.333 28.1791 105.478 27.639 104.969 26.7556ZM108.821 24.1327C108.821 22.6639 108.192 21.6602 107.008 21.6602C105.824 21.6602 105.09 22.7241 105.09 24.1477C105.09 25.5713 105.839 26.6202 106.993 26.6202C108.147 26.6202 108.821 25.5863 108.821 24.1327ZM111.675 25.7518C111.675 24.1327 113.098 23.2342 115.645 23.2342C115.96 23.2342 116.379 23.2492 116.739 23.2793V23.2342C116.724 22.08 116.17 21.5699 114.926 21.5699C114.116 21.5699 113.247 21.8544 112.573 22.2591L112.498 20.7002C113.277 20.2954 114.356 20.1012 115.27 20.1012C117.669 20.1012 118.612 21.3306 118.612 23.2492C118.612 23.8332 118.582 24.9573 118.582 25.5426C118.582 26.4574 118.642 27.4913 118.687 28H116.934C116.919 27.8797 116.904 27.6103 116.904 27.386C116.904 27.2068 116.919 26.9511 116.934 26.7118H116.904C116.379 27.5815 115.541 28.1504 114.252 28.1504C112.753 28.1504 111.675 27.2506 111.675 25.7518ZM116.455 25.827C116.649 25.4824 116.769 25.0174 116.769 24.4485C116.485 24.4185 116.334 24.4185 116.11 24.4185C114.521 24.4185 113.653 24.748 113.653 25.6479C113.653 26.3221 114.088 26.6968 114.852 26.6968C115.526 26.6968 116.111 26.4274 116.456 25.827H116.455ZM120.312 22.679C120.312 21.9296 120.297 21.105 120.236 20.2803H122.14C122.17 20.6099 122.2 21.1651 122.2 21.5699H122.23C122.799 20.64 123.683 20.1012 124.792 20.1012C126.844 20.1012 127.565 21.4345 127.565 23.5036V28H125.586V24.2831C125.586 22.7993 125.511 21.7053 124.193 21.7053C123.534 21.7053 122.934 22.1101 122.62 22.7091C122.395 23.1439 122.29 23.7429 122.29 24.5074V28H120.312V22.679ZM129.338 16.6687H131.377V23.5487H131.407C131.721 23.0988 132.337 22.3344 132.755 21.8256L134.074 20.2817H136.382L133.265 23.7142L136.727 28.0014H134.225L132.726 25.9774C132.322 25.4222 131.753 24.599 131.407 24.0738H131.377V28.0014H129.338V16.6701V16.6687Z\" fill=\"#FFFFFF\"/><path d=\"M0 0V32H31.994V0H0ZM30.7635 30.7692H1.23054V1.23077H30.7635V30.7692Z\" fill=\"#FFFFFF\"/><path d=\"M16.4262 4H28.3023L20.919 16L28.3023 28H16.4262L9.04297 16L16.4262 4Z\" fill=\"#FFFFFF\"/></svg>"
  image(bytes(svg-white), format: "svg", height: height)
}

#let render-pilatus-relief(width: 510pt, height: 68pt, stroke-color: pilatus-berry-700, stroke-width: 0.9pt) = {
  // Exakte Pilatus-Silhouette gemäss Vorlage (scharfer Polygon-Grat, markante Gipfel & rechte Nebenspitze)
  let profile = (
    (0.00, 0.57),
    (0.08, 0.66),
    (0.14, 0.66),
    (0.18, 0.69),
    (0.21, 0.78),
    (0.25, 0.83),
    (0.26, 0.88),
    (0.30, 0.85),
    (0.34, 0.80),
    (0.39, 0.87),
    (0.42, 0.84),
    (0.46, 0.95),
    (0.48, 0.91),
    (0.51, 0.89),
    (0.53, 0.92),
    (0.58, 0.88),
    (0.62, 0.84),
    (0.64, 0.77),
    (0.68, 0.78),
    (0.70, 0.75),
    (0.71, 0.77),
    (0.75, 0.71),
    (0.78, 0.71),
    (0.82, 0.64),
    (0.88, 0.60),
    (0.92, 0.58),
    (0.96, 0.64),
    (1.00, 0.58),
  )
  let n-lines = 380
  let n-prof = profile.len()
  let tone-soft = rgb("#F2ECF0")
  let tone-mid = stroke-color
  let tone-deep = rgb("#E2D4DC")
  box(width: width, height: height, {
    for i in range(n-lines) {
      let t = i / (n-lines - 1)
      // Lineare Interpolation zwischen den exakten Stützpunkten (x, y)
      let h-norm = profile.at(0).at(1)
      for j in range(n-prof - 1) {
        let p0 = profile.at(j)
        let p1 = profile.at(j + 1)
        if t >= p0.at(0) and t <= p1.at(0) {
          let span = calc.max(0.0001, p1.at(0) - p0.at(0))
          let frac = (t - p0.at(0)) / span
          h-norm = p0.at(1) * (1.0 - frac) + p1.at(1) * frac
          break
        }
      }
      let line-h = height * h-norm
      let x = width * t
      // Deterministische Dichte-/Tonvariation für den charakteristischen Strich-Gravur-Effekt
      let slot = calc.rem(i * 17 + calc.rem(i, 7) * 5, 11)
      let w = if slot <= 2 { stroke-width * 0.55 } else if slot <= 7 { stroke-width * 0.85 } else { stroke-width * 1.15 }
      let col = if slot <= 3 { tone-soft } else if slot <= 8 { tone-mid } else { tone-deep }
      place(bottom + left, dx: x, line(start: (0pt, 0pt), end: (0pt, -line-h), stroke: w + col))
    }
  })
}

#let render-pilatus-page-background(height-ratio: 0.25, stroke-color: rgb("#EAE0E6"), stroke-width: 0.72pt) = context {
  if counter(page).get().first() == 1 {
    let relief-h = page-h * height-ratio
    place(bottom + left, dx: 0pt, dy: 0pt)[
      #render-pilatus-relief(width: page-w, height: relief-h, stroke-color: stroke-color, stroke-width: stroke-width)
    ]
  }
}

#let render-pilatus-header(meta) = {
  let title-sz = 30.75pt
  let bottom-gap = 1.5 * title-sz - 8pt
  let kicker-gap = 0.75 * title-sz
  let title-box-h = 64pt
  pad(left: -page-side-margin, right: -page-side-margin, top: -page-top-margin)[
    #block(
      width: page-w,
      height: 202pt,
      fill: pilatus-berry-900,
      stroke: (bottom: 2.2pt + pilatus-gold),
      inset: (x: page-side-margin, top: 1.25cm, bottom: bottom-gap),
    )[
      #set par(spacing: 0pt)
      #grid(
        columns: (auto, 1fr),
        align(left + horizon)[
          #render-lukb-logo-white(height: 24pt)
        ],
        align(right + horizon)[
          #let cat-text = meta.at("category", default: "")
          #let pub-date = format-pub-date(meta.publication_date)
          #if cat-text != "" [
            #cms-link-meta("meta-category")[
              #text(font: font-heading, weight: "medium", size: 8.5pt, fill: white, tracking: 1.0pt)[
                #upper(cat-text)
              ]
            ]
            #if pub-date != "" [ #linebreak() ]
          ]
          #if pub-date != "" [
            #cms-link-meta("meta-pub-date")[
              #text(font: font-body, weight: "light", size: 10.5pt, fill: rgb("#E2D6DC"))[#pub-date]
            ]
          ]
        ]
      )
      #v(1fr)
      #align(center)[
        #text(font: font-heading, weight: "medium", size: 15pt, fill: white, tracking: 0.3pt)[Pilatus Club]
        #v(kicker-gap)
        #block(width: 100%, height: title-box-h)[
          #align(center + horizon)[
            #if meta.subtitle != "" [
              #cms-link-meta("meta-subtitle")[
                #text(font: font-body, weight: "light", size: 9.5pt, fill: rgb("#E8DCE2"), tracking: 0.4pt)[#meta.subtitle]
              ]
              #v(4pt)
            ]
            #set par(justify: false, leading: 0.35em)
            #set text(hyphenate: false)
            #cms-link-meta("meta-title")[
              #text(font: font-serif, weight: "light", size: title-sz, fill: white)[#render-title-with-breaks(meta.title)]
            ]
          ]
        ]
      ]
    ]
  ]

  v(0.95em)

  if meta.lead != "" [
    #cms-link-meta("meta-lead")[
      #block(
        width: 100%,
        stroke: (left: 3pt + pilatus-gold),
        inset: (left: 12pt, y: 4pt)
      )[
        #align(left)[
          #set par(justify: false, leading: 0.65em)
          #set text(hyphenate: true)
          #text(font: font-heading, weight: "medium", size: 10.6pt, fill: pilatus-berry-900)[#meta.lead]
        ]
      ]
    ]
    #v(0.8em)
  ]

  if meta.authors.len() > 0 [
    #cms-link-meta("meta-authors-container")[
      #block(
        width: 100%,
        fill: pilatus-surface,
        inset: (x: 10pt, y: 6pt),
        radius: 2pt,
      )[
        #text(font: font-body, weight: "light", size: 8.5pt, fill: pilatus-anthrazit)[
          Verfasst von:
          #for (idx, a) in meta.authors.enumerate() [
            #if idx > 0 [ · ]
            #text(font: font-heading, weight: "medium", fill: pilatus-berry-900)[#a.name]
            #if a.role != "" [ (#a.role) ]
          ]
        ]
      ]
    ]
    #v(4pt)
  ]

  render-tags-row(meta, top-space: 0pt, bottom-space: 6pt)
  line(length: 100%, stroke: 0.7pt + pilatus-gold)
  v(4pt)
}

// ============================================================================
// Gemeinsame Inhaltsblock-Komponenten
// ============================================================================

#let render-heading(
  level,
  content-text,
  outline-level: none,
  h1-size: 12pt,
  h2-size: 10pt,
  h3-size: 9.8pt,
  above-space: 2.0em,
  h1-below: 8pt,
  below-space: 0.68em,
  link-blk: none,
  heading-font: none,
  h1-fill: none,
  h2-fill: none,
  h3-fill: none,
) = {
  let eff-outline-level = if outline-level != none { outline-level } else { level }
  let sz = if level == 1 { h1-size } else if level == 2 { h2-size } else { h3-size }
  // NOTIZ (vorherige Farben): H1 = lukb-navy, H2 = lukb-blue, H3 = lukb-text
  let col = if level == 1 and h1-fill != none { h1-fill } else if level == 2 and h2-fill != none { h2-fill } else if level >= 3 and h3-fill != none { h3-fill } else { lukb-text }
  let fnt = if heading-font != none { heading-font } else { font-bold }
  let wgt = if heading-font != none { "light" } else { "bold" }
  let lead = if level == 1 { 0.42em } else if level == 2 { 0.38em } else { 0.34em }
  let blw = if level == 1 { h1-below } else { below-space }
  let clean-title = str(content-text).trim()
  let do-outline = clean-title != ""
  if level == 1 {
    block(
      width: 100%,
      sticky: true,
      breakable: false,
      above: above-space,
      below: blw
    )[
      #show heading: it => it.body
      #set text(hyphenate: false)
      #set par(leading: lead, justify: false)
      // NOTIZ (vorherige Schrift): font: font-heading, weight: "medium"
      // TEST: Linie bei H1 testweise entfernt (vorher stack + line(length: 100%, stroke: 0.75pt + lukb-navy))
      #heading(level: eff-outline-level, outlined: do-outline)[#if link-blk != none { cms-link-block(link-blk, text(font: fnt, weight: wgt, size: sz, fill: col)[#content-text]) } else { text(font: fnt, weight: wgt, size: sz, fill: col)[#content-text] }]
    ]
  } else {
    block(
      width: 100%,
      sticky: true,
      breakable: false,
      above: above-space,
      below: blw
    )[
      #show heading: it => it.body
      #set text(hyphenate: false)
      #set par(leading: lead, justify: false)
      // NOTIZ (vorherige Schrift): font: font-heading, weight: "medium"
      #heading(level: eff-outline-level, outlined: do-outline)[#if link-blk != none { cms-link-block(link-blk, text(font: fnt, weight: wgt, size: sz, fill: col)[#content-text]) } else { text(font: fnt, weight: wgt, size: sz, fill: col)[#content-text] }]
    ]
  }
}

#let render-callout(
  title,
  markup-str,
  accent-color: lukb-cyan,
  bg-color: lukb-blue-50,
  border-color: lukb-border,
  title-color: lukb-navy,
  body-color: none,
  title-size: 10pt,
  body-size: 9pt,
  heading-font: none,
) = {
  block(
    width: 100%,
    breakable: false,
    fill: bg-color,
    stroke: (left: 3pt + accent-color, top: 0.5pt + border-color, right: 0.5pt + border-color, bottom: 0.5pt + border-color),
    inset: (x: 11pt, y: 10pt),
    radius: (right: 3pt),
    above: 2.0em,
    below: 1.1em
  )[
    #if title != "" [
      #block(above: 0pt, below: 1.0em)[
        #text(font: if heading-font != none { heading-font } else { font-heading }, weight: if heading-font != none { "light" } else { "medium" }, size: title-size, fill: title-color)[#title]
      ]
    ]
    #set text(size: body-size, fill: if body-color != none { body-color } else { text.fill })
    #if markup-str != none and markup-str.trim() != "" [
      #eval-richtext(markup-str)
    ]
  ]
}

#let place-full-float(blk, box-el) = {
  let pos-mode = blk.at("full_position", default: "auto")
  if pos-mode == "top" {
    place(top, scope: "parent", float: true, clearance: 14pt, box-el)
  } else if pos-mode == "bottom" {
    place(bottom, scope: "parent", float: true, clearance: 14pt, box-el)
  } else {
    context {
      let auto-pos = if here().page() == 1 { bottom } else { top }
      place(auto-pos, scope: "parent", float: true, clearance: 14pt, box-el)
    }
  }
}

#let render-box-title-subtitle(
  title,
  subtitle,
  title-sz,
  sub-sz,
  is-margin: false,
  title-below-with-sub: auto,
  title-below-no-sub: 0pt,
  sub-below: 0pt,
  sticky-blocks: false,
  heading-font: none,
  heading-fill: none,
) = {
  let eff-title-below-sub = if title-below-with-sub == auto { if is-margin { 4.5pt } else { 5.5pt } } else { title-below-with-sub }
  if title != "" [
    #block(sticky: sticky-blocks, breakable: false, above: 0pt, below: if subtitle != "" { eff-title-below-sub } else { title-below-no-sub })[
      #set par(leading: 0.28em, justify: false)
      #text(font: if heading-font != none { heading-font } else { font-heading }, weight: if heading-font != none { "light" } else { "medium" }, size: title-sz, fill: if heading-fill != none { heading-fill } else { lukb-navy })[#title]
    ]
  ]
  if subtitle != "" [
    #block(sticky: sticky-blocks, breakable: false, above: 0pt, below: sub-below)[
      #set par(leading: 0.28em, justify: false)
      #text(font: font-body, weight: "light", size: sub-sz, fill: lukb-muted)[#subtitle]
    ]
  ]
}

#let render-box-source(source, is-margin: false, with-border: false, empty-bottom: false) = {
  let top-pad = if source != "" { if is-margin { 0.5em } else { 0.55em } } else { 0pt }
  let bot-pad = if is-margin { 5pt } else { 6pt }
  if with-border {
    block(
      width: 100%,
      breakable: false,
      stroke: (bottom: 0.6pt + lukb-border),
      inset: (top: top-pad, bottom: bot-pad),
      above: 0pt,
      below: 0pt,
    )[
      #if source != "" [
        #text(font: font-body, weight: "light", size: if is-margin { 6.8pt } else { 7.5pt }, fill: lukb-muted)[#source]
      ]
    ]
  } else if source != "" [
    #block(width: 100%, breakable: false, above: top-pad, below: 0pt)[
      #text(font: font-body, weight: "light", size: if is-margin { 6.8pt } else { 7.5pt }, fill: lukb-muted)[#source]
    ]
  ]
}

#let render-figure-box(blk, is-margin: false, allow-float: true, heading-font: none, heading-fill: none) = {
  let is-floating = allow-float and (not is-margin) and (blk.at("layout", default: "column") == "full") and (not blk.at("_inline_full", default: false))
  let white-in-box = blk.at("_in_textbox", default: false)
  let eff-heading-fill = if white-in-box { lukb-navy } else { heading-fill }
  let title-sz = if is-margin { 8.8pt } else { 10pt }
  let sub-sz = if is-margin { 7.6pt } else { 8.3pt }
  let img-path = resolve-asset-path(blk.at("resolved_image", default: ""))
  let scale-pct = calc.max(75, calc.min(100, int(blk.at("scale_pct", default: 100))))
  let scale-mode = blk.at("scale_mode", default: "proportional")

  let fig-box = block(
    width: 100%,
    breakable: false,
    fill: if white-in-box { white } else { none },
    stroke: (top: 0.75pt + lukb-navy),
    inset: if white-in-box {
      (x: if is-margin { 6pt } else { 8pt }, top: if is-margin { 6pt } else { 7pt }, bottom: if is-margin { 5pt } else { 6pt })
    } else {
      (top: if is-margin { 6pt } else { 7pt }, bottom: if is-margin { 5pt } else { 6pt })
    },
    above: if is-floating { 0pt } else if is-margin { 0.4em } else { 2.0em },
    below: if is-floating { 0pt } else if is-margin { 0.6em } else { 2.0em }
  )[
    #render-box-title-subtitle(
      blk.title,
      blk.subtitle,
      title-sz,
      sub-sz,
      is-margin: is-margin,
      title-below-no-sub: if is-margin { 5pt } else { 6pt },
      sub-below: if is-margin { 5pt } else { 6pt },
      sticky-blocks: true,
      heading-font: heading-font,
      heading-fill: eff-heading-fill,
    )
    #if img-path != "" [
      #if scale-mode == "original" [
        #layout(avail => context {
          let orig = measure(image(img-path))
          if orig.width < avail.width {
            align(left)[#image(img-path, width: orig.width)]
          } else {
            align(center)[#image(img-path, width: 100%)]
          }
        })
      ] else if scale-pct < 100 and scale-mode == "squeeze_y" [
        #layout(avail => context {
          let probe = measure(image(img-path, width: avail.width))
          let target-h = probe.height * (scale-pct / 100.0)
          align(left)[
            #image(img-path, width: 100%, height: target-h, fit: "stretch")
          ]
        })
      ] else if scale-pct < 100 [
        #align(left)[
          #image(img-path, width: scale-pct * 1%)
        ]
      ] else [
        #align(center)[
          #image(img-path, width: 100%)
        ]
      ]
    ] else [
      #rect(
        width: 100%,
        height: if is-margin { 75pt } else { 95pt },
        fill: lukb-surface,
        stroke: (paint: lukb-border, dash: "dashed")
      )[
        #align(center + horizon)[
          #text(size: if is-margin { 7.5pt } else { 8.5pt }, fill: lukb-muted)[Grafik-Platzhalter (Bitte SVG oder PNG im Editor hochladen)]
        ]
      ]
    ]
    #render-box-source(blk.source, is-margin: is-margin)
  ]

  if is-floating {
    place-full-float(blk, fig-box)
  } else {
    fig-box
  }
}

#let render-table-box(blk, is-margin: false, allow-float: true, style-variant: "navy", heading-font: none, heading-fill: none) = {
  let cols = blk.columns
  let rows = blk.rows
  let col-count = if cols.len() > 0 { cols.len() } else { 1 }

  let aligns = cols.map(c => {
    if c.align == "right" { right + top }
    else if c.align == "center" { center + top }
    else { left + top }
  })

  let fallback-w = if cols.len() > 0 { 100.0 / cols.len() } else { 100.0 }
  let col-widths = cols.map(c => {
    let raw-w = float(c.at("width", default: fallback-w))
    let safe-w = if raw-w > 0 { raw-w } else { fallback-w }
    safe-w * 1fr
  })

  let is-floating = allow-float and (not is-margin) and (blk.at("layout", default: "column") == "full") and (not blk.at("_inline_full", default: false))
  let has-source = (blk.source != "")
  let is-long-table = (rows.len() > 8)
  let can-break = is-long-table and (not is-floating) and (not is-margin)

  let is-factsheet = (style-variant == "factsheet")
  let raw-font-step = int(blk.at("font_size_step", default: 0))
  let font-step = if raw-font-step >= 1 { 1 } else if raw-font-step <= -2 { -2 } else if raw-font-step <= -1 { -1 } else { 0 }
  let font-delta-pt = font-step * 0.7
  let title-sz = if is-factsheet { 8.5pt } else if is-margin { 8.8pt } else { 10pt }
  let sub-sz = if is-factsheet { 7.2pt } else if is-margin { 7.6pt } else { 8.3pt }
  let hdr-sz = if font-step == 1 {
    if is-margin { 8.6pt } else { 10pt }
  } else {
    calc.max(5.0, (if is-factsheet { 7.2 } else if is-margin { 7.4 } else { 8.2 }) + font-delta-pt) * 1pt
  }
  let cell-sz = if font-step == 1 {
    if is-margin { 8.6pt } else { 10pt }
  } else {
    calc.max(5.0, (if is-factsheet { 7.0 } else if is-margin { 7.4 } else { 8.3 }) + font-delta-pt) * 1pt
  }
  let pad-x = if is-factsheet { 3pt } else if is-margin { 3.5pt } else { 6pt }
  let raw-row-step = int(blk.at("row_spacing_step", default: 0))
  let row-step = if raw-row-step <= -2 { -2 } else if raw-row-step >= 0 { 0 } else { -1 }
  let base-pad-y = if is-factsheet { 1.8pt } else if is-margin { 3pt } else { 5pt }
  let pad-y = if row-step == -2 {
    calc.max(1.0pt, base-pad-y * 0.4)
  } else if row-step == -1 {
    calc.max(1.2pt, base-pad-y * 0.65)
  } else {
    base-pad-y
  }
  let is-tufte-style = (style-variant == "tufte")
  let table-design = blk.at("table_design", default: "lukb_design")
  let is-white-design = (table-design == "white")
  let is-lukb-design = (table-design == "lukb_design") or is-white-design
  let in-box = blk.at("_in_box", default: false)
  let in-colored-box = blk.at("_in_textbox", default: false) or (in-box and not is-factsheet)
  let white-in-box = is-white-design and in-colored-box
  let box-line-col = if in-box and not is-white-design { rgb("#94A3B8") } else { lukb-border }

  let tbl-box = block(
    width: 100%,
    breakable: can-break,
    fill: if white-in-box { white } else { none },
    inset: if white-in-box { (x: if is-margin { 6pt } else { 8pt }, top: 0pt, bottom: if is-margin { 5pt } else { 6pt }) } else { (:) },
    above: if is-floating { 0pt } else if is-factsheet { 0.35em } else if is-margin { 0.4em } else { 2.0em },
    below: if is-floating { 0pt } else if is-factsheet { 0.45em } else if is-margin { 0.6em } else { 2.0em }
  )[
    #set par(justify: false)
    #block(
      width: 100%,
      sticky: true,
      breakable: false,
      stroke: if is-white-design { none } else { (top: if is-factsheet { 0.6pt + lukb-navy } else { 0.75pt + lukb-navy }) },
      inset: (top: if is-factsheet { 4pt } else if is-margin { 6pt } else { 7pt }),
      above: 0pt,
      below: if blk.title != "" or blk.subtitle != "" { if is-factsheet { 3pt } else if is-margin { 5pt } else { 6pt } } else { 2pt }
    )[
      #render-box-title-subtitle(
        blk.title,
        blk.subtitle,
        title-sz,
        sub-sz,
        is-margin: is-margin,
        title-below-with-sub: if is-margin { 4pt } else { 5.5pt },
        heading-font: heading-font,
        heading-fill: heading-fill,
      )
    ]

    #set table.cell(breakable: false)
    #let show-header = blk.at("show_header", default: true)
    #let highlight-last = blk.at("highlight_last_row", default: false)
    #let rows-typst = blk.at("rows_typst", default: ())
    #let merges = blk.at("merges", default: ())
    #let has-merge-in-last-row = rows.len() > 0 and merges.any(m => int(m.at("row", default: 0)) + int(m.at("rowspan", default: 1)) >= rows.len())
    #let split-last-row-for-source = is-long-table and has-source and rows.len() > 0 and (not has-merge-in-last-row)
    #let main-rows-count = if split-last-row-for-source { rows.len() - 1 } else { rows.len() }
    #let render-row-cells(r-idx, row-dict, is-total) = {
      let row-typst = if r-idx < rows-typst.len() { rows-typst.at(r-idx) } else { none }
      let cells = ()
      for (c-idx, c) in cols.enumerate() {
        let covered-by = merges.find(m => {
          let mr = int(m.at("row", default: 0))
          let mc = int(m.at("col", default: 0))
          let mrs = int(m.at("rowspan", default: 1))
          let mcs = int(m.at("colspan", default: 1))
          r-idx >= mr and r-idx < mr + mrs and c-idx >= mc and c-idx < mc + mcs
        })
        let is-covered-non-origin = covered-by != none and not (int(covered-by.at("row", default: 0)) == r-idx and int(covered-by.at("col", default: 0)) == c-idx)
        if not is-covered-non-origin {
          let cell-val = row-dict.at(c.field, default: "")
          let cell-content = if row-typst != none and c.field in row-typst {
            let cell-markup = str(row-typst.at(c.field))
            if cell-markup.trim() != "" { eval(cell-markup, mode: "markup") } else []
          } else {
            [#cell-val]
          }
          let cell-justify = (c.align == "justify")
          let rendered-content = [
            #set par(justify: cell-justify)
            #(if is-total {
              text(font: font-heading, weight: "medium", size: cell-sz, fill: if is-lukb-design { lukb-text } else { lukb-navy })[#cell-content]
            } else {
              text(font: font-body, weight: "light", size: cell-sz, fill: lukb-text)[#cell-content]
            })
          ]
          if covered-by != none {
            let mrs = calc.max(1, int(covered-by.at("rowspan", default: 1)))
            let mcs = calc.max(1, int(covered-by.at("colspan", default: 1)))
            cells.push(table.cell(rowspan: mrs, colspan: mcs, rendered-content))
          } else {
            cells.push(rendered-content)
          }
        }
      }
      cells
    }

    #set text(hyphenate: true)
    #table(
      columns: col-widths,
      align: aligns,
      stroke: (x, y) => if is-lukb-design {
        (
          top: if show-header {
            if y == 0 { none } else if y == 1 { 0.7pt + lukb-text } else { 0.45pt + box-line-col }
          } else {
            if y == 0 { none } else { 0.45pt + box-line-col }
          },
          bottom: if show-header {
            if y == 0 or (not split-last-row-for-source and y == main-rows-count) { 0.7pt + lukb-text } else { 0.45pt + box-line-col }
          } else {
            if not split-last-row-for-source and main-rows-count > 0 and y == main-rows-count - 1 { 0.7pt + lukb-text } else { 0.45pt + box-line-col }
          },
          left: none,
          right: none,
        )
      } else {
        (
          top: if show-header {
            if y == 0 { 0.8pt + lukb-navy } else if y == 1 { 0.8pt + lukb-navy } else { 0.4pt + box-line-col }
          } else {
            if y == 0 { 0.8pt + lukb-navy } else { 0.4pt + box-line-col }
          },
          bottom: if show-header {
            if not split-last-row-for-source and y == main-rows-count { 0.8pt + lukb-navy } else if is-tufte-style { none } else { 0.4pt + box-line-col }
          } else {
            if not split-last-row-for-source and main-rows-count > 0 and y == main-rows-count - 1 { 0.8pt + lukb-navy } else if is-tufte-style { none } else { 0.4pt + box-line-col }
          },
          ..(if in-box {
            (
              left: if x == 0 { if show-header and y == 0 { 0.8pt + lukb-navy } else { 0.4pt + box-line-col } } else { none },
              right: if x == cols.len() - 1 { if show-header and y == 0 { 0.8pt + lukb-navy } else { 0.4pt + box-line-col } } else { none },
            )
          } else if is-tufte-style {
            (left: none, right: none)
          } else {
            (:)
          })
        )
      },
      fill: (x, y) => if is-lukb-design {
        if in-box and not is-white-design {
          // Variante A: transparent auf Box-Farbe, Summenzeile dezent aufgehellt
          if show-header {
            if highlight-last and y == rows.len() { lukb-blue-50 } else { none }
          } else {
            if rows.len() > 0 and highlight-last and y == rows.len() - 1 { lukb-blue-50 } else { none }
          }
        } else {
          if show-header {
            if y == 0 { white }
            else if highlight-last and y == rows.len() { lukb-blue-100 }
            else { white }
          } else {
            if rows.len() > 0 and highlight-last and y == rows.len() - 1 { lukb-blue-100 }
            else { white }
          }
        }
      } else {
        if in-box {
          // Variante B: zartes Zebra (Box-Farbe / lukb-blue-50)
          if show-header {
            if y == 0 { if is-tufte-style { lukb-surface } else { lukb-navy } }
            else if highlight-last and y == rows.len() { rgb("#9FD3FC") }
            else if calc.even(y) { lukb-blue-50 }
            else { none }
          } else {
            if rows.len() > 0 and highlight-last and y == rows.len() - 1 { rgb("#9FD3FC") }
            else if calc.odd(y) { lukb-blue-50 }
            else { none }
          }
        } else {
          if show-header {
            if y == 0 { if is-tufte-style { lukb-surface } else { lukb-navy } }
            else if highlight-last and y == rows.len() { rgb("#E6EEF7") }
            else if calc.even(y) { if is-tufte-style { rgb("#FAFBFD") } else { lukb-surface } }
            else { white }
          } else {
            if rows.len() > 0 and highlight-last and y == rows.len() - 1 { rgb("#E6EEF7") }
            else if calc.odd(y) { if is-tufte-style { rgb("#FAFBFD") } else { lukb-surface } }
            else { white }
          }
        }
      },
      inset: (x: pad-x, y: pad-y),
      ..(if show-header {
        (
          table.header(
            repeat: true,
            ..cols.map(c => [
              #set par(justify: false)
              #text(
                font: font-heading,
                weight: "medium",
                size: hdr-sz,
                fill: if is-lukb-design { lukb-text } else if is-tufte-style { lukb-navy } else { white }
              )[#c.title]
            ]),
          ),
        )
      } else {
        ()
      }),
      ..for (r-idx, row-dict) in rows.slice(0, main-rows-count).enumerate() {
        let is-total = highlight-last and (r-idx == rows.len() - 1)
        render-row-cells(r-idx, row-dict, is-total)
      },
      ..(if split-last-row-for-source {
        let last-idx = rows.len() - 1
        let last-row = rows.last()
        let is-total = highlight-last
        let last-bg = if is-lukb-design {
          if is-total { lukb-blue-100 } else { white }
        } else {
          if is-total { rgb("#E6EEF7") } else if calc.even(last-idx + (if show-header { 1 } else { 0 })) { if is-tufte-style { rgb("#FAFBFD") } else { lukb-surface } } else { white }
        }
        (
          table.cell(
            colspan: col-count,
            breakable: false,
            inset: 0pt,
            stroke: none,
            fill: none,
            [
              #grid(
                columns: col-widths,
                inset: (x: pad-x, y: pad-y),
                align: aligns,
                stroke: (x, y) => if is-lukb-design {
                  (
                    top: none,
                    bottom: 0.7pt + lukb-text,
                    left: none,
                    right: none,
                  )
                } else {
                  (
                    top: none,
                    bottom: 0.8pt + lukb-navy,
                    ..(if is-tufte-style { (left: none, right: none) } else { (:) })
                  )
                },
                fill: (x, y) => last-bg,
                ..render-row-cells(last-idx, last-row, is-total)
              )
              #render-box-source(blk.source, is-margin: is-margin, with-border: false)
            ]
          ),
        )
      } else {
        ()
      })
    )

    #if not split-last-row-for-source [
      #render-box-source(blk.source, is-margin: is-margin, with-border: false)
    ]
  ]

  if is-floating {
    place-full-float(blk, tbl-box)
  } else {
    tbl-box
  }
}

#let render-media-text-media(media-blk, is-compact: false) = {
  let mtype = media-blk.at("type", default: "figure")
  if mtype == "table" {
    let bcopy = media-blk
    bcopy.insert("_inline_full", true)
    render-table-box(bcopy, is-margin: is-compact, allow-float: false)
  } else {
    let img-path = resolve-asset-path(media-blk.at("resolved_image", default: ""))
    let has-meta = (str(media-blk.at("title", default: "")).trim() != "") or (str(media-blk.at("subtitle", default: "")).trim() != "") or (str(media-blk.at("source", default: "")).trim() != "")
    if has-meta {
      let bcopy = media-blk
      bcopy.insert("_inline_full", true)
      render-figure-box(bcopy, is-margin: is-compact, allow-float: false)
    } else if img-path != "" {
      image(img-path, width: 100%)
    } else {
      rect(
        width: 100%,
        height: 60pt,
        fill: lukb-surface,
        stroke: (paint: lukb-border, dash: "dashed")
      )[
        #align(center + horizon)[
          #text(size: 7.5pt, fill: lukb-muted)[Grafik-Platzhalter]
        ]
      ]
    }
  }
}

#let render-media-text-box(blk, is-margin: false, allow-float: true, heading-font: none, heading-fill: none) = {
  let is-floating = allow-float and (not is-margin) and (blk.at("layout", default: "full") == "full") and (not blk.at("_inline_full", default: false))
  let style-preset = blk.at("style_preset", default: "plain")
  let is-zebra = (style-preset == "zebra")
  let is-card = (style-preset == "card")
  let zebra-idx = blk.at("_zebra_index", default: 0)
  let zebra-last = blk.at("_zebra_last", default: true)

  let fill-col = if is-zebra {
    if calc.even(zebra-idx) { lukb-surface } else { white }
  } else if is-card {
    white
  } else {
    none
  }
  let box-stroke = if is-card {
    0.6pt + lukb-border
  } else if is-zebra {
    (top: 0.4pt + rgb("#E6ECF2"), bottom: 0.4pt + rgb("#E6ECF2"))
  } else {
    none
  }
  let box-inset = if is-zebra {
    (x: 10pt, y: 9pt)
  } else if is-card {
    (x: 11pt, y: 10pt)
  } else {
    (x: 0pt, y: 3pt)
  }
  let box-above = if is-floating {
    0pt
  } else if is-zebra {
    if zebra-idx == 0 { 0.9em } else { 0pt }
  } else {
    1.0em
  }
  let box-below = if is-floating {
    0pt
  } else if is-zebra {
    if zebra-last { 0.9em } else { 0pt }
  } else {
    1.0em
  }

  let title-txt = str(blk.at("title_typst", default: blk.at("title", default: ""))).trim()
  let text-markup = str(blk.at("typst_markup", default: "")).trim()
  let aside-markup = str(blk.at("aside_typst_markup", default: "")).trim()
  let has-aside = aside-markup != ""
  let raw-pos = blk.at("media_position", default: "auto")
  let media-pct = float(blk.at("media_width_pct", default: 30))
  let aside-pct = float(blk.at("aside_width_pct", default: 26))
  let media-blk = blk.at("media", default: (:))

  let box-el = block(
    width: 100%,
    breakable: false,
    fill: fill-col,
    stroke: box-stroke,
    radius: if is-card { 3pt } else { 0pt },
    inset: box-inset,
    above: box-above,
    below: box-below,
  )[
    #if title-txt != "" [
      #block(above: 0pt, below: 6pt)[
        #text(font: if heading-font != none { heading-font } else { font-heading }, weight: if heading-font != none { "light" } else { "medium" }, size: 10pt, fill: if heading-fill != none { heading-fill } else { lukb-navy })[#title-txt]
      ]
    ]
    #layout(bounds => {
      let eff-pos = if raw-pos == "auto" {
        if bounds.width >= 360pt { "left" } else { "top" }
      } else {
        raw-pos
      }
      let is-compact = bounds.width < 360pt
      let media-el = render-media-text-media(media-blk, is-compact: is-compact)
      let text-el = [
        #set par(justify: false, leading: 0.48em, spacing: 0.65em)
        #if text-markup != "" [
          #eval-richtext(text-markup)
        ]
      ]
      let aside-el = if has-aside {
        [
          #set par(justify: false, leading: 0.42em, spacing: 0.55em)
          #set text(size: 8.6pt, fill: lukb-text)
          #eval-richtext(aside-markup)
        ]
      } else {
        none
      }

      if eff-pos == "left" or eff-pos == "right" {
        let text-pct = if has-aside { calc.max(20.0, 100.0 - media-pct - aside-pct) } else { calc.max(20.0, 100.0 - media-pct) }
        if eff-pos == "left" {
          if has-aside {
            grid(
              columns: (media-pct * 1fr, text-pct * 1fr, aside-pct * 1fr),
              column-gutter: 14pt,
              align: (top + left, top + left, top + left),
              media-el, text-el, aside-el,
            )
          } else {
            grid(
              columns: (media-pct * 1fr, text-pct * 1fr),
              column-gutter: 14pt,
              align: (top + left, top + left),
              media-el, text-el,
            )
          }
        } else {
          if has-aside {
            grid(
              columns: (text-pct * 1fr, media-pct * 1fr, aside-pct * 1fr),
              column-gutter: 14pt,
              align: (top + left, top + left, top + left),
              text-el, media-el, aside-el,
            )
          } else {
            grid(
              columns: (text-pct * 1fr, media-pct * 1fr),
              column-gutter: 14pt,
              align: (top + left, top + left),
              text-el, media-el,
            )
          }
        }
      } else if eff-pos == "bottom" {
        stack(
          spacing: 8pt,
          text-el,
          media-el,
          ..(if has-aside { (aside-el,) } else { () })
        )
      } else {
        stack(
          spacing: 8pt,
          media-el,
          text-el,
          ..(if has-aside { (aside-el,) } else { () })
        )
      }
    })
  ]

  if is-floating {
    place-full-float(blk, box-el)
  } else {
    box-el
  }
}

#let render-quote-box(
  quote-text,
  author,
  source,
  accent-color: lukb-cyan,
  is-margin: false,
  tufte-style: false,
) = {
  let q-sz = if is-margin { 8.8pt } else { 10.2pt }
  block(
    width: 100%,
    breakable: false,
    stroke: (left: 3pt + accent-color),
    fill: if tufte-style { none } else { rgb("#F8FAFC") },
    inset: if tufte-style { (left: 9pt, top: 4pt, bottom: 4pt) } else { (left: 11pt, right: 8pt, y: 7pt) },
    radius: (right: 2pt),
    above: 1.1em,
    below: 1.1em
  )[
    #set par(leading: if tufte-style { 0.45em } else { 0.38em }, justify: false)
    #if tufte-style [
      #text(font: font-heading, weight: "medium", size: q-sz, fill: lukb-navy)[«#quote-text»]
    ] else [
      #text(font: font-heading, style: "italic", size: q-sz, fill: lukb-navy)[#quote-text]
    ]
    #if author != "" or source != "" [
      #v(4pt)
      #if author != "" [
        #text(font: font-heading, weight: "medium", size: 8.5pt, fill: lukb-navy)[#author]
      ]
      #if author != "" and source != "" [
        #text(size: 8.5pt, fill: lukb-muted)[ · ]
      ]
      #if source != "" [
        #text(font: font-body, weight: "light", size: 8pt, fill: lukb-muted)[#source]
      ]
    ]
  ]
}

#let render-kpi-cards-box(blk, is-margin: false, allow-float: true, heading-font: none, heading-fill: none) = {
  let is-floating = allow-float and (not is-margin) and (blk.at("layout", default: "full") == "full") and (not blk.at("_inline_full", default: false))
  let title-txt = str(blk.at("title", default: "")).trim()
  let sub-txt = str(blk.at("subtitle", default: "")).trim()
  let src-txt = str(blk.at("source", default: "")).trim()
  let cards = blk.at("cards", default: ())
  let style-preset = blk.at("style_preset", default: "tint")
  let req-cols = int(blk.at("columns_count", default: 0))

  let title-sz = if is-margin { 8.8pt } else { 10pt }
  let sub-sz = if is-margin { 7.6pt } else { 8.3pt }

  let render-single-kpi-card(card, card-h: auto) = {
    let accent-col = rgb(card.at("accent_hex", default: "#002855"))
    let tint-col = rgb(card.at("tint_hex", default: "#EEF3F8"))
    let badge-col = rgb(card.at("badge_hex", default: "#DCE6F2"))
    let border-col = rgb(card.at("border_hex", default: "#C2D1E2"))

    let card-fill = if style-preset == "tint" {
      tint-col
    } else if style-preset == "card_accent_left" {
      rgb("#FAFBFD")
    } else {
      white
    }

    let card-stroke = if style-preset == "tint" {
      0.6pt + border-col
    } else if style-preset == "card_accent_top" {
      (top: 2.2pt + accent-col, left: 0.6pt + lukb-border, right: 0.6pt + lukb-border, bottom: 0.6pt + lukb-border)
    } else if style-preset == "card_accent_left" {
      (left: 2.8pt + accent-col, top: 0.6pt + lukb-border, right: 0.6pt + lukb-border, bottom: 0.6pt + lukb-border)
    } else {
      0.6pt + lukb-border
    }

    let icon-path = resolve-asset-path(card.at("resolved_icon", default: ""))
    let lbl-txt = str(card.at("label", default: "")).trim()
    let val-txt = str(card.at("value", default: "")).trim()
    let sub-card-txt = str(card.at("subtext", default: "")).trim()

    let icon-box-sz = if is-margin { 17pt } else { 20pt }
    let icon-img-sz = if is-margin { 10.5pt } else { 12.5pt }
    let pad-x = if is-margin { 7.5pt } else { 9.5pt }
    let pad-y = if is-margin { 6.5pt } else { 8.5pt }

    block(
      width: 100%,
      height: card-h,
      breakable: false,
      fill: card-fill,
      stroke: card-stroke,
      radius: 2.5pt,
      inset: (x: pad-x, y: pad-y),
      above: 0pt,
      below: 0pt,
    )[
      #set par(justify: false, leading: 0.34em, spacing: 0.35em)
      #set text(hyphenate: false)
      #let kpi-text-stack = if lbl-txt != "" or val-txt != "" [
        #if lbl-txt != "" [
          #text(
            font: font-heading,
            weight: "bold",
            size: if is-margin { 7.3pt } else { 7.9pt },
            fill: lukb-muted,
          )[#lbl-txt]
        ]
        #if val-txt != "" [
          #block(
            above: if lbl-txt != "" { if is-margin { 3pt } else { 4pt } } else { 0pt },
            below: 0pt,
          )[
            #set par(leading: 0.25em, justify: false)
            #text(
              font: font-heading,
              weight: "medium",
              size: if is-margin { 11.2pt } else { 13.2pt },
              fill: lukb-navy,
            )[#val-txt]
          ]
        ]
      ]
      #if icon-path != "" and (lbl-txt != "" or val-txt != "") [
        #grid(
          columns: (auto, 1fr),
          column-gutter: if is-margin { 5.5pt } else { 7.5pt },
          align: (left + top, left + top),
          pad(top: if is-margin { 1pt } else { 1.5pt })[
            #box(
              width: icon-box-sz,
              height: icon-box-sz,
              fill: badge-col,
              radius: 3.5pt,
              align(center + horizon)[#image(icon-path, width: icon-img-sz, height: icon-img-sz)]
            )
          ],
          kpi-text-stack,
        )
      ] else if icon-path != "" [
        #box(
          width: icon-box-sz,
          height: icon-box-sz,
          fill: badge-col,
          radius: 3.5pt,
          align(center + horizon)[#image(icon-path, width: icon-img-sz, height: icon-img-sz)]
        )
      ] else [
        #kpi-text-stack
      ]
      #if sub-card-txt != "" [
        #block(
          above: if icon-path != "" or lbl-txt != "" or val-txt != "" { if is-margin { 5pt } else { 6.5pt } } else { 0pt },
          below: 0pt,
        )[
          #set par(leading: 0.34em, justify: false)
          #text(
            font: font-body,
            weight: "light",
            size: if is-margin { 7.2pt } else { 7.9pt },
            fill: lukb-muted,
          )[#sub-card-txt]
        ]
      ]
    ]
  }

  let kpi-box = block(
    width: 100%,
    breakable: false,
    above: if is-floating { 0pt } else if is-margin { 0.45em } else { 1.15em },
    below: if is-floating { 0pt } else if is-margin { 0.6em } else { 1.15em },
  )[
    #if title-txt != "" or sub-txt != "" [
      #render-box-title-subtitle(
        title-txt,
        sub-txt,
        title-sz,
        sub-sz,
        is-margin: is-margin,
        title-below-no-sub: if is-margin { 4.5pt } else { 6pt },
        sub-below: if is-margin { 4.5pt } else { 6pt },
        sticky-blocks: true,
        heading-font: heading-font,
        heading-fill: heading-fill,
      )
    ]
    #if cards.len() > 0 [
      #layout(bounds => {
        let max-by-w = if is-margin or bounds.width < 200pt { 1 } else if bounds.width < 340pt { 2 } else { 4 }
        let wanted = if req-cols > 0 { calc.min(req-cols, cards.len()) } else { calc.min(cards.len(), 4) }
        let eff-cols = calc.max(1, calc.min(wanted, max-by-w))
        let col-gutter = if is-margin { 6pt } else { 9pt }
        let row-gutter = if is-margin { 6pt } else { 9pt }
        let card-w = (bounds.width - (eff-cols - 1) * col-gutter) / eff-cols
        let card-rows = cards.chunks(eff-cols)
        stack(
          spacing: row-gutter,
          ..card-rows.map(row-cards => {
            let max-h = row-cards.map(c => measure(block(width: card-w, render-single-kpi-card(c))).height).fold(0pt, (a, b) => calc.max(a, b))
            grid(
              columns: range(eff-cols).map(_ => 1fr),
              column-gutter: col-gutter,
              align: top + left,
              ..row-cards.map(c => render-single-kpi-card(c, card-h: max-h))
            )
          })
        )
      })
    ]
    #render-box-source(src-txt, is-margin: is-margin)
  ]

  if is-floating {
    place-full-float(blk, kpi-box)
  } else {
    kpi-box
  }
}

#let render-divider(style) = {
  if style == "double" {
    block(
      width: 100%,
      above: 2.0em,
      below: 2.0em,
      stack(
        spacing: 2pt,
        line(length: 100%, stroke: 0.6pt + lukb-navy),
        line(length: 100%, stroke: 0.6pt + lukb-navy),
      )
    )
  } else {
    let dash-pattern = if style == "dashed" { "dashed" } else if style == "dots" { "dotted" } else { none }
    block(
      width: 100%,
      above: 2.0em,
      below: 2.0em,
      line(
        length: 100%,
        stroke: (paint: rgb("#94A3B8"), thickness: 0.75pt, dash: dash-pattern)
      )
    )
  }
}

#let render-footnotes-box(title, items, heading-font: none, heading-fill: none) = {
  if items.len() == 0 { return }
  block(
    width: 100%,
    breakable: false,
    stroke: (top: 0.8pt + lukb-border),
    inset: (top: 6pt, bottom: 4pt),
    above: 1.3em,
    below: 1.1em
  )[
    #if title != "" [
      #text(font: if heading-font != none { heading-font } else { font-heading }, weight: if heading-font != none { "light" } else { "medium" }, size: 10.8pt, fill: if heading-fill != none { heading-fill } else { lukb-blue })[#title]
      #v(4pt)
    ]
    #for item in items [
      #let num = item.at("num", default: "")
      #let txt = item.at("text", default: "")
      #block(above: 2pt, below: 2pt)[
        #set par(leading: 0.28em, justify: false)
        #if num != "" [
          #text(font: font-heading, weight: "medium", size: 7.5pt, fill: lukb-cyan)[\[#num\] ]
        ]
        #text(font: font-body, weight: "light", size: 7.5pt, fill: lukb-muted)[#txt]
      ]
    ]
  ]
}

#let render-glossary-box(title, items, two-columns: false, heading-font: none, heading-fill: none) = {
  if items.len() == 0 { return }
  block(
    width: 100%,
    breakable: false,
    stroke: (top: 0.8pt + lukb-border),
    inset: (top: 7pt, bottom: 5pt),
    above: 1.3em,
    below: 1.1em
  )[
    #if title != "" [
      #text(font: if heading-font != none { heading-font } else { font-heading }, weight: if heading-font != none { "light" } else { "medium" }, size: 10.8pt, fill: if heading-fill != none { heading-fill } else { lukb-blue })[#title]
      #v(5pt)
    ]
    #let render-glossary-entry(item) = {
      let term = item.at("term", default: "")
      let def = item.at("definition", default: "")
      [
        #set par(leading: 0.28em, justify: false)
        #text(font: font-heading, weight: "medium", size: 7.8pt, fill: lukb-navy)[#term]
        #h(3pt)
        #text(font: font-body, weight: "light", size: 7.6pt, fill: lukb-muted)[—]
        #h(3pt)
        #text(font: font-body, weight: "light", size: 7.6pt, fill: lukb-text)[#def]
      ]
    }
    #if two-columns [
      #grid(
        columns: (1fr, 1fr),
        column-gutter: 14pt,
        row-gutter: 4pt,
        ..items.map(item => render-glossary-entry(item))
      )
    ] else [
      #for item in items [
        #block(above: 2.5pt, below: 2.5pt)[#render-glossary-entry(item)]
      ]
    ]
  ]
}

#let render-publications-box(title, items, two-columns: false, heading-font: none, heading-fill: none) = {
  let active-items = items.filter(it => it.at("enabled", default: true))
  if active-items.len() == 0 { return }

  let render-pub-entry(item) = {
    let clean-title = clean-pub-title(item.at("title", default: ""))
    let pdate = item.at("formatted_date", default: item.at("date", default: ""))
    let purl = str(item.at("url", default: "")).trim()

    let line-text = [
      #text(font: font-heading, weight: "medium", size: 8.5pt, fill: lukb-navy)[\"#clean-title\"]#if pdate != "" [ vom #text(font: font-body, weight: "light", size: 8.5pt, fill: lukb-navy)[#pdate]]#if purl != "" [ #box(baseline: -0.05em)[#text(size: 0.8em, fill: lukb-blue)[#sym.arrow.tr]]]
    ]

    let linked-content = if purl != "" {
      link(purl)[#line-text]
    } else {
      line-text
    }

    grid(
      columns: (auto, 1fr),
      column-gutter: 6pt,
      text(font: font-body, weight: "medium", size: 8.5pt, fill: lukb-blue)[#sym.dash.en],
      block[
        #set par(justify: false, leading: 0.35em)
        #linked-content
      ]
    )
  }

  block(
    width: 100%,
    breakable: false,
    stroke: (top: 1.2pt + lukb-navy, bottom: 0.6pt + lukb-border),
    inset: (top: 7pt, bottom: 7pt),
    above: 2.0em,
    below: 1.5em
  )[
    #if title != "" [
      #block(above: 0pt, below: 8pt)[
        #text(font: if heading-font != none { heading-font } else { font-heading }, weight: if heading-font != none { "light" } else { "medium" }, size: 10.8pt, fill: if heading-fill != none { heading-fill } else { lukb-navy })[#title]
      ]
    ]
    #if two-columns [
      #grid(
        columns: (1fr, 1fr),
        column-gutter: 14pt,
        row-gutter: 5pt,
        ..active-items.map(render-pub-entry)
      )
    ] else [
      #stack(
        spacing: 5pt,
        ..active-items.map(render-pub-entry)
      )
    ]
  ]
}

// ============================================================================
// Zweispaltiger Hauptteil mit O(N)-Spaltenausgleich (für investment_focus & market_flash)
// ============================================================================

#let get-typst-attr(blk, key, default: "") = blk.at(key + "_typst", default: blk.at(key, default: default))

#let maybe-place-bottom(blk, el, can-float) = {
  if can-float and blk.at("layout", default: "column") == "full" {
    place(bottom, scope: "parent", float: true, el)
  } else {
    el
  }
}

#let render-textbox-container(breakable: true, above: 1.05em, below: 1.05em, fill-color: lukb-blue-100, text-fill: none, body) = block(
  width: 100%,
  breakable: breakable,
  fill: fill-color,
  stroke: none,
  inset: (x: 10pt, y: 9pt),
  radius: 2pt,
  above: above,
  below: below,
  {
    if text-fill != none {
      set text(fill: text-fill)
      show strong: set text(fill: text-fill)
      body
    } else {
      body
    }
  },
)

#let render-grid-group(
  blk,
  in-box: false,
  inline-full: false,
  is-margin: false,
  allow-float: true,
  render-cell-fn: none,
) = {
  let children = blk.at("children", default: ())
  let cells = blk.at("cells", default: children.map(c => (c,)))
  if cells.len() == 0 or render-cell-fn == none { return }

  let is-floating = allow-float and (not in-box) and (not is-margin) and (blk.at("layout", default: "full") == "full") and (not inline-full)
  let req-cols = calc.max(1, calc.min(3, int(blk.at("columns", default: 2))))
  let ratio-key = str(blk.at("column_ratios", default: "equal"))
  let valign-key = str(blk.at("vertical_align", default: "top"))
  let gutter-key = str(blk.at("gutter", default: "normal"))

  let col-gutter = if gutter-key == "compact" { 8pt } else { 14pt }
  let row-gutter = if gutter-key == "compact" { 10pt } else { 14pt }
  let cell-align = if valign-key == "horizon" {
    horizon + left
  } else if valign-key == "bottom" {
    bottom + left
  } else {
    top + left
  }

  let grid-box = block(
    width: 100%,
    above: if is-floating { 0pt } else if in-box { 0.4em } else { 1.05em },
    below: if is-floating { 0pt } else if in-box { 0.4em } else { 1.05em },
  )[
    #layout(bounds => {
      let max-by-w = if is-margin or bounds.width < 180pt { 1 } else if bounds.width < 320pt { 2 } else { 3 }
      let eff-cols = calc.max(1, calc.min(req-cols, max-by-w))

      let col-widths = if eff-cols == 1 {
        (1fr,)
      } else if eff-cols == 2 {
        if ratio-key == "1:2" { (1fr, 2fr) }
        else if ratio-key == "2:1" { (2fr, 1fr) }
        else { (1fr, 1fr) }
      } else {
        if ratio-key == "1:2:1" { (1fr, 2fr, 1fr) }
        else if ratio-key == "2:1:1" { (2fr, 1fr, 1fr) }
        else if ratio-key == "1:1:2" { (1fr, 1fr, 2fr) }
        else { (1fr, 1fr, 1fr) }
      }

      let avg-cell-w = (bounds.width - (eff-cols - 1) * col-gutter) / eff-cols
      let cell-compact = is-margin or (avg-cell-w < 210pt)

      grid(
        columns: col-widths,
        column-gutter: col-gutter,
        row-gutter: row-gutter,
        align: cell-align,
        ..cells.map(cell-items => {
          let render-cell-items() = for (idx, item) in cell-items.enumerate() {
            if idx == 0 and item.type == "heading" {
              show heading: set block(above: 0pt, below: 0.45em)
              render-cell-fn(item, cell-compact)
            } else {
              show heading: set block(above: 0.4em, below: 0.45em)
              render-cell-fn(item, cell-compact)
            }
          }
          if cell-compact {
            set par(justify: false)
            render-cell-items()
          } else {
            render-cell-items()
          }
        })
      )
    })
  ]

  if is-floating {
    place-full-float(blk, grid-box)
  } else {
    grid-box
  }
}

#let full-capable-types = ("figure", "map", "db_chart", "custom_chart", "table", "media_text", "kpi_cards", "grid_group")
#let textbox-full-child-types = ("figure", "map", "db_chart", "custom_chart", "table", "media_text", "kpi_cards")

#let find-textbox-full-child(blk) = {
  if blk.type != "textbox_group" { return none }
  blk.children.find(c => (c.type in textbox-full-child-types) and (c.at("layout", default: "column") == "full"))
}

#let is-full-layout-block(blk) = {
  if (blk.type in full-capable-types) and (blk.at("layout", default: "column") == "full") {
    true
  } else if blk.type == "textbox_group" {
    find-textbox-full-child(blk) != none
  } else {
    false
  }
}

// Typografische Regel für Textabsätze in spaltenübergreifenden farblichen Boxen:
// Wenn ein Textabschnitt (z.B. richtext/heading) in voller Boxbreite mehr als 4 Zeilen
// einnimmt, wird er automatisch zweispaltig ausbalanciert; kürzere Texte (<= 4 Zeilen)
// bleiben einspaltig.
#let render-textbox-text-run(run-content) = layout(avail => context {
  let four-lines-h = measure([Ag\ Ag\ Ag\ Ag]).height
  let full-h = measure(block(width: avail.width, run-content)).height
  if full-h <= four-lines-h + 2pt {
    run-content
  } else {
    let col-gutter = 14pt
    let col-w = (avail.width - col-gutter) / 2
    let col-h = measure(block(width: col-w, run-content)).height
    let lo = col-h * 0.40
    let hi = col-h + 24pt
    let best = hi
    for _ in range(8) {
      let mid = (lo + hi) / 2
      let m = measure(columns(2, gutter: col-gutter, run-content), width: avail.width, height: mid)
      if m.height < mid - 0.1pt {
        best = mid
        hi = mid
      } else {
        lo = mid
      }
    }
    block(width: avail.width, height: best, columns(2, gutter: col-gutter, run-content))
  }
})

#let render-single-block(
  blk,
  in-box: false,
  in-textbox: false,
  inline-full: false,
  is-margin: false,
  allow-float: true,
  table-style: "navy",
  callout-accent: lukb-cyan,
  callout-bg: lukb-blue-50,
  callout-border: lukb-border,
  callout-title-fill: lukb-navy,
  callout-body-fill: none,
  textbox-bg: lukb-blue-100,
  textbox-text-fill: none,
  textbox-heading-fill: none,
  quote-accent: lukb-cyan,
  heading-below: 0.68em,
  heading-font: none,
  h1-fill: none,
  h2-fill: none,
  box-title-fill: none,
) = {
  let can-float = allow-float and (not in-box) and (not inline-full)
  if blk.type == "colbreak" {
    if blk.at("mode", default: "column") == "page" and not in-box {
      pagebreak(weak: true)
    } else {
      colbreak()
    }
  } else {
    let rendered = if blk.type == "heading" {
      let out-lvl = blk.at("outline_level", default: none)
      let box-hdg = if in-box and textbox-heading-fill != none { textbox-heading-fill } else if in-box and textbox-text-fill != none { textbox-text-fill } else { none }
      let eff-h1 = if box-hdg != none { box-hdg } else { h1-fill }
      let eff-h2 = if box-hdg != none { box-hdg } else { h2-fill }
      let eff-h3 = if box-hdg != none { box-hdg } else { none }
      render-heading(blk.level, blk.text, outline-level: out-lvl, below-space: heading-below, link-blk: blk, heading-font: heading-font, h1-fill: eff-h1, h2-fill: eff-h2, h3-fill: eff-h3)
    } else if blk.type == "richtext" {
      if blk.typst_markup != none and blk.typst_markup.trim() != "" {
        eval-richtext(blk.typst_markup, link-blk: blk)
        parbreak()
      }
    } else if blk.type == "callout" {
      render-callout(
        blk.title,
        blk.typst_markup,
        accent-color: callout-accent,
        bg-color: callout-bg,
        border-color: callout-border,
        title-color: callout-title-fill,
        body-color: callout-body-fill,
        heading-font: heading-font,
      )
    } else if blk.type in ("figure", "map", "db_chart", "custom_chart") {
      let bcopy = blk
      if in-box {
        bcopy.insert("layout", "column")
        bcopy.insert("_in_box", true)
      } else if inline-full {
        bcopy.insert("_inline_full", true)
      }
      if in-textbox {
        bcopy.insert("_in_textbox", true)
      }
      render-figure-box(bcopy, is-margin: is-margin, allow-float: allow-float, heading-font: heading-font, heading-fill: box-title-fill)
    } else if blk.type == "table" {
      let bcopy = blk
      if in-box {
        bcopy.insert("layout", "column")
        bcopy.insert("_in_box", true)
      } else if inline-full {
        bcopy.insert("_inline_full", true)
      }
      if in-textbox {
        bcopy.insert("_in_textbox", true)
      }
      render-table-box(bcopy, is-margin: is-margin, allow-float: allow-float, style-variant: table-style, heading-font: heading-font, heading-fill: box-title-fill)
    } else if blk.type == "media_text" {
      let bcopy = blk
      if in-box {
        bcopy.insert("layout", "column")
      } else if inline-full {
        bcopy.insert("_inline_full", true)
      }
      render-media-text-box(bcopy, is-margin: is-margin, allow-float: allow-float, heading-font: heading-font, heading-fill: box-title-fill)
    } else if blk.type == "kpi_cards" {
      let bcopy = blk
      if in-box {
        bcopy.insert("layout", "column")
      } else if inline-full {
        bcopy.insert("_inline_full", true)
      }
      render-kpi-cards-box(bcopy, is-margin: is-margin, allow-float: allow-float, heading-font: heading-font, heading-fill: box-title-fill)
    } else if blk.type == "textbox_group" {
      let has-colbreak = blk.children.any(c => c.type == "colbreak")
      let full-child = find-textbox-full-child(blk)
      let is-floating = allow-float and (not in-box) and (not is-margin) and (not inline-full) and (full-child != none)
      let is-two-col-full-box = (not in-box) and (not is-margin) and (is-floating or inline-full) and (full-child != none)
      let render-box-child(c) = render-single-block(
        c,
        in-box: true,
        in-textbox: true,
        is-margin: is-margin,
        allow-float: allow-float,
        table-style: table-style,
        callout-accent: callout-accent,
        textbox-bg: textbox-bg,
        textbox-text-fill: textbox-text-fill,
        textbox-heading-fill: textbox-heading-fill,
        quote-accent: quote-accent,
        heading-below: heading-below,
        heading-font: heading-font,
        h1-fill: h1-fill,
        h2-fill: h2-fill,
        box-title-fill: box-title-fill,
      )
      let inner-content = if is-two-col-full-box {
        let segments = ()
        let curr-text = ()
        for child in blk.children {
          if child.type in ("richtext", "heading") {
            curr-text.push(child)
          } else {
            if curr-text.len() > 0 {
              segments.push((kind: "text", items: curr-text))
              curr-text = ()
            }
            segments.push((kind: "block", item: child))
          }
        }
        if curr-text.len() > 0 {
          segments.push((kind: "text", items: curr-text))
        }
        [
          #for seg in segments [
            #if seg.kind == "text" [
              #let run-body = [
                #for tc in seg.items [
                  #render-box-child(tc)
                ]
              ]
              #render-textbox-text-run(run-body)
            ] else [
              #render-box-child(seg.item)
            ]
          ]
        ]
      } else {
        [
          #for child in blk.children [
            #render-box-child(child)
          ]
        ]
      }
      if is-floating {
        let box-el = render-textbox-container(breakable: false, above: 0pt, below: 0pt, fill-color: textbox-bg, text-fill: textbox-text-fill, inner-content)
        place-full-float(full-child, box-el)
      } else {
        layout(bounds => {
          let box-breakable = render-textbox-container(breakable: true, fill-color: textbox-bg, text-fill: textbox-text-fill, inner-content)
          // Typografische Regel:
          // Kurze Boxen (1 Kind-Element und <= 90pt / ca. 3.2cm) ohne manuellen Umbruch werden zusammengehalten.
          let is-short-single-box = if blk.children.len() <= 1 {
            measure(box-breakable, width: bounds.width).height <= 90pt
          } else {
            false
          }
          if (not has-colbreak) and is-short-single-box {
            render-textbox-container(breakable: false, fill-color: textbox-bg, text-fill: textbox-text-fill, inner-content)
          } else {
            box-breakable
          }
        })
      }
    } else if blk.type == "grid_group" {
      render-grid-group(
        blk,
        in-box: in-box,
        inline-full: inline-full,
        is-margin: is-margin,
        allow-float: allow-float,
        render-cell-fn: (child, cell-compact) => render-single-block(
          child,
          in-box: true,
          is-margin: cell-compact,
          allow-float: false,
          table-style: table-style,
          callout-accent: callout-accent,
          callout-bg: callout-bg,
          callout-border: callout-border,
          callout-title-fill: callout-title-fill,
          callout-body-fill: callout-body-fill,
          textbox-bg: textbox-bg,
          textbox-text-fill: textbox-text-fill,
          textbox-heading-fill: textbox-heading-fill,
          quote-accent: quote-accent,
          heading-below: heading-below,
          heading-font: heading-font,
          h1-fill: h1-fill,
          h2-fill: h2-fill,
          box-title-fill: box-title-fill,
        ),
      )
    } else if blk.type == "spacer" {
      let h-mm = blk.at("height_mm", default: 8)
      block(height: h-mm * 1mm, width: 100%)[]
    } else if blk.type == "quote" {
      let q-box = render-quote-box(
        get-typst-attr(blk, "quote"),
        get-typst-attr(blk, "author"),
        get-typst-attr(blk, "source"),
        accent-color: quote-accent,
      )
      maybe-place-bottom(blk, q-box, can-float)
    } else if blk.type == "divider" {
      render-divider(blk.at("style", default: "solid"))
    } else if blk.type == "footnotes" {
      let fn-box = render-footnotes-box(
        get-typst-attr(blk, "title", default: "Anmerkungen & Quellen"),
        get-typst-attr(blk, "items", default: ()),
        heading-font: heading-font,
        heading-fill: box-title-fill,
      )
      maybe-place-bottom(blk, fn-box, can-float)
    } else if blk.type == "glossary" {
      let g-box = render-glossary-box(
        get-typst-attr(blk, "title", default: "Glossar & Begriffserklärungen"),
        get-typst-attr(blk, "items", default: ()),
        heading-font: heading-font,
        heading-fill: box-title-fill,
      )
      maybe-place-bottom(blk, g-box, can-float)
    } else if blk.type == "publications" {
      let pub-box = render-publications-box(
        get-typst-attr(blk, "title", default: "Weitere Publikationen"),
        get-typst-attr(blk, "items", default: ()),
        heading-font: heading-font,
        heading-fill: box-title-fill,
      )
      maybe-place-bottom(blk, pub-box, can-float)
    }
    if blk.type in ("heading", "richtext") {
      rendered
    } else {
      cms-link-block(blk, rendered)
    }
  }
}

#let render-balanced-col-run(
  items,
  gutter: 16pt,
  callout-accent: lukb-cyan,
  callout-bg: lukb-blue-50,
  callout-border: lukb-border,
  callout-title-fill: lukb-navy,
  callout-body-fill: none,
  textbox-bg: lukb-blue-100,
  textbox-text-fill: none,
  textbox-heading-fill: none,
  quote-accent: lukb-cyan,
  heading-below: 0.68em,
  heading-font: none,
  h1-fill: none,
  h2-fill: none,
  box-title-fill: none,
  first-page-bottom-reserve: 0pt,
) = context {
  let start-pos = here().position()
  let col-w = (page-content-w - gutter) / 2
  let extra-bottom = if here().page() == 1 { first-page-bottom-reserve } else { 0pt }
  let avail-h = calc.max(0pt, page-h - start-pos.y - page-bottom-margin - extra-bottom)
  let page-body-h = page-h - page-top-margin - page-bottom-margin

    let render-item(it) = render-single-block(
      it,
      in-box: false,
      callout-accent: callout-accent,
      callout-bg: callout-bg,
      callout-border: callout-border,
      callout-title-fill: callout-title-fill,
      callout-body-fill: callout-body-fill,
      textbox-bg: textbox-bg,
      textbox-text-fill: textbox-text-fill,
      textbox-heading-fill: textbox-heading-fill,
      quote-accent: quote-accent,
      heading-below: heading-below,
      heading-font: heading-font,
      h1-fill: h1-fill,
      h2-fill: h2-fill,
      box-title-fill: box-title-fill,
    )

    let has-full-float = items.any(it => is-full-layout-block(it))
    let manual-colbreak-idx = items.position(it => it.type == "colbreak")
    let has-internal-colbreak = items.any(it => it.type == "textbox_group" and it.children.any(c => c.type == "colbreak"))

    if has-full-float or has-internal-colbreak {
      columns(2, gutter: gutter)[
        #for it in items [ #render-item(it) ]
      ]
    } else if manual-colbreak-idx != none and avail-h > 100pt {
      let left-items = items.slice(0, manual-colbreak-idx)
      let right-items = items.slice(manual-colbreak-idx + 1)
      let left-h = measure(block(width: col-w, for it in left-items [ #render-item(it) ])).height
      let right-h = measure(block(width: col-w, for it in right-items [ #render-item(it) ])).height
      let max-h = calc.max(left-h, right-h)
      if max-h <= avail-h - 6pt {
        grid(
          columns: (1fr, 1fr),
          column-gutter: gutter,
          align: (top + left, top + left),
          [ #for it in left-items [ #render-item(it) ] ],
          [ #for it in right-items [ #render-item(it) ] ]
        )
      } else {
        columns(2, gutter: gutter)[
          #for it in items [ #render-item(it) ]
        ]
      }
    } else {
      // O(N) Spaltenausgleich: Jeder Block wird exakt einmal vermessen,
      // danach wird über Präfixsummen der beste Trennpunkt bestimmt.
      let best-split-idx = 0
      let best-diff = 999999pt
      let best-max-h = 999999pt

      if items.len() >= 2 and items.len() <= 24 {
        let item-heights = items.map(it => {
          if it.type == "spacer" {
            (it.at("height_mm", default: 8) * 1mm)
          } else if it.type == "colbreak" {
            0pt
          } else {
            measure(block(width: col-w, render-item(it))).height
          }
        })
        let inter-gap = 12pt
        let prefix-h = (0pt,)
        let running = 0pt
        for (idx, h) in item-heights.enumerate() {
          running = running + h + (if idx > 0 { inter-gap } else { 0pt })
          prefix-h.push(running)
        }
        let total-est = prefix-h.last()

        let best-score = 999999pt
        for split-idx in range(1, items.len()) {
          let prev-is-heading = (items.at(split-idx - 1).type == "heading")
          if not prev-is-heading {
            let left-est = prefix-h.at(split-idx)
            let right-est = calc.max(0pt, total-est - left-est - inter-gap)
            let diff = calc.abs(left-est - right-est)
            let right-heavy-penalty = if right-est > left-est + 2pt { 60pt } else { 0pt }
            let score = diff + right-heavy-penalty
            if score < best-score {
              best-score = score
              best-split-idx = split-idx
            }
          }
        }

        if best-split-idx > 0 {
          let left-items = items.slice(0, best-split-idx)
          let right-items = items.slice(best-split-idx)
          let left-h = measure(block(width: col-w, for it in left-items [ #render-item(it) ])).height
          let right-h = measure(block(width: col-w, for it in right-items [ #render-item(it) ])).height
          best-diff = calc.abs(left-h - right-h)
          best-max-h = calc.max(left-h, right-h)
        }
      }

      // Nutze den Block-Split nur dann, wenn die Spalten dadurch harmonisch ausbalanciert sind
      // (Differenz <= 90pt) und auf die Seite passen. Andernfalls fliesst der Text über echtes #columns(2).
      let fits-current-or-next = (avail-h > 80pt and best-max-h <= (avail-h - 6pt)) or (avail-h <= 80pt and best-max-h <= page-body-h)
      if best-split-idx > 0 and best-diff <= 90pt and fits-current-or-next {
        if avail-h <= 80pt {
          pagebreak(weak: true)
        }
        let left-items = items.slice(0, best-split-idx)
        let right-items = items.slice(best-split-idx)
        grid(
          columns: (1fr, 1fr),
          column-gutter: gutter,
          align: (top + left, top + left),
          [ #for it in left-items [ #render-item(it) ] ],
          [ #for it in right-items [ #render-item(it) ] ]
        )
      } else {
        let has-table = items.any(it => it.type == "table" or (it.type == "textbox_group" and it.children.any(c => c.type == "table")))
        let total-h = measure(block(width: col-w, for it in items [ #render-item(it) ])).height
        let ideal-half = total-h / 2 + 16pt
        let target-h = if best-max-h < 900000pt { calc.max(ideal-half, best-max-h + 6pt) } else { ideal-half }

        if not has-table and best-max-h < 900000pt and avail-h > 100pt and target-h <= (avail-h - 6pt) {
          block(
            width: 100%,
            height: target-h,
            columns(2, gutter: gutter)[
              #for it in items [ #render-item(it) ]
            ]
          )
        } else {
          columns(2, gutter: gutter)[
            #for it in items [ #render-item(it) ]
          ]
        }
      }
    }
}

#let render-col-run-smart(
  items,
  bounds,
  max-float-h: max-float-h,
  gutter: 16pt,
  callout-accent: lukb-cyan,
  callout-bg: lukb-blue-50,
  callout-border: lukb-border,
  callout-title-fill: lukb-navy,
  callout-body-fill: none,
  textbox-bg: lukb-blue-100,
  textbox-text-fill: none,
  textbox-heading-fill: none,
  quote-accent: lukb-cyan,
  heading-below: 0.68em,
  heading-font: none,
  h1-fill: none,
  h2-fill: none,
  box-title-fill: none,
  first-page-bottom-reserve: 0pt,
) = context {
  let start-pos = here().position()
  let col-w = (bounds.width - gutter) / 2
  let page-body-h = page-h - page-top-margin - page-bottom-margin
  let extra-bottom = if here().page() == 1 { first-page-bottom-reserve } else { 0pt }
  let avail-h = calc.max(0pt, page-h - start-pos.y - page-bottom-margin - extra-bottom)

  let has-full-table = items.any(it => (it.type == "table" and it.at("layout", default: "column") == "full") or (it.type == "textbox_group" and it.children.any(c => c.type == "table" and c.at("layout", default: "column") == "full")))
  if not has-full-table {
    render-balanced-col-run(
      items,
      gutter: gutter,
      callout-accent: callout-accent,
      callout-bg: callout-bg,
      callout-border: callout-border,
      callout-title-fill: callout-title-fill,
      callout-body-fill: callout-body-fill,
      textbox-bg: textbox-bg,
      textbox-text-fill: textbox-text-fill,
      textbox-heading-fill: textbox-heading-fill,
      quote-accent: quote-accent,
      heading-below: heading-below,
      heading-font: heading-font,
      h1-fill: h1-fill,
      h2-fill: h2-fill,
      box-title-fill: box-title-fill,
      first-page-bottom-reserve: first-page-bottom-reserve,
    )
  } else {
    let used-h = 0pt
    let pending-sum-h = 0pt
    let pending-max-indiv-h = 0pt
    let overflow-idx = none

    for (idx, it) in items.enumerate() {
      let is-full = is-full-layout-block(it)
      if not is-full {
        let ih = if it.type == "spacer" {
          (it.at("height_mm", default: 8) * 1mm)
        } else if it.type == "colbreak" {
          0pt
        } else {
          measure(block(
            width: col-w,
            render-single-block(
              it,
              in-box: false,
              callout-accent: callout-accent,
              quote-accent: quote-accent,
              heading-below: heading-below,
            )
          )).height
        }
        pending-sum-h = pending-sum-h + ih + 8pt
        if it.type in ("figure", "map", "db_chart", "custom_chart", "callout", "quote") and ih > pending-max-indiv-h {
          pending-max-indiv-h = ih
        }
      } else {
        if pending-sum-h > 0pt {
          used-h = used-h + calc.max(pending-sum-h / 2 + 8pt, pending-max-indiv-h + 8pt)
          pending-sum-h = 0pt
          pending-max-indiv-h = 0pt
        }

        let b-probe = it
        b-probe.insert("_inline_full", true)
        let box-h = if it.type == "table" {
          measure(block(width: bounds.width, render-table-box(b-probe))).height
        } else if it.type == "kpi_cards" {
          measure(block(width: bounds.width, render-kpi-cards-box(b-probe))).height
        } else if it.type in ("grid_group", "textbox_group") {
          measure(block(width: bounds.width, render-single-block(b-probe, inline-full: true))).height
        } else {
          measure(block(width: bounds.width, render-figure-box(b-probe))).height
        }

        let contains-full-table = (it.type == "table") or (it.type == "textbox_group" and it.children.any(c => c.type == "table" and c.at("layout", default: "column") == "full"))
        if contains-full-table {
          let rem-h = if used-h <= avail-h {
            avail-h - used-h
          } else {
            let spill = used-h - avail-h
            page-body-h - calc.rem(spill.pt(), page-body-h.pt()) * 1pt
          }
          if box-h > max-float-h or (box-h + 14pt) > rem-h {
            overflow-idx = idx
            break
          }
        }
        used-h = used-h + box-h + 14pt
      }
    }

    if overflow-idx == none {
      render-balanced-col-run(
        items,
        gutter: gutter,
        callout-accent: callout-accent,
        textbox-bg: textbox-bg,
        textbox-text-fill: textbox-text-fill,
        textbox-heading-fill: textbox-heading-fill,
        quote-accent: quote-accent,
        heading-below: heading-below,
        heading-font: heading-font,
        h1-fill: h1-fill,
        h2-fill: h2-fill,
        first-page-bottom-reserve: first-page-bottom-reserve,
      )
    } else {
      if overflow-idx > 0 {
        render-balanced-col-run(
          items.slice(0, overflow-idx),
          gutter: gutter,
          callout-accent: callout-accent,
          callout-bg: callout-bg,
          callout-border: callout-border,
          callout-title-fill: callout-title-fill,
          callout-body-fill: callout-body-fill,
          textbox-bg: textbox-bg,
          textbox-text-fill: textbox-text-fill,
          textbox-heading-fill: textbox-heading-fill,
          quote-accent: quote-accent,
          heading-below: heading-below,
          heading-font: heading-font,
          h1-fill: h1-fill,
          h2-fill: h2-fill,
          box-title-fill: box-title-fill,
          first-page-bottom-reserve: first-page-bottom-reserve,
        )
      }
      render-single-block(
        items.at(overflow-idx),
        in-box: false,
        inline-full: true,
        callout-accent: callout-accent,
        textbox-bg: textbox-bg,
        textbox-text-fill: textbox-text-fill,
        textbox-heading-fill: textbox-heading-fill,
        quote-accent: quote-accent,
        heading-below: heading-below,
        heading-font: heading-font,
        h1-fill: h1-fill,
        h2-fill: h2-fill,
        box-title-fill: box-title-fill,
      )
      if overflow-idx + 1 < items.len() {
        render-col-run-smart(
          items.slice(overflow-idx + 1),
          bounds,
          max-float-h: max-float-h,
          gutter: gutter,
          callout-accent: callout-accent,
          callout-bg: callout-bg,
          callout-border: callout-border,
          callout-title-fill: callout-title-fill,
          callout-body-fill: callout-body-fill,
          textbox-bg: textbox-bg,
          textbox-text-fill: textbox-text-fill,
          textbox-heading-fill: textbox-heading-fill,
          quote-accent: quote-accent,
          heading-below: heading-below,
          heading-font: heading-font,
          h1-fill: h1-fill,
          h2-fill: h2-fill,
          box-title-fill: box-title-fill,
          first-page-bottom-reserve: first-page-bottom-reserve,
        )
      }
    }
  }
}

#let render-two-column-body(
  blocks,
  gutter: 16pt,
  callout-accent: lukb-cyan,
  callout-bg: lukb-blue-50,
  callout-border: lukb-border,
  callout-title-fill: lukb-navy,
  callout-body-fill: none,
  textbox-bg: lukb-blue-100,
  textbox-text-fill: none,
  textbox-heading-fill: none,
  quote-accent: lukb-cyan,
  heading-below: 0.68em,
  heading-font: none,
  h1-fill: none,
  h2-fill: none,
  box-title-fill: none,
  first-page-bottom-reserve: 0pt,
) = context {
  let bounds = (width: page-content-w)
  let runs = ()
  let curr-cols = ()
    for blk in blocks {
      let is-full-block = is-full-layout-block(blk)
      let is-inline-full = false
      if is-full-block {
        let full-child = find-textbox-full-child(blk)
        let pos-mode = if full-child != none {
          full-child.at("full_position", default: "auto")
        } else {
          blk.at("full_position", default: if blk.type == "grid_group" { "inline" } else { "auto" })
        }
        if pos-mode == "inline" {
          is-inline-full = true
        } else if blk.type == "table" {
          let b-probe = blk
          b-probe.insert("_inline_full", true)
          let measured-h = measure(block(width: bounds.width, render-table-box(b-probe))).height
          if measured-h > max-float-h {
            is-inline-full = true
          }
        } else if blk.type == "textbox_group" and blk.children.any(c => c.type == "table" and c.at("layout", default: "column") == "full") {
          let measured-h = measure(block(width: bounds.width, render-single-block(blk, inline-full: true))).height
          if measured-h > max-float-h {
            is-inline-full = true
          }
        } else if blk.type == "grid_group" {
          let measured-h = measure(block(width: bounds.width, render-single-block(blk, inline-full: true))).height
          if measured-h > max-float-h {
            is-inline-full = true
          }
        }
      }

      if blk.type == "colbreak" and blk.at("mode", default: "column") == "page" {
        if curr-cols.len() > 0 {
          runs.push((kind: "cols", items: curr-cols))
          curr-cols = ()
        }
        runs.push((kind: "pagebreak"))
      } else if is-inline-full {
        if curr-cols.len() > 0 {
          runs.push((kind: "cols", items: curr-cols))
          curr-cols = ()
        }
        runs.push((kind: "full", item: blk))
      } else {
        curr-cols.push(blk)
      }
    }
    if curr-cols.len() > 0 {
      runs.push((kind: "cols", items: curr-cols))
    }

    for run in runs {
      if run.kind == "pagebreak" {
        pagebreak(weak: true)
      } else if run.kind == "full" {
        render-single-block(
          run.item,
          in-box: false,
          inline-full: true,
          callout-accent: callout-accent,
          callout-bg: callout-bg,
          callout-border: callout-border,
          callout-title-fill: callout-title-fill,
          callout-body-fill: callout-body-fill,
          textbox-bg: textbox-bg,
          textbox-text-fill: textbox-text-fill,
          textbox-heading-fill: textbox-heading-fill,
          quote-accent: quote-accent,
          heading-below: heading-below,
          heading-font: heading-font,
          h1-fill: h1-fill,
          h2-fill: h2-fill,
          box-title-fill: box-title-fill,
        )
      } else {
        render-col-run-smart(
          run.items,
          bounds,
          max-float-h: max-float-h,
          gutter: gutter,
          callout-accent: callout-accent,
          callout-bg: callout-bg,
          callout-border: callout-border,
          callout-title-fill: callout-title-fill,
          callout-body-fill: callout-body-fill,
          textbox-bg: textbox-bg,
          textbox-text-fill: textbox-text-fill,
          textbox-heading-fill: textbox-heading-fill,
          quote-accent: quote-accent,
          heading-below: heading-below,
          heading-font: heading-font,
          h1-fill: h1-fill,
          h2-fill: h2-fill,
          box-title-fill: box-title-fill,
          first-page-bottom-reserve: first-page-bottom-reserve,
        )
      }
    }
}

// ============================================================================
// Asymmetrischer Tufte-Hauptteil mit entkoppelter Randspalten-Höhenlogik
// ============================================================================

#let compute-tufte-row-gutters(rows) = {
  if rows.len() > 1 {
    range(rows.len() - 1).map(idx => {
      let prev-row = rows.at(idx)
      let next-row = rows.at(idx + 1)
      let prev-last = if prev-row.left.len() > 0 { prev-row.left.last() } else { none }

      if prev-last != none and prev-last.type == "heading" {
        // Vorherige Zeile endete mit einer Überschrift:
        // Exakter Unterabstand der Überschrift (6pt bei H1, 0.65em bei H2/H3)
        let lvl = prev-last.at("level", default: 2)
        if lvl == 1 { 6pt } else { 0.65em }
      } else {
        // Standard-Abstand im Tufte-Fliesstext (par spacing bzw. heading above-space):
        // Exakt 1.8em, identisch zum vertikalen Abstand innerhalb derselben Zeile.
        1.8em
      }
    })
  } else {
    1.8em
  }
}

#let build-tufte-runs(items) = {
  let runs = ()
  let curr-grid-items = ()

  for blk in items {
    if blk.type == "colbreak" {
      if curr-grid-items.len() > 0 {
        runs.push((kind: "grid", items: curr-grid-items))
        curr-grid-items = ()
      }
      runs.push((kind: "break"))
    } else {
      let has-box-visuals = (blk.type == "textbox_group") and blk.children.any(c => (c.type in ("figure", "map", "db_chart", "custom_chart", "table", "media_text", "kpi_cards", "grid_group")) and not (c.type == "table" and c.at("layout", default: "column") == "main"))
      let is-full = ((blk.type in ("figure", "map", "db_chart", "custom_chart", "table", "media_text", "kpi_cards", "quote", "footnotes", "glossary", "publications")) and (blk.at("layout", default: "column") == "full")) or ((blk.type == "textbox_group") and has-box-visuals) or (blk.type == "grid_group" and (blk.at("layout", default: "full") == "full" or int(blk.at("columns", default: 2)) >= 2))
      if is-full {
        if curr-grid-items.len() > 0 {
          runs.push((kind: "grid", items: curr-grid-items))
          curr-grid-items = ()
        }
        runs.push((kind: "full", item: blk))
      } else {
        curr-grid-items.push(blk)
      }
    }
  }

  if curr-grid-items.len() > 0 {
    runs.push((kind: "grid", items: curr-grid-items))
  }
  return runs
}

#let render-tufte-single-block(blk, is-margin: false, build-rows-fn: none, margin-side: "right", in-box: false) = {
  if blk.type == "colbreak" {
    // Wird auf Run-Ebene als Seitenumbruch behandelt
  } else {
    let rendered = if blk.type == "heading" {
      let out-lvl = blk.at("outline_level", default: none)
      render-heading(
        blk.level,
        blk.text,
        outline-level: out-lvl,
        h1-size: 12pt,
        h2-size: 10pt,
        h3-size: 9.6pt,
        above-space: 1.8em,
        h1-below: 7.5pt,
        below-space: 0.65em,
        link-blk: blk,
      )
    } else if blk.type == "richtext" {
      if blk.typst_markup != none and blk.typst_markup.trim() != "" {
        eval-richtext(blk.typst_markup, link-blk: blk)
        parbreak()
      }
    } else if blk.type == "callout" {
      render-callout(blk.title, blk.typst_markup, accent-color: lukb-cyan, title-size: 9.5pt, body-size: 8.8pt)
    } else if blk.type in ("figure", "map", "db_chart", "custom_chart") {
      let bcopy = blk
      if in-box {
        bcopy.insert("_in_box", true)
        bcopy.insert("_in_textbox", true)
      }
      render-figure-box(bcopy, is-margin: is-margin, allow-float: false)
    } else if blk.type == "table" {
      let bcopy = blk
      if in-box {
        bcopy.insert("_in_box", true)
        bcopy.insert("_in_textbox", true)
      }
      render-table-box(bcopy, is-margin: is-margin, allow-float: false, style-variant: "tufte")
    } else if blk.type == "media_text" {
      render-media-text-box(blk, is-margin: is-margin, allow-float: false)
    } else if blk.type == "kpi_cards" {
      render-kpi-cards-box(blk, is-margin: is-margin, allow-float: false)
    } else if blk.type == "textbox_group" {
      if is-margin or build-rows-fn == none {
        render-textbox-container(above: 1.25em, below: 1.25em)[
          #for child in blk.children [
            #render-tufte-single-block(child, is-margin: is-margin, build-rows-fn: build-rows-fn, margin-side: margin-side, in-box: true)
          ]
        ]
      } else {
        let is-full-box = blk.children.any(c => (c.type in ("figure", "map", "db_chart", "custom_chart", "table", "media_text", "kpi_cards", "grid_group")) and not (c.type == "table" and c.at("layout", default: "column") == "main"))
        let child-runs = build-tufte-runs(blk.children)
        let is-left-margin = (margin-side == "left")
        render-textbox-container(above: 1.25em, below: 1.25em)[
          #for run in child-runs {
            if run.kind == "break" {
              pagebreak(weak: true)
            } else if run.kind == "full" {
              render-tufte-single-block(run.item, is-margin: false, build-rows-fn: build-rows-fn, margin-side: margin-side, in-box: true)
            } else {
              let has-marginals = run.items.any(it => (it.type in ("figure", "map", "db_chart", "custom_chart", "table", "kpi_cards")) and (it.at("layout", default: "column") == "column"))
              if not has-marginals {
                if is-full-box {
                  let left-offset = if is-left-margin { tufte-margin-w + tufte-gutter } else { 0pt }
                  pad(left: left-offset)[
                    #block(width: tufte-main-w - 20pt)[
                      #for child in run.items [
                        #render-tufte-single-block(child, is-margin: false, build-rows-fn: build-rows-fn, margin-side: margin-side, in-box: true)
                      ]
                    ]
                  ]
                } else {
                  for child in run.items {
                    render-tufte-single-block(child, is-margin: false, build-rows-fn: build-rows-fn, margin-side: margin-side, in-box: true)
                  }
                }
              } else {
                let box-rows = build-rows-fn(run.items, main-w: tufte-main-w - 10pt, margin-w: tufte-margin-w - 10pt)
                let box-gutters = compute-tufte-row-gutters(box-rows)
                grid(
                  columns: if is-left-margin { (tufte-margin-w, 1fr) } else { (1fr, tufte-margin-w) },
                  column-gutter: tufte-gutter,
                  row-gutter: box-gutters,
                  ..box-rows.map(r => {
                    let main-cell = [
                      #for l-it in r.left [
                        #render-tufte-single-block(l-it, is-margin: false, build-rows-fn: build-rows-fn, margin-side: margin-side, in-box: true)
                      ]
                    ]
                    let margin-cell = [
                      #if r.right.len() > 0 [
                        #stack(
                          spacing: 8pt,
                          ..r.right.map(r-it => render-tufte-single-block(r-it, is-margin: true, build-rows-fn: build-rows-fn, margin-side: margin-side, in-box: true))
                        )
                      ]
                    ]
                    if is-left-margin { (margin-cell, main-cell) } else { (main-cell, margin-cell) }
                  }).flatten()
                )
              }
            }
          }
        ]
      }
    } else if blk.type == "grid_group" {
      render-grid-group(
        blk,
        in-box: in-box,
        inline-full: true,
        is-margin: is-margin,
        allow-float: false,
        render-cell-fn: (child, cell-compact) => render-tufte-single-block(
          child,
          is-margin: cell-compact,
          build-rows-fn: none,
          in-box: in-box,
        ),
      )
    } else if blk.type == "spacer" {
      let h-mm = blk.at("height_mm", default: 8)
      block(height: h-mm * 1mm, width: 100%)[]
    } else if blk.type == "quote" {
      render-quote-box(
        get-typst-attr(blk, "quote"),
        get-typst-attr(blk, "author"),
        get-typst-attr(blk, "source"),
        accent-color: lukb-gold,
        is-margin: is-margin,
        tufte-style: true,
      )
    } else if blk.type == "divider" {
      render-divider(blk.at("style", default: "solid"))
    } else if blk.type == "footnotes" {
      render-footnotes-box(
        get-typst-attr(blk, "title", default: "Anmerkungen & Quellen"),
        get-typst-attr(blk, "items", default: ()),
      )
    } else if blk.type == "glossary" {
      render-glossary-box(
        get-typst-attr(blk, "title", default: "Glossar & Begriffserklärungen"),
        get-typst-attr(blk, "items", default: ()),
        two-columns: true,
      )
    } else if blk.type == "publications" {
      render-publications-box(
        get-typst-attr(blk, "title", default: "Weitere Publikationen"),
        get-typst-attr(blk, "items", default: ()),
        two-columns: false,
      )
    }
    if blk.type in ("heading", "richtext") {
      rendered
    } else {
      cms-link-block(blk, rendered)
    }
  }
}

// Höhenbewusste Tufte-Zeilenbildung:
// Verhindert weisse Lücken im linken Haupttext, wenn eine Randgrafik/-tabelle
// höher ist als ein einzelner Textabsatz. Aufeinanderfolgende Textabsätze fliessen
// links nahtlos weiter, bis die Höhe der rechten Randspalte erreicht ist.
#let build-tufte-grid-rows(items, main-w: tufte-main-w, margin-w: tufte-margin-w) = {
  let rows = ()
  let curr-left = ()
  let curr-right = ()
  let left-h = 0pt
  let right-h = 0pt

  let measure-main(blk) = measure(
    block(width: main-w, render-tufte-single-block(blk, is-margin: false, build-rows-fn: none))
  ).height + 10pt

  let measure-margin(blk) = measure(
    block(width: margin-w, render-tufte-single-block(blk, is-margin: true, build-rows-fn: none))
  ).height + 10pt

  for it in items {
    let is-margin = (it.type in ("figure", "map", "db_chart", "custom_chart", "table", "kpi_cards")) and (it.at("layout", default: "column") == "column")
    if is-margin {
      let mh = measure-margin(it)
      let anchor-id = it.at("anchor_to", default: none)
      let explicit-anchor-pos = if anchor-id != none and anchor-id != "" and anchor-id != "auto" {
        curr-left.position(x => x.at("id", default: "") == anchor-id)
      } else {
        none
      }

      if explicit-anchor-pos != none {
        // Explizite Anker-Verknüpfung:
        // Zielblock in curr-left gefunden! Trennt exakt vor dem gewählten Anker-Block.
        // User kann so bewusst wählen, ob das Randelement an der Überschrift oder am Absatz ausgerichtet wird.
        let split-at = explicit-anchor-pos
        if split-at > 0 {
          let flushed-left = curr-left.slice(0, split-at)
          let anchor-left = curr-left.slice(split-at)
          rows.push((left: flushed-left, right: curr-right))
          curr-left = anchor-left
          left-h = anchor-left.map(measure-main).fold(0pt, (a, b) => a + b)
          curr-right = (it,)
          right-h = mh
        } else {
          // Der Anker steht bereits an erster Position in dieser Zeile
          curr-right.push(it)
          right-h = right-h + mh
        }
      } else if curr-right.len() == 0 {
        // Erstes Rand-Element in dieser Zeile (Heuristik ohne expliziten Anker):
        // Falls links bereits mehrere Absätze stehen, spalten wir die älteren Absätze
        // als eigene Zeile ab und behalten den aktuellen Anker-Absatz (inkl. evtl. Überschrift davor),
        // damit das Rand-Element direkt neben seinem Anker-Absatz beginnt.
        let non-heading-count = curr-left.filter(x => x.type != "heading").len()
        if non-heading-count >= 2 {
          let split-at = curr-left.len() - 1
          if split-at >= 1 and curr-left.at(split-at - 1).type == "heading" {
            split-at = split-at - 1
          }
          if split-at > 0 {
            let flushed-left = curr-left.slice(0, split-at)
            let anchor-left = curr-left.slice(split-at)
            rows.push((left: flushed-left, right: ()))
            curr-left = anchor-left
            left-h = anchor-left.map(measure-main).fold(0pt, (a, b) => a + b)
          }
        }
        curr-right.push(it)
        right-h = mh
      } else if left-h > right-h + 12pt {
        // Die linke Hauptspalte ist bereits über das bisherige Rand-Element hinausgewachsen:
        // Wir können die Zeile ohne weisse Lücke abschliessen und das neue Rand-Element
        // auf Höhe des letzten/nächsten Absatzes verankern.
        let split-at = curr-left.len()
        if curr-left.len() >= 2 {
          let last-h = measure-main(curr-left.last())
          if (left-h - last-h) >= right-h {
            split-at = curr-left.len() - 1
            if split-at >= 1 and curr-left.at(split-at - 1).type == "heading" and (left-h - last-h - measure-main(curr-left.at(split-at - 1))) >= right-h {
              split-at = split-at - 1
            }
          }
        }
        let flushed-left = curr-left.slice(0, split-at)
        let anchor-left = curr-left.slice(split-at)
        rows.push((left: flushed-left, right: curr-right))
        curr-left = anchor-left
        left-h = anchor-left.map(measure-main).fold(0pt, (a, b) => a + b)
        curr-right = (it,)
        right-h = mh
      } else {
        // Die rechte Randspalte ist noch höher als der linke Text:
        // Kein neuer Grid-Zeilenumbruch (würde links ein weisses Loch reissen!),
        // sondern Rand-Element rechts darunter stapeln und Text links weiterfliessen lassen.
        curr-right.push(it)
        right-h = right-h + mh
      }
    } else {
      curr-left.push(it)
      left-h = left-h + measure-main(it)
    }
  }

  if curr-left.len() > 0 or curr-right.len() > 0 {
    rows.push((left: curr-left, right: curr-right))
  }
  return rows
}

#let render-tufte-body(blocks, margin-side: "right") = {
  let runs = build-tufte-runs(blocks)
  let is-left-margin = (margin-side == "left")
  for run in runs {
    if run.kind == "break" {
      pagebreak(weak: true)
    } else if run.kind == "full" {
      context [
        #block(width: 100%)[
          #render-tufte-single-block(run.item, is-margin: false, build-rows-fn: build-tufte-grid-rows, margin-side: margin-side)
        ]
      ]
    } else {
      context {
        let rows = build-tufte-grid-rows(run.items, main-w: tufte-main-w, margin-w: tufte-margin-w)
        let gutters = compute-tufte-row-gutters(rows)

        grid(
          columns: if is-left-margin { (tufte-margin-w, tufte-main-w) } else { (tufte-main-w, tufte-margin-w) },
          column-gutter: tufte-gutter,
          row-gutter: gutters,
          ..rows.map(r => {
            let main-cell = [
              #for l-it in r.left [
                #render-tufte-single-block(l-it, is-margin: false, build-rows-fn: build-tufte-grid-rows, margin-side: margin-side)
              ]
            ]
            let margin-cell = [
              #if r.right.len() > 0 [
                #stack(
                  spacing: 10pt,
                  ..r.right.map(r-it => render-tufte-single-block(r-it, is-margin: true, build-rows-fn: build-tufte-grid-rows, margin-side: margin-side))
                )
              ]
            ]
            if is-left-margin { (margin-cell, main-cell) } else { (main-cell, margin-cell) }
          }).flatten()
        )
      }
    }
  }
}

#let render-tufte-document(payload, margin-side: "right") = {
  let meta = payload.metadata
  let blocks = payload.blocks

  set document(
    title: single-line-title(meta.title),
    author: if meta.authors.len() > 0 { meta.authors.map(a => a.name) } else { ("LUKB Investment Office",) }
  )

  set text(
    font: font-body,
    weight: "light",
    size: 10pt,
    fill: lukb-text,
    lang: "de",
    region: "CH",
    costs: (orphan: 10000%, widow: 10000%)
  )

  show strong: set text(font: font-heading, weight: "medium", fill: lukb-navy)

  set par(
    justify: true,
    leading: 0.68em,
    spacing: 1.8em
  )

  set list(spacing: 0.9em)
  set enum(spacing: 0.9em)

  set page(
    paper: "a4",
    margin: (top: page-top-margin, bottom: page-bottom-margin, left: page-side-margin, right: page-side-margin),
    footer-descent: 12pt,
    footer: render-page-footer(meta, page-font-size: 9.5pt)
  )

  render-standard-header(meta, title-below: 2.2em, lead-below: 2.2em)
  render-tufte-body(blocks, margin-side: margin-side)
}

// ============================================================================
// Einspaltiger Hauptteil (für advisory_onecol)
// ============================================================================

#let render-one-column-body(
  blocks,
  callout-accent: lukb-cyan,
  textbox-bg: lukb-blue-100,
  textbox-text-fill: none,
  textbox-heading-fill: none,
  quote-accent: lukb-cyan,
  heading-below: 0.65em,
  heading-font: none,
  h1-fill: none,
  h2-fill: none,
  box-title-fill: none,
) = {
  for blk in blocks {
    if blk.type == "colbreak" {
      pagebreak(weak: true)
    } else {
      render-single-block(
        blk,
        in-box: false,
        inline-full: true,
        allow-float: false,
        callout-accent: callout-accent,
        textbox-bg: textbox-bg,
        textbox-text-fill: textbox-text-fill,
        textbox-heading-fill: textbox-heading-fill,
        quote-accent: quote-accent,
        heading-below: heading-below,
        heading-font: heading-font,
        h1-fill: h1-fill,
        h2-fill: h2-fill,
        box-title-fill: box-title-fill,
      )
    }
  }
}
