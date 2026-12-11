// ============================================================================
// LUKB Investment Fokus (Tufte-Stil, Randspalte links) — Publikations-Template
// Erbt die gesamte Tufte-Logik von `render-tufte-document` aus `lukb_base.typ`,
// sodass Änderungen am Tufte-Layout automatisch übernommen werden.
// ============================================================================

#import "../_common/lukb_base.typ": *

#let payload = json(bytes(sys.inputs.at("article_json")))
#render-tufte-document(payload, margin-side: "left")
