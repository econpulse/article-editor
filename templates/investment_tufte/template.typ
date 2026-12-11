// ============================================================================
// LUKB Investment Fokus (Tufte-Stil) — Publikations-Template (Typst 0.15+)
// Standard-Schriftart: Yoga Sans for LUKB Light
// Überschriften-Schriftart: Yoga Sans for LUKB Medium
// Asymmetrischer Body-Satz: 116mm Hauptspalte + 8mm Steg + 56mm Randbereich (rechts)
// Nutzt `render-tufte-document` aus `templates/_common/lukb_base.typ`.
// ============================================================================

#import "../_common/lukb_base.typ": *

#let payload = json(bytes(sys.inputs.at("article_json")))
#render-tufte-document(payload, margin-side: "right")
