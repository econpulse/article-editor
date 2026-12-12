/**
 * LUKB Editor Modul: Vorschlagsmodus, Diff-Highlighting & Annehmen/Ablehnen
 */
(function () {
  "use strict";
  const E = (window.LUKBEditor = window.LUKBEditor || {});
  const state = E.state;
  function sendShinyEvent(name, payload) { return E.sendShinyEvent(name, payload); }
  function deepClone(obj) { return E.deepClone(obj); }
  function escapeHtml(str) { return E.escapeHtml(str); }
  function setAutosaveIndicator(status, text) {
    if (typeof E.setAutosaveIndicator === "function") E.setAutosaveIndicator(status, text);
  }

  let _navCursor = -1;

  const META_FIELD_DOM_MAP = {
    template_id: "#meta-template-id",
    title: "#meta-title",
    subtitle: "#meta-subtitle",
    lead: "#meta-lead",
    category: "#meta-category",
    header_series: "#meta-header-series",
    publication_date: "#meta-pub-date",
    authors: "#meta-authors-container",
    tags: "#meta-tags-container",
    disclaimer: "#meta-disclaimer",
  };

  function getActiveSuggestion() {
    const list = Array.isArray(state.suggestions) ? state.suggestions : [];
    const openList = list.filter(function (s) { return (s.open_count || 0) > 0; });
    if (openList.length === 0) return null;
    const found = openList.find(function (s) { return s.id === state.activeSuggestionId; });
    return found || openList[0];
  }

  function applyReadOnlyState() {
    const pane = document.querySelector(".cms-editor-pane");
    if (!pane) return;
    const isRo = state.editMode === "readonly";
    pane.classList.toggle("editor-readonly-mode", isRo);

    pane.querySelectorAll("button").forEach(function (btn) {
      if (
        btn.closest("#lukb-edit-mode-bar") ||
        btn.closest("#lukb-suggestions-banner") ||
        btn.closest(".lukb-sug-diff-box") ||
        btn.classList.contains("btn-expand-lazy-editor") ||
        btn.classList.contains("btn-collapse-lazy-editor")
      ) {
        return;
      }
      btn.disabled = isRo;
    });
    pane.querySelectorAll("input, select, textarea").forEach(function (el) {
      if (el.closest("#lukb-edit-mode-bar") || el.closest("#lukb-suggestions-banner") || el.closest(".lukb-sug-diff-box")) {
        return;
      }
      el.disabled = isRo;
    });
    pane.querySelectorAll('[contenteditable="true"], [data-ro-ce="1"]').forEach(function (ed) {
      if (isRo) {
        ed.setAttribute("contenteditable", "false");
        ed.dataset.roCe = "1";
      } else if (ed.dataset.roCe === "1") {
        ed.setAttribute("contenteditable", "true");
        delete ed.dataset.roCe;
      }
    });
    if (state.sortableInstance && typeof state.sortableInstance.option === "function") {
      state.sortableInstance.option("disabled", isRo);
    }
  }

  function switchEditMode(newMode) {
    const caps = state.capabilities || {};
    if (newMode === "direct" && !caps.can_edit) return;
    if (newMode === "suggest" && !caps.can_suggest) return;
    if (state.editMode === newMode) return;

    if (state.autosaveTimer) {
      clearTimeout(state.autosaveTimer);
      state.autosaveTimer = null;
    }

    if (newMode === "suggest") {
      state.suggestBaseArticle = deepClone(state.baseArticle || state.article);
      state.editMode = "suggest";
      setAutosaveIndicator("saved", "Vorschlagsmodus aktiv");
    } else {
      if (state.baseArticle) {
        state.article = deepClone(state.baseArticle);
      }
      state.editMode = "direct";
      state.isDirty = false;
      state.lastSavedSeq = state.editSeq;
      if (typeof E.renderMetadataForm === "function") E.renderMetadataForm();
      if (typeof E.renderBlocksCanvas === "function") E.renderBlocksCanvas();
      setAutosaveIndicator("saved", "Direktbearbeitung aktiv");
    }

    sendShinyEvent("lukb_set_edit_mode", { mode: newMode });
    renderEditModeBar();
    renderSuggestionsBanner();
    applySuggestionDecorations();
    if (typeof E.applyPeerFocusDecorations === "function") E.applyPeerFocusDecorations();
  }

  function renderEditModeBar() {
    const bar = document.getElementById("lukb-edit-mode-bar");
    if (!bar) return;
    const caps = state.capabilities || {};
    bar.innerHTML = "";

    if (!state.article) {
      bar.style.display = "none";
      return;
    }

    const openSuggestionsCount = (Array.isArray(state.suggestions) ? state.suggestions : []).filter(function (s) {
      return (s.open_count || 0) > 0;
    }).length;
    if (
      caps.can_edit &&
      !state.hasCollaborators &&
      !state.ownSuggestionId &&
      openSuggestionsCount === 0 &&
      state.editMode === "direct"
    ) {
      bar.style.display = "none";
      return;
    }

    bar.style.display = "flex";
    const left = document.createElement("div");
    left.className = "edit-mode-bar-left";

    if (caps.can_edit && caps.can_suggest) {
      const lbl = document.createElement("span");
      lbl.className = "edit-mode-label";
      lbl.textContent = "Bearbeitungsmodus:";
      left.appendChild(lbl);

      const seg = document.createElement("div");
      seg.className = "edit-mode-segmented";

      const btnDirect = document.createElement("button");
      btnDirect.type = "button";
      btnDirect.className = "edit-mode-seg-btn" + (state.editMode === "direct" ? " active" : "");
      btnDirect.textContent = "✎ Direkt bearbeiten";
      btnDirect.addEventListener("click", function () { switchEditMode("direct"); });

      const btnSuggest = document.createElement("button");
      btnSuggest.type = "button";
      btnSuggest.className = "edit-mode-seg-btn" + (state.editMode === "suggest" ? " active suggest-active" : "");
      btnSuggest.textContent = "💬 Änderungen vorschlagen";
      btnSuggest.addEventListener("click", function () { switchEditMode("suggest"); });

      seg.appendChild(btnDirect);
      seg.appendChild(btnSuggest);
      left.appendChild(seg);
    } else if (caps.can_suggest) {
      const badge = document.createElement("span");
      badge.className = "edit-mode-pill-suggest";
      badge.textContent = "💬 Prüf- & Vorschlagsmodus aktiv — Ihre Änderungen werden als Vorschlag für die Autoren gespeichert.";
      left.appendChild(badge);
    } else {
      const badge = document.createElement("span");
      badge.className = "edit-mode-pill-readonly";
      badge.textContent = "👁 Nur-Lese-Zugriff (Viewer)";
      left.appendChild(badge);
    }

    bar.appendChild(left);

    const right = document.createElement("div");
    right.className = "edit-mode-bar-right";
    if (state.editMode === "suggest" && state.ownSuggestionId) {
      const withdrawBtn = document.createElement("button");
      withdrawBtn.type = "button";
      withdrawBtn.className = "btn-lukb btn-lukb-ghost btn-lukb-sm";
      withdrawBtn.textContent = "✕ Eigenen Vorschlag zurückziehen";
      withdrawBtn.addEventListener("click", function () {
        sendShinyEvent("lukb_withdraw_suggestion", { suggestion_id: state.ownSuggestionId });
      });
      right.appendChild(withdrawBtn);
    }
    bar.appendChild(right);
  }

  function jumpToHighlightedChange(delta) {
    const els = Array.from(document.querySelectorAll(".lukb-suggestion-highlighted"));
    if (els.length === 0) return;
    _navCursor = (_navCursor + delta + els.length) % els.length;
    const target = els[_navCursor];
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "center" });
      target.classList.add("lukb-sug-pulse");
      setTimeout(function () { target.classList.remove("lukb-sug-pulse"); }, 900);
    }
  }

  function renderSuggestionsBanner() {
    const banner = document.getElementById("lukb-suggestions-banner");
    if (!banner) return;
    const list = (Array.isArray(state.suggestions) ? state.suggestions : []).filter(function (s) {
      return (s.open_count || 0) > 0;
    });

    if (list.length === 0) {
      banner.style.display = "none";
      banner.innerHTML = "";
      if (state.previewSuggestionEnabled) {
        state.previewSuggestionEnabled = false;
      }
      return;
    }

    const caps = state.capabilities || {};
    const activeSug = getActiveSuggestion() || list[0];
    state.activeSuggestionId = activeSug.id;
    const canDecide = !!(caps.can_edit && !activeSug.is_own);

    banner.style.display = "flex";
    banner.innerHTML = "";

    const topRow = document.createElement("div");
    topRow.className = "suggestions-banner-row";

    const titleWrap = document.createElement("div");
    titleWrap.className = "suggestions-banner-title";
    titleWrap.innerHTML = activeSug.is_own && list.length === 1
      ? "<strong>💬 Meine Änderungsvorschläge:</strong>"
      : "<strong>💬 Offene Änderungsvorschläge:</strong>";

    list.forEach(function (sug) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "sug-author-chip" + (sug.id === activeSug.id ? " active" : "");
      const authorLbl = sug.is_own ? "Meine Änderungen" : (sug.author_display_name || sug.author_user);
      chip.textContent = authorLbl + " (" + sug.open_count + ")";
      chip.addEventListener("click", function () {
        state.activeSuggestionId = sug.id;
        _navCursor = -1;
        renderSuggestionsBanner();
        applySuggestionDecorations();
        if (state.previewSuggestionEnabled) {
          sendShinyEvent("lukb_preview_suggestion_toggle", {
            suggestion_id: sug.id,
            enabled: true,
            preview_mode: state.previewMode || "pdf",
          });
        }
      });
      titleWrap.appendChild(chip);
    });
    topRow.appendChild(titleWrap);

    const actions = document.createElement("div");
    actions.className = "suggestions-banner-actions";

    const hlBtn = document.createElement("button");
    hlBtn.type = "button";
    hlBtn.className = "btn-lukb btn-lukb-ghost btn-lukb-sm" + (state.highlightSuggestions ? " active" : "");
    hlBtn.textContent = state.highlightSuggestions ? "👁 Hervorhebung: An" : "👁 Hervorhebung: Aus";
    hlBtn.addEventListener("click", function () {
      state.highlightSuggestions = !state.highlightSuggestions;
      renderSuggestionsBanner();
      applySuggestionDecorations();
    });
    actions.appendChild(hlBtn);

    const prevBtn = document.createElement("button");
    prevBtn.type = "button";
    prevBtn.className = "btn-lukb btn-lukb-ghost btn-lukb-sm";
    prevBtn.textContent = "↑";
    prevBtn.title = "Vorherige Änderung";
    prevBtn.addEventListener("click", function () { jumpToHighlightedChange(-1); });
    actions.appendChild(prevBtn);

    const nextBtn = document.createElement("button");
    nextBtn.type = "button";
    nextBtn.className = "btn-lukb btn-lukb-ghost btn-lukb-sm";
    nextBtn.textContent = "↓ Nächste";
    nextBtn.title = "Nächste Änderung";
    nextBtn.addEventListener("click", function () { jumpToHighlightedChange(1); });
    actions.appendChild(nextBtn);

    const pvBtn = document.createElement("button");
    pvBtn.type = "button";
    pvBtn.className = "btn-lukb btn-lukb-ghost btn-lukb-sm" + (state.previewSuggestionEnabled ? " sug-preview-active" : "");
    pvBtn.textContent = state.previewSuggestionEnabled ? "📄 Vorschau: Mit Vorschlag" : "📄 Vorschau mit Vorschlag testen";
    pvBtn.addEventListener("click", function () {
      state.previewSuggestionEnabled = !state.previewSuggestionEnabled;
      renderSuggestionsBanner();
      sendShinyEvent("lukb_preview_suggestion_toggle", {
        suggestion_id: activeSug.id,
        enabled: state.previewSuggestionEnabled,
        preview_mode: state.previewMode || "pdf",
      });
    });
    actions.appendChild(pvBtn);

    if (canDecide) {
      const acceptAllBtn = document.createElement("button");
      acceptAllBtn.type = "button";
      acceptAllBtn.className = "btn-lukb btn-lukb-sm sug-btn-accept";
      acceptAllBtn.textContent = "✓ Alle annehmen";
      acceptAllBtn.addEventListener("click", function () {
        sendShinyEvent("lukb_decide_suggestion_all", {
          suggestion_id: activeSug.id,
          decision: "accept_all",
        });
      });
      actions.appendChild(acceptAllBtn);

      const rejectAllBtn = document.createElement("button");
      rejectAllBtn.type = "button";
      rejectAllBtn.className = "btn-lukb btn-lukb-sm sug-btn-reject";
      rejectAllBtn.textContent = "✕ Alle ablehnen";
      rejectAllBtn.addEventListener("click", function () {
        sendShinyEvent("lukb_decide_suggestion_all", {
          suggestion_id: activeSug.id,
          decision: "reject_all",
        });
      });
      actions.appendChild(rejectAllBtn);
    }

    topRow.appendChild(actions);
    banner.appendChild(topRow);
  }

  function buildDiffBoxElement(sug, item, canDecide) {
    const box = document.createElement("div");
    box.className = "lukb-sug-diff-box lukb-sug-action-" + (item.action || "modified");

    const hdr = document.createElement("div");
    hdr.className = "lukb-sug-diff-header";

    const badge = document.createElement("span");
    badge.className = "lukb-sug-badge";
    const actionLabel = item.action === "added"
      ? "Neu vorgeschlagen"
      : (item.action === "deleted" ? "Löschen vorgeschlagen" : (item.action === "moved" ? "Verschoben" : "Geändert"));
    badge.textContent = "💬 " + (sug.author_display_name || sug.author_user) + " · " + actionLabel;
    hdr.appendChild(badge);

    if (item.has_conflict) {
      const cBadge = document.createElement("span");
      cBadge.className = "lukb-sug-conflict-pill";
      cBadge.textContent = "⚠ Entwurf inzwischen geändert";
      hdr.appendChild(cBadge);
    }

    if (canDecide) {
      const btns = document.createElement("div");
      btns.className = "lukb-sug-diff-btns";

      const accBtn = document.createElement("button");
      accBtn.type = "button";
      accBtn.className = "btn-lukb btn-lukb-sm sug-btn-accept";
      accBtn.textContent = item.action === "deleted" ? "✓ Löschen bestätigen" : (item.action === "added" ? "✓ Einfügen" : "✓ Annehmen");
      accBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        sendShinyEvent("lukb_decide_suggestion_item", {
          suggestion_id: sug.id,
          target_key: item.key,
          decision: "accept",
        });
      });

      const rejBtn = document.createElement("button");
      rejBtn.type = "button";
      rejBtn.className = "btn-lukb btn-lukb-sm sug-btn-reject";
      rejBtn.textContent = item.action === "deleted" ? "✕ Behalten" : "✕ Ablehnen";
      rejBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        sendShinyEvent("lukb_decide_suggestion_item", {
          suggestion_id: sug.id,
          target_key: item.key,
          decision: "reject",
        });
      });

      btns.appendChild(accBtn);
      btns.appendChild(rejBtn);
      hdr.appendChild(btns);
    }

    box.appendChild(hdr);

    if (item.diff_html) {
      const diffBody = document.createElement("div");
      diffBody.className = "lukb-sug-diff-content";
      diffBody.innerHTML = item.diff_html;
      box.appendChild(diffBody);
    } else if (Array.isArray(item.details) && item.details.length > 0) {
      const ul = document.createElement("ul");
      ul.className = "lukb-sug-diff-details";
      item.details.forEach(function (d) {
        const li = document.createElement("li");
        li.textContent = d;
        ul.appendChild(li);
      });
      box.appendChild(ul);
    }

    if (item.action === "added" && item.preview_text) {
      const pv = document.createElement("div");
      pv.className = "lukb-sug-added-preview";
      pv.textContent = item.preview_text;
      box.appendChild(pv);
    }

    return box;
  }

  function clearSuggestionDecorations() {
    document.querySelectorAll(".lukb-sug-diff-box, .lukb-sug-ghost-card, .lukb-sug-order-card").forEach(function (el) {
      el.remove();
    });
    document.querySelectorAll(".lukb-suggestion-highlighted").forEach(function (el) {
      el.classList.remove("lukb-suggestion-highlighted", "lukb-sug-modified", "lukb-sug-deleted", "lukb-sug-added");
    });
  }

  function applySuggestionDecorations() {
    clearSuggestionDecorations();
    applyReadOnlyState();

    if (!state.highlightSuggestions) return;
    const caps = state.capabilities || {};
    const activeSug = getActiveSuggestion();
    if (!activeSug || !Array.isArray(activeSug.items) || activeSug.items.length === 0) return;
    if (!caps.can_edit && !activeSug.is_own) return;

    const canDecide = !!(caps.can_edit && !activeSug.is_own);
    const canvas = document.getElementById("lukb-blocks-canvas");

    activeSug.items.forEach(function (item) {
      if (item.kind === "meta") {
        const sel = META_FIELD_DOM_MAP[item.field];
        const target = sel ? document.querySelector(sel) : null;
        if (!target) return;
        const container = target.closest(".field-group") || target.parentElement;
        if (container) {
          container.classList.add("lukb-suggestion-highlighted", "lukb-sug-modified");
          const diffBox = buildDiffBoxElement(activeSug, item, canDecide);
          container.appendChild(diffBox);
        }
        return;
      }

      if (item.kind === "order" && canvas) {
        const orderCard = document.createElement("div");
        orderCard.className = "lukb-sug-order-card lukb-suggestion-highlighted";
        orderCard.appendChild(buildDiffBoxElement(activeSug, item, canDecide));
        canvas.insertBefore(orderCard, canvas.firstChild);
        return;
      }

      if (item.kind === "block" && canvas) {
        const existingCard = canvas.querySelector('.cms-block-card[data-block-id="' + item.block_id + '"]');

        if (item.action === "added") {
          if (existingCard && activeSug.is_own && state.editMode === "suggest") {
            existingCard.classList.add("lukb-suggestion-highlighted", "lukb-sug-added");
            const body = existingCard.querySelector(".block-body") || existingCard;
            body.insertBefore(buildDiffBoxElement(activeSug, item, false), body.firstChild);
            return;
          }
          const ghost = document.createElement("div");
          ghost.className = "lukb-sug-ghost-card lukb-suggestion-highlighted lukb-sug-added";
          ghost.appendChild(buildDiffBoxElement(activeSug, item, canDecide));
          const anchor = item.anchor_prev_id
            ? canvas.querySelector('.cms-block-card[data-block-id="' + item.anchor_prev_id + '"]')
            : null;
          if (anchor && anchor.nextSibling) {
            canvas.insertBefore(ghost, anchor.nextSibling);
          } else if (anchor) {
            canvas.appendChild(ghost);
          } else {
            canvas.insertBefore(ghost, canvas.firstChild);
          }
          return;
        }

        if (existingCard) {
          existingCard.classList.add("lukb-suggestion-highlighted", item.action === "deleted" ? "lukb-sug-deleted" : "lukb-sug-modified");
          const body = existingCard.querySelector(".block-body") || existingCard;
          body.insertBefore(buildDiffBoxElement(activeSug, item, canDecide), body.firstChild);
        } else if (item.action === "deleted" && activeSug.is_own && state.editMode === "suggest") {
          const delGhost = document.createElement("div");
          delGhost.className = "lukb-sug-ghost-card lukb-sug-ghost-deleted lukb-suggestion-highlighted lukb-sug-deleted";
          delGhost.appendChild(buildDiffBoxElement(activeSug, item, false));
          canvas.appendChild(delGhost);
        }
      }
    });
  }

  function registerSuggestionMessageHandlers() {
    if (!window.Shiny || !window.Shiny.addCustomMessageHandler) return;

    window.Shiny.addCustomMessageHandler("lukb_suggestions_updated", function (msg) {
      if (!msg || !state.article || (msg.article_id && msg.article_id !== state.article.id)) return;
      if (msg.has_collaborators !== undefined) {
        state.hasCollaborators = !!msg.has_collaborators;
      }
      state.suggestions = Array.isArray(msg.suggestions) ? msg.suggestions : [];
      renderEditModeBar();
      renderSuggestionsBanner();
      applySuggestionDecorations();
    });

    window.Shiny.addCustomMessageHandler("lukb_suggestion_save_ack", function (msg) {
      if (!msg) return;
      state.ownSuggestionId = msg.suggestion_id || state.ownSuggestionId;
      state.isDirty = false;
      if (msg.client_edit_seq !== undefined && msg.client_edit_seq !== null) {
        state.lastSavedSeq = Math.max(state.lastSavedSeq || 0, Number(msg.client_edit_seq));
      }
      setAutosaveIndicator("saved", "Vorschlag gespeichert");
      renderEditModeBar();
    });

    window.Shiny.addCustomMessageHandler("lukb_suggestion_withdrawn", function (msg) {
      if (!msg || !state.article || (msg.article_id && msg.article_id !== state.article.id)) return;
      state.ownSuggestionId = null;
      if (msg.article) {
        state.article = msg.article;
        state.baseArticle = deepClone(msg.article);
        state.suggestBaseArticle = deepClone(msg.article);
        state.isDirty = false;
        if (typeof E.renderMetadataForm === "function") E.renderMetadataForm();
        if (typeof E.renderBlocksCanvas === "function") E.renderBlocksCanvas();
      }
      renderEditModeBar();
      setAutosaveIndicator("saved", "Vorschlag zurückgezogen");
    });

    window.Shiny.addCustomMessageHandler("lukb_suggestion_conflict", function (msg) {
      if (!msg) return;
      const ok = window.confirm(
        (msg.message || "Der Hauptentwurf wurde zwischenzeitlich geändert.") +
        "\n\nMöchten Sie den Vorschlag trotzdem übernehmen und den aktuellen Entwurf an dieser Stelle überschreiben?"
      );
      if (!ok) return;
      if (msg.target_key === "__all__") {
        sendShinyEvent("lukb_decide_suggestion_all", {
          suggestion_id: msg.suggestion_id,
          decision: msg.decision || "accept_all",
          force_overwrite: true,
        });
      } else {
        sendShinyEvent("lukb_decide_suggestion_item", {
          suggestion_id: msg.suggestion_id,
          target_key: msg.target_key,
          decision: msg.decision || "accept",
          force_overwrite: true,
        });
      }
    });
  }

  Object.assign(E, {
    renderEditModeBar: renderEditModeBar,
    renderSuggestionsBanner: renderSuggestionsBanner,
    applySuggestionDecorations: applySuggestionDecorations,
    applyReadOnlyState: applyReadOnlyState,
    registerSuggestionMessageHandlers: registerSuggestionMessageHandlers,
  });
})();
