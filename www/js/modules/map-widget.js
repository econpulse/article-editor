/**
 * LUKB Editor Modul: Interaktives Offline-Map-Widget (Natural Earth TopoJSON + D3.js)
 * - 100 % offline-fähig (lokale Vendor-Libs & Geo-Daten unter data/geo/)
 * - Maus-Draggen (Pan) & Mausrad-Zoom + +/- Buttons + Region-Presets
 * - Vertikale Ausdehnung des Kartenfensters per Drag-Handle (steuert zugleich das Export-Seitenverhältnis)
 * - Deutschsprachige Beschriftung (Länder, Meere/Ozeane, Städte)
 * - Einfacher Border-Modus mit LUKB-Farbpaletten (Land, Gewässer, Länder-Hervorhebung per Klick)
 * - Exportiert druckfertiges Vektor-SVG in io_assets (analog Grafik-Upload)
 */
(function () {
  "use strict";

  const E = (window.LUKBEditor = window.LUKBEditor || {});
  const state = E.state;

  function createFullLayoutControl() { return E.createFullLayoutControl.apply(this, arguments); }
  function markDirty() { return E.markDirty.apply(this, arguments); }

  const BASE_W = 760;
  const BASE_H = 420;

  const COLOR_PRESETS = {
    lukb_berry_blue: {
      label: "LUKB Berry 50 / Blue 100",
      water: "#BCE2FE",
      land: "#F8EEF5",
      landHover: "#EED8E7",
      isolatedLand: "#E8CDE0",
      highlight: "#70024C",
      highlightStroke: "#480C34",
      border: "#9C658B",
      graticule: "#A4D4FB",
      countryLabel: "#480C34",
      cityDot: "#70024C",
      cityLabel: "#480C34",
      oceanLabel: "#005A9C",
      river: "#6BB5EC",
      reliefRange: "rgba(72, 12, 52, 0.11)",
      reliefPlateau: "rgba(72, 12, 52, 0.055)",
      reliefDesert: "rgba(197, 155, 39, 0.11)",
      reliefBasin: "rgba(255, 255, 255, 0.16)",
      peakColor: "#480C34",
    },
    lukb_classic: {
      label: "LUKB Klassik (Hellblau / Schiefer)",
      water: "#EAF3FA",
      land: "#FFFFFF",
      landHover: "#D9ECFA",
      isolatedLand: "#D9ECFA",
      highlight: "#009FE3",
      highlightStroke: "#005A9C",
      border: "#5D7A99",
      graticule: "#D6E4F0",
      countryLabel: "#2C4159",
      cityDot: "#002855",
      cityLabel: "#002855",
      oceanLabel: "#5A83A8",
      river: "#7BB8E8",
      reliefRange: "rgba(0, 40, 85, 0.10)",
      reliefPlateau: "rgba(0, 40, 85, 0.05)",
      reliefDesert: "rgba(197, 155, 39, 0.10)",
      reliefBasin: "rgba(255, 255, 255, 0.25)",
      peakColor: "#002855",
    },
    lukb_navy: {
      label: "LUKB Navy (Dunkelblau / Eisblau)",
      water: "#DDEAF5",
      land: "#F4F7FA",
      landHover: "#DCE8F5",
      isolatedLand: "#DCE8F5",
      highlight: "#002855",
      highlightStroke: "#001A38",
      border: "#4A6785",
      graticule: "#CBDCEB",
      countryLabel: "#1A2B3C",
      cityDot: "#009FE3",
      cityLabel: "#002855",
      oceanLabel: "#4B7299",
      river: "#6DA9D8",
      reliefRange: "rgba(0, 40, 85, 0.11)",
      reliefPlateau: "rgba(0, 40, 85, 0.055)",
      reliefDesert: "rgba(197, 155, 39, 0.10)",
      reliefBasin: "rgba(255, 255, 255, 0.22)",
      peakColor: "#002855",
    },
    minimal_clean: {
      label: "Minimal (Weiss / Dezente Grenzen)",
      water: "#F5F8FB",
      land: "#E9EFF5",
      landHover: "#D6E6F4",
      isolatedLand: "#D6E6F4",
      highlight: "#005A9C",
      highlightStroke: "#002855",
      border: "#7A90A6",
      graticule: "#E3EBF3",
      countryLabel: "#3A4E63",
      cityDot: "#002855",
      cityLabel: "#1A2433",
      oceanLabel: "#7B93AB",
      river: "#8DB6D8",
      reliefRange: "rgba(0, 40, 85, 0.09)",
      reliefPlateau: "rgba(0, 40, 85, 0.045)",
      reliefDesert: "rgba(197, 155, 39, 0.08)",
      reliefBasin: "rgba(255, 255, 255, 0.22)",
      peakColor: "#1A2433",
    },
  };

  const REGION_PRESETS = {
    world: { label: "Welt", k: 1.0, lon: 10, lat: 18 },
    europe: { label: "Europa", k: 3.4, lon: 12, lat: 50 },
    dach: { label: "Schweiz / DACH", k: 7.5, lon: 9.2, lat: 47.6 },
    ch: { label: "Schweiz", k: 16.0, lon: 8.23, lat: 46.82 },
    north_america: { label: "Nordamerika", k: 2.3, lon: -96, lat: 41 },
    asia_pacific: { label: "Asien-Pazifik", k: 2.3, lon: 108, lat: 24 },
  };

  let geoDataPromise = null;
  let geo10mPromise = null;
  let hillshadePromise = null;

  function loadHillshadeData() {
    if (hillshadePromise) return hillshadePromise;
    hillshadePromise = new Promise(function (resolve) {
      const img = new Image();
      img.onload = function () {
        try {
          const c = document.createElement("canvas");
          c.width = img.naturalWidth || img.width;
          c.height = img.naturalHeight || img.height;
          const ctx = c.getContext("2d");
          ctx.drawImage(img, 0, 0);
          const idata = ctx.getImageData(0, 0, c.width, c.height);
          resolve({ data: idata.data, width: c.width, height: c.height });
        } catch (err) {
          console.warn("Hillshade-Canvas konnte nicht gelesen werden:", err);
          resolve(null);
        }
      };
      img.onerror = function () { resolve(null); };
      img.src = "data/geo/hillshade-10m.jpg";
    });
    return hillshadePromise;
  }

  function fixD3Winding(featureCollection) {
    const d3 = window.d3;
    if (!d3 || !featureCollection || !Array.isArray(featureCollection.features)) {
      return featureCollection;
    }
    featureCollection.features.forEach(function (f) {
      if (!f || !f.geometry) return;
      if (f.geometry.type === "Polygon") {
        if (d3.geoArea(f) > 2 * Math.PI) {
          f.geometry.coordinates.forEach(function (ring) { ring.reverse(); });
        }
      } else if (f.geometry.type === "MultiPolygon") {
        f.geometry.coordinates.forEach(function (poly) {
          const sub = { type: "Feature", geometry: { type: "Polygon", coordinates: poly } };
          if (d3.geoArea(sub) > 2 * Math.PI) {
            poly.forEach(function (ring) { ring.reverse(); });
          }
        });
      }
    });
    return featureCollection;
  }

  function loadGeo10mData() {
    if (geo10mPromise) return geo10mPromise;
    geo10mPromise = fetch("data/geo/countries-10m.json")
      .then(function (r) {
        if (!r.ok) throw new Error("countries-10m.json konnte nicht geladen werden");
        return r.json();
      })
      .then(function (world10) {
        return fixD3Winding(window.topojson.feature(world10, world10.objects.countries));
      })
      .catch(function (err) {
        console.warn("1:10m Detaildaten konnten nicht geladen werden, bleibe auf 1:50m:", err);
        return null;
      });
    return geo10mPromise;
  }

  function loadGeoData() {
    if (geoDataPromise) return geoDataPromise;
    geoDataPromise = Promise.all([
      fetch("data/geo/countries-50m.json").then(function (r) {
        if (!r.ok) throw new Error("countries-50m.json konnte nicht geladen werden");
        return r.json();
      }),
      fetch("data/geo/labels_de.json").then(function (r) {
        if (!r.ok) throw new Error("labels_de.json konnte nicht geladen werden");
        return r.json();
      }),
    ]).then(function (res) {
      const world = res[0];
      const labels = res[1];
      const countries50m = window.topojson.feature(world, world.objects.countries);
      const land50m = world.objects.land ? window.topojson.feature(world, world.objects.land) : null;
      const result = {
        countries50m: countries50m,
        land50m: land50m,
        countries10m: null,
        lakes: null,
        lakes10m: null,
        rivers: null,
        rivers10m: null,
        hillshade: null,
        peaks10m: null,
        labels: labels,
      };
      // 1:10m Detaildaten + Seen/Flüsse/Hillshade im Hintergrund laden
      loadGeo10mData().then(function (c10) {
        if (c10) result.countries10m = c10;
      });
      loadHillshadeData().then(function (hs) {
        if (hs) {
          result.hillshade = hs;
          window.dispatchEvent(new CustomEvent("lukb_geo_extras_ready"));
        }
      });
      Promise.all([
        fetch("data/geo/lakes-50m.json").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
        fetch("data/geo/rivers-50m.json").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
      ]).then(function (extras) {
        if (extras[0]) result.lakes = fixD3Winding(extras[0]);
        if (extras[1]) result.rivers = extras[1];
        window.dispatchEvent(new CustomEvent("lukb_geo_extras_ready"));
      });
      Promise.all([
        fetch("data/geo/lakes-10m.json?v=2").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
        fetch("data/geo/rivers-10m.json").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
        fetch("data/geo/peaks-10m.json").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
        fetch("data/geo/places_de.json?v=2").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
      ]).then(function (extras10) {
        if (extras10[0]) result.lakes10m = fixD3Winding(extras10[0]);
        if (extras10[1]) result.rivers10m = extras10[1];
        if (extras10[2]) result.peaks10m = extras10[2];
        if (extras10[3]) {
          const rawPlaces = extras10[3];
          result.places = {
            cities: Array.isArray(rawPlaces.cities)
              ? rawPlaces.cities.map(function (c) {
                  return { name: c[0], lon: c[1], lat: c[2], pop: c[3], tier: c[4] };
                })
              : [],
            regions: Array.isArray(rawPlaces.regions)
              ? rawPlaces.regions.map(function (r) {
                  return { name: r[0], lon: r[1], lat: r[2], scalerank: r[3], kind: r[4] };
                })
              : [],
          };
        }
        window.dispatchEvent(new CustomEvent("lukb_geo_extras_ready"));
      });
      return result;
    });
    return geoDataPromise;
  }

  function ensureMapConfig(blk) {
    if (!blk.map_config || typeof blk.map_config !== "object") {
      blk.map_config = {};
    }
    const c = blk.map_config;
    if (!blk.chart_height_mm) blk.chart_height_mm = 80;
    if (typeof c.projection !== "string" || !c.projection) c.projection = "natural_earth";
    if (typeof c.color_preset !== "string" || !COLOR_PRESETS[c.color_preset]) c.color_preset = "lukb_berry_blue";
    if (typeof c.viewport_height !== "number" || c.viewport_height < 160) c.viewport_height = Math.round(blk.chart_height_mm * 5.2);
    if (typeof c.show_labels !== "boolean") c.show_labels = true;
    if (typeof c.show_cities !== "boolean") c.show_cities = true;
    if (typeof c.show_region_labels !== "boolean") c.show_region_labels = true;
    if (typeof c.show_oceans !== "boolean") c.show_oceans = true;
    if (typeof c.show_water_features !== "boolean") c.show_water_features = true;
    if (typeof c.show_relief !== "boolean") c.show_relief = true;
    if (typeof c.relief_alpha !== "number" || !isFinite(c.relief_alpha)) c.relief_alpha = 0.35;
    if (!Array.isArray(c.highlighted_countries)) c.highlighted_countries = [];
    if (!Array.isArray(c.isolated_countries)) c.isolated_countries = [];
    if (!Array.isArray(c.markers)) c.markers = [];
    if (typeof c.k !== "number" || !isFinite(c.k)) c.k = 3.2;
    if (typeof c.tx !== "number" || !isFinite(c.tx)) c.tx = null;
    if (typeof c.ty !== "number" || !isFinite(c.ty)) c.ty = null;
    if (!Array.isArray(c.rotate) || c.rotate.length !== 2) c.rotate = [-10, -25];
    return c;
  }

  function createProjection(projType, rotate) {
    const d3 = window.d3;
    if (projType === "mercator") {
      return d3.geoMercator().scale(120).translate([BASE_W / 2, BASE_H / 2 + 28]);
    }
    if (projType === "orthographic") {
      const r = Array.isArray(rotate) && rotate.length === 2 ? rotate : [-10, -25];
      return d3.geoOrthographic().scale(190).translate([BASE_W / 2, BASE_H / 2]).rotate([r[0], r[1], 0]);
    }
    // Default: Natural Earth
    return d3.geoNaturalEarth1().scale(142).translate([BASE_W / 2, BASE_H / 2 + 8]);
  }

  function buildMapBlockBody(container, blk) {
    const cfg = ensureMapConfig(blk);

    // Zeile 1: Kartentitel & Layout-Breite
    const topGrid = document.createElement("div");
    topGrid.style.display = "grid";
    topGrid.style.gridTemplateColumns = "1fr 190px";
    topGrid.style.gap = "10px";
    topGrid.style.marginBottom = "10px";

    const titleWrap = document.createElement("div");
    const titleLbl = document.createElement("label");
    titleLbl.className = "field-label";
    titleLbl.textContent = "Kartentitel (Yoga Sans Medium)";
    const titleInp = document.createElement("input");
    titleInp.type = "text";
    titleInp.className = "cms-input font-medium";
    titleInp.placeholder = "z.B. Fokusregion Europa & Schweiz";
    titleInp.value = blk.title || "";
    titleInp.addEventListener("input", function () {
      blk.title = titleInp.value;
      markDirty();
    });
    titleWrap.appendChild(titleLbl);
    titleWrap.appendChild(titleInp);

    const layoutWrap = createFullLayoutControl(blk);
    layoutWrap.addEventListener("change", function () {
      syncViewportToPdfAspect();
      scheduleExport();
    });
    topGrid.appendChild(titleWrap);
    topGrid.appendChild(layoutWrap);
    container.appendChild(topGrid);

    // Zeile 2: Karten-Untertitel
    const subWrap = document.createElement("div");
    subWrap.className = "field-group";
    const subLbl = document.createElement("label");
    subLbl.className = "field-label";
    subLbl.textContent = "Karten-Untertitel (z.B. Region, Fokus, Zeitraum)";
    const subInp = document.createElement("input");
    subInp.type = "text";
    subInp.className = "cms-input";
    subInp.placeholder = "z.B. Ausgewählte Wirtschaftsräume";
    subInp.value = blk.subtitle || "";
    subInp.addEventListener("input", function () {
      blk.subtitle = subInp.value;
      markDirty();
    });
    subWrap.appendChild(subLbl);
    subWrap.appendChild(subInp);
    container.appendChild(subWrap);

    // Zeile 3: Karten-Steuerleiste
    const toolbar = document.createElement("div");
    toolbar.className = "map-widget-toolbar";

    // Region-Schnellwahl
    const regionWrap = document.createElement("div");
    regionWrap.className = "map-toolbar-group";
    const regionLbl = document.createElement("span");
    regionLbl.className = "map-toolbar-label";
    regionLbl.textContent = "Ausschnitt:";
    const regionSel = document.createElement("select");
    regionSel.className = "cms-select map-toolbar-select";
    const defaultOpt = document.createElement("option");
    defaultOpt.value = "";
    defaultOpt.textContent = "Region wählen…";
    regionSel.appendChild(defaultOpt);
    Object.keys(REGION_PRESETS).forEach(function (key) {
      const opt = document.createElement("option");
      opt.value = key;
      opt.textContent = REGION_PRESETS[key].label;
      regionSel.appendChild(opt);
    });
    regionWrap.appendChild(regionLbl);
    regionWrap.appendChild(regionSel);
    toolbar.appendChild(regionWrap);

    const applyViewBtn = document.createElement("button");
    applyViewBtn.type = "button";
    applyViewBtn.className = "map-apply-view-btn";
    applyViewBtn.textContent = "Ausschnitt übernehmen";
    applyViewBtn.title = "Aktuellen Kartenausschnitt als SVG-Bild übernehmen und speichern";
    toolbar.appendChild(applyViewBtn);

    // Projektion
    const projWrap = document.createElement("div");
    projWrap.className = "map-toolbar-group";
    const projLbl = document.createElement("span");
    projLbl.className = "map-toolbar-label";
    projLbl.textContent = "Projektion:";
    const projSel = document.createElement("select");
    projSel.className = "cms-select map-toolbar-select";
    [
      { val: "natural_earth", label: "Natural Earth" },
      { val: "mercator", label: "Mercator (Regional)" },
      { val: "orthographic", label: "Globus" },
    ].forEach(function (o) {
      const opt = document.createElement("option");
      opt.value = o.val;
      opt.textContent = o.label;
      if (cfg.projection === o.val) opt.selected = true;
      projSel.appendChild(opt);
    });
    projWrap.appendChild(projLbl);
    projWrap.appendChild(projSel);
    toolbar.appendChild(projWrap);

    // Farbschema
    const colorWrap = document.createElement("div");
    colorWrap.className = "map-toolbar-group";
    const colorLbl = document.createElement("span");
    colorLbl.className = "map-toolbar-label";
    colorLbl.textContent = "Farben:";
    const colorSel = document.createElement("select");
    colorSel.className = "cms-select map-toolbar-select";
    Object.keys(COLOR_PRESETS).forEach(function (k) {
      const opt = document.createElement("option");
      opt.value = k;
      opt.textContent = COLOR_PRESETS[k].label;
      if (cfg.color_preset === k) opt.selected = true;
      colorSel.appendChild(opt);
    });
    colorWrap.appendChild(colorLbl);
    colorWrap.appendChild(colorSel);
    toolbar.appendChild(colorWrap);

    // Label-Toggles
    const togglesWrap = document.createElement("div");
    togglesWrap.className = "map-toolbar-group map-toolbar-checks";
    function makeCheck(labelText, propName) {
      const lbl = document.createElement("label");
      lbl.className = "map-check-label";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = !!cfg[propName];
      cb.addEventListener("change", function () {
        cfg[propName] = cb.checked;
        updateStylesAndLabels();
        scheduleExport();
        markDirty();
      });
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(" " + labelText));
      return lbl;
    }
    togglesWrap.appendChild(makeCheck("Länder", "show_labels"));
    togglesWrap.appendChild(makeCheck("Städte", "show_cities"));
    togglesWrap.appendChild(makeCheck("Gebirge/Inseln", "show_region_labels"));
    togglesWrap.appendChild(makeCheck("Meere", "show_oceans"));
    togglesWrap.appendChild(makeCheck("Flüsse/Seen", "show_water_features"));
    toolbar.appendChild(togglesWrap);

    // Relief-Alpha Dropdown (Raster-Hillshade mit Alpha-Level)
    const reliefWrap = document.createElement("div");
    reliefWrap.className = "map-toolbar-group";
    const reliefLbl = document.createElement("span");
    reliefLbl.className = "map-toolbar-label";
    reliefLbl.textContent = "Relief:";
    const reliefSel = document.createElement("select");
    reliefSel.className = "cms-select map-toolbar-select";
    [
      { val: "0", label: "Aus" },
      { val: "0.2", label: "20 % (Dezent)" },
      { val: "0.35", label: "35 % (Standard)" },
      { val: "0.5", label: "50 % (Kräftig)" },
      { val: "0.7", label: "70 % (Stark)" },
    ].forEach(function (o) {
      const opt = document.createElement("option");
      opt.value = o.val;
      opt.textContent = o.label;
      const cur = cfg.show_relief ? String(cfg.relief_alpha) : "0";
      if (cur === o.val) opt.selected = true;
      reliefSel.appendChild(opt);
    });
    reliefSel.addEventListener("change", function () {
      const v = parseFloat(reliefSel.value);
      cfg.show_relief = v > 0;
      if (v > 0) cfg.relief_alpha = v;
      updateHillshadeOverlay();
      updateStylesAndLabels();
      scheduleExport();
      markDirty();
    });
    reliefWrap.appendChild(reliefLbl);
    reliefWrap.appendChild(reliefSel);
    toolbar.appendChild(reliefWrap);

    // Marker-Modus Button
    let markerMode = false;
    const markerBtn = document.createElement("button");
    markerBtn.type = "button";
    markerBtn.className = "map-marker-add-btn";
    markerBtn.innerHTML = "📍 + Marker";
    markerBtn.title = "Aktivieren und auf die Karte klicken, um einen eigenen Marker mit Text zu setzen";
    toolbar.appendChild(markerBtn);

    container.appendChild(toolbar);

    const isolatedChipsBar = document.createElement("div");
    isolatedChipsBar.className = "map-marker-chips";
    isolatedChipsBar.style.display = "none";
    container.appendChild(isolatedChipsBar);

    const markerChipsBar = document.createElement("div");
    markerChipsBar.className = "map-marker-chips";
    markerChipsBar.style.display = "none";
    container.appendChild(markerChipsBar);

    // Zeile 4: Interaktives Kartenfenster (ähnlich figure-upload-zone, vertikal dehnbar)
    const viewportWrap = document.createElement("div");
    viewportWrap.className = "map-widget-frame";

    const viewport = document.createElement("div");
    viewport.className = "map-widget-viewport";
    viewport.style.height = cfg.viewport_height + "px";

    // Floating Zoom Controls & Status Badge inside viewport
    const zoomControls = document.createElement("div");
    zoomControls.className = "map-zoom-controls";
    const zoomInBtn = document.createElement("button");
    zoomInBtn.type = "button";
    zoomInBtn.className = "map-zoom-btn";
    zoomInBtn.textContent = "+";
    zoomInBtn.title = "Hineinzoomen";
    const zoomOutBtn = document.createElement("button");
    zoomOutBtn.type = "button";
    zoomOutBtn.className = "map-zoom-btn";
    zoomOutBtn.textContent = "−";
    zoomOutBtn.title = "Herauszoomen";
    const zoomResetBtn = document.createElement("button");
    zoomResetBtn.type = "button";
    zoomResetBtn.className = "map-zoom-btn map-zoom-reset";
    zoomResetBtn.textContent = "⟲";
    zoomResetBtn.title = "Auf Europa/Schweiz zurücksetzen";
    zoomControls.appendChild(zoomInBtn);
    zoomControls.appendChild(zoomOutBtn);
    zoomControls.appendChild(zoomResetBtn);
    viewport.appendChild(zoomControls);

    const DEFAULT_HINT_TEXT = "Ziehen: Verschieben • Mausrad: Zoom • Klick auf Land: 1× Hervorheben, 2× Ausschneiden, 3× Normal";
    const ORTHO_HINT_TEXT = "Ziehen: Globus drehen • Mausrad: Zoom • Klick auf Land: 1× Hervorheben, 2× Ausschneiden, 3× Normal";
    function getDefaultHintText() {
      return cfg.projection === "orthographic" ? ORTHO_HINT_TEXT : DEFAULT_HINT_TEXT;
    }
    const hintBadge = document.createElement("div");
    hintBadge.className = "map-hint-badge";
    hintBadge.textContent = getDefaultHintText();
    viewport.appendChild(hintBadge);

    const scaleBarEl = document.createElement("div");
    scaleBarEl.className = "map-scale-badge";
    scaleBarEl.innerHTML = '<div class="map-scale-line"></div><span class="map-scale-text"></span>';
    viewport.appendChild(scaleBarEl);

    const statusBadge = document.createElement("div");
    statusBadge.className = "map-status-badge";
    statusBadge.textContent = "Lade Offline-Kartendaten…";
    viewport.appendChild(statusBadge);

    // Vertikaler Resize-Handle unten am Kartenfenster
    const resizeHandle = document.createElement("div");
    resizeHandle.className = "map-resize-handle";
    resizeHandle.title = "Nach unten/oben ziehen, um Kartenfenster vertikal auszudehnen";
    resizeHandle.innerHTML = '<span class="map-resize-grip"></span><span class="map-resize-dim">' + cfg.viewport_height + " px</span>";

    viewportWrap.appendChild(viewport);
    viewportWrap.appendChild(resizeHandle);
    container.appendChild(viewportWrap);

    function syncViewportToPdfAspect() {
      const isFull = blk.layout === "full";
      viewportWrap.style.maxWidth = isFull ? "100%" : "460px";
      viewportWrap.style.marginLeft = isFull ? "0" : "auto";
      viewportWrap.style.marginRight = isFull ? "0" : "auto";
      const colWidthMm = isFull ? 176 : 84;
      const heightMm = Math.max(20, Math.min(100, parseInt(blk.chart_height_mm, 10) || 80));
      const vw = viewport.clientWidth || (isFull ? 640 : 460);
      const nextPx = Math.max(120, Math.min(720, Math.round(vw * (heightMm / colWidthMm))));
      viewport.style.height = nextPx + "px";
      cfg.viewport_height = nextPx;
      const dimSpan = resizeHandle.querySelector(".map-resize-dim");
      if (dimSpan) dimSpan.textContent = heightMm + " mm (" + nextPx + " px)";
    }
    requestAnimationFrame(syncViewportToPdfAspect);

    // D3 / SVG State für diesen Block
    let svgEl = null;
    let d3Svg = null;
    let mapLayer = null;
    let hillshadeEl = null;
    let zoomBehavior = null;
    let projection = null;
    let pathGen = null;
    let geoRef = null;
    let activeLod = "50m";
    let currentTransform = null;
    let exportTimer = null;
    let exportOriginArticleId = state.article ? state.article.id : "";

    function markViewPending() {
      applyViewBtn.classList.add("has-changes");
      statusBadge.textContent = "Ausschnitt geändert – noch nicht übernommen";
    }

    function clearViewPending() {
      applyViewBtn.classList.remove("has-changes");
    }
    const featureGeomCache = new WeakMap();
    const pointProjCache = new WeakMap();

    function getPalette() {
      return COLOR_PRESETS[cfg.color_preset] || COLOR_PRESETS.lukb_classic;
    }

    function getCountryDeName(feature) {
      const en = (feature && feature.properties && feature.properties.name) || "";
      if (!geoRef || !geoRef.labels || !geoRef.labels.countries) return en;
      return geoRef.labels.countries[en] || en;
    }

    function updateStylesAndLabels() {
      if (!mapLayer || !geoRef || !currentTransform) return;
      const d3 = window.d3;
      const pal = getPalette();
      const k = currentTransform.k || 1;
      const hiSet = new Set(cfg.highlighted_countries || []);
      const isoSet = new Set(cfg.isolated_countries || []);
      const isIsolatedMode = isoSet.size > 0;
      const landClipId = "lukb-land-clip-" + blk.id;
      const hiClipId = "lukb-hi-clip-" + blk.id;
      const isolatedFeatures = [];
      const highlightedFeatures = [];

      if (d3Svg) {
        d3Svg.style("background", isIsolatedMode ? "#FFFFFF" : pal.water);
      }
      mapLayer.select(".map-sphere")
        .style("display", isIsolatedMode ? "none" : null)
        .attr("fill", pal.water)
        .attr("stroke", pal.graticule)
        .attr("stroke-width", 0.8 / k);

      mapLayer.select(".map-graticule")
        .style("display", isIsolatedMode ? "none" : null)
        .attr("stroke", pal.graticule)
        .attr("stroke-width", 0.5 / k);

      mapLayer.selectAll("path.map-country")
        .style("display", function (d) {
          if (!isIsolatedMode) return null;
          const nameEn = (d.properties && d.properties.name) || "";
          return (isoSet.has(nameEn) || hiSet.has(nameEn)) ? null : "none";
        })
        .each(function (d) {
          const nameEn = (d.properties && d.properties.name) || "";
          if (hiSet.has(nameEn)) {
            highlightedFeatures.push(d);
          }
          if (!isIsolatedMode) return;
          if (isoSet.has(nameEn) || hiSet.has(nameEn)) {
            isolatedFeatures.push(d);
          }
        })
        .attr("fill", function (d) {
          const nameEn = (d.properties && d.properties.name) || "";
          if (hiSet.has(nameEn)) return pal.highlight;
          if (isoSet.has(nameEn)) return pal.isolatedLand || pal.landHover || pal.land;
          return pal.land;
        })
        .attr("stroke", function (d) {
          const nameEn = (d.properties && d.properties.name) || "";
          return hiSet.has(nameEn) ? pal.highlightStroke : pal.border;
        })
        .attr("stroke-width", function (d) {
          const nameEn = (d.properties && d.properties.name) || "";
          if (hiSet.has(nameEn)) return 1.25 / k;
          return (isoSet.has(nameEn) ? 1.15 : 0.95) / k;
        });

      // ClipPath für Hillshade, Relief, Seen & Flüsse im Ausschnitt-Modus auf isolierte Länder begrenzen
      const clipEl = mapLayer.select("#" + landClipId);
      if (!clipEl.empty() && pathGen) {
        const clipPaths = isIsolatedMode
          ? isolatedFeatures
          : (geoRef.land50m ? [geoRef.land50m] : []);
        const cpSel = clipEl.selectAll("path").data(clipPaths);
        cpSel.exit().remove();
        cpSel.enter().append("path").merge(cpSel).attr("d", pathGen);
      }

      // ClipPath für hervorgehobene Länder (weisse Labels inkl. Wortwechsel an Ländergrenzen)
      const hiClipEl = mapLayer.select("#" + hiClipId);
      if (!hiClipEl.empty() && pathGen) {
        const hiCpSel = hiClipEl.selectAll("path").data(highlightedFeatures);
        hiCpSel.exit().remove();
        hiCpSel.enter().append("path").merge(hiCpSel).attr("d", pathGen);
      }

      // Vektor-Relief (Gebirge, Hochplateaus, Wüsten, Becken)
      mapLayer.selectAll("path.map-relief")
        .style("display", cfg.show_relief ? null : "none")
        .attr("clip-path", isIsolatedMode ? "url(#" + landClipId + ")" : null)
        .attr("fill", function (d) {
          const kind = (d.properties && d.properties.kind) || "range";
          if (kind === "plateau") return pal.reliefPlateau;
          if (kind === "desert") return pal.reliefDesert;
          if (kind === "basin") return pal.reliefBasin;
          return pal.reliefRange;
        });

      // Seen & Flüsse
      mapLayer.selectAll("path.map-lake")
        .style("display", cfg.show_water_features ? null : "none")
        .attr("clip-path", isIsolatedMode ? "url(#" + landClipId + ")" : null)
        .attr("fill", isIsolatedMode ? "#FFFFFF" : pal.water)
        .attr("stroke", pal.border)
        .attr("stroke-width", 0.4 / k);

      mapLayer.selectAll("path.map-river")
        .style("display", cfg.show_water_features ? null : "none")
        .attr("clip-path", isIsolatedMode ? "url(#" + landClipId + ")" : null)
        .attr("fill", "none")
        .attr("stroke", pal.river)
        .attr("stroke-linecap", "round")
        .attr("stroke-linejoin", "round")
        .attr("stroke-width", function (d) {
          const sr = (d.properties && d.properties.scalerank) || 5;
          const base = sr <= 2 ? 1.15 : (sr <= 4 ? 0.85 : 0.6);
          return base / k;
        })
        .attr("opacity", function (d) {
          const sr = (d.properties && d.properties.scalerank) || 5;
          if (sr > 4 && k < 2.5) return 0;
          return 0.78;
        });

      updateScaleBarUi();

      // Länder-Labels: Konstante visuelle Schriftgrösse über alle Zoomstufen + 2D-Kollisionsvermeidung
      const countryFontSize = 19.0 / k;
      const oceanFontSize = 21.0 / k;
      const cityFontSize = 17.0 / k;
      const dotR = 3.2 / k;
      const markerR = 4.8 / k;
      const markerFontSize = 19.0 / k;

      // Sichtbarer Viewport in Basis-SVG-Koordinaten für kontextabhängiges Label-Ranking
      const vw = (viewport && viewport.clientWidth) || BASE_W;
      const vh = (viewport && viewport.clientHeight) || cfg.viewport_height || 416;
      const sliceScale = Math.max(vw / BASE_W, vh / BASE_H);
      const offsetX = (vw - BASE_W * sliceScale) / 2;
      const offsetY = (vh - BASE_H * sliceScale) / 2;
      const svgVisX = -offsetX / sliceScale;
      const svgVisY = -offsetY / sliceScale;
      const svgVisW = vw / sliceScale;
      const svgVisH = vh / sliceScale;
      const tx = currentTransform.x || 0;
      const ty = currentTransform.y || 0;
      const visMinX = (svgVisX - tx) / k;
      const visMinY = (svgVisY - ty) / k;
      const visMaxX = (svgVisX + svgVisW - tx) / k;
      const visMaxY = (svgVisY + svgVisH - ty) / k;
      function isInViewport(px, py) {
        return isFinite(px) && isFinite(py) &&
          px >= visMinX && px <= visMaxX &&
          py >= visMinY && py <= visMaxY;
      }
      const isOrtho = cfg.projection === "orthographic";
      const orthoCenter = (isOrtho && projection)
        ? (function () { const r = projection.rotate(); return [-r[0], -r[1]]; })()
        : null;
      function isGeoVisible(lon, lat) {
        if (!isOrtho || !orthoCenter) return true;
        return d3.geoDistance([lon, lat], orthoCenter) <= (Math.PI / 2 - 0.02);
      }
      let placedInViewportCount = 0;
      const MIN_VIEWPORT_LABELS = 7;

      function isPointInIsolatedCountries(lon, lat) {
        if (!isIsolatedMode || isolatedFeatures.length === 0) return true;
        for (let i = 0; i < isolatedFeatures.length; i++) {
          if (d3.geoContains(isolatedFeatures[i], [lon, lat])) return true;
        }
        return false;
      }

      // Kollisions-Boxen im skalierten ViewBox-Raum (px)
      const placedBoxes = [];
      function overlapsAny(box) {
        for (let i = 0; i < placedBoxes.length; i++) {
          const b = placedBoxes[i];
          if (!(box[2] < b[0] || box[0] > b[2] || box[3] < b[1] || box[1] > b[3])) {
            return true;
          }
        }
        return false;
      }
      function makeCenteredBox(x, y, text, fontPx) {
        const w = Math.max(12, String(text || "").length * fontPx * 0.56 + 6);
        const h = fontPx + 4;
        return [x * k - w / 2, y * k - h * 0.75, x * k + w / 2, y * k + h * 0.25];
      }
      function makeRightBox(x, y, text, fontPx, dotRadiusPx) {
        const w = Math.max(12, String(text || "").length * fontPx * 0.56 + 6);
        const h = fontPx + 4;
        const left = x * k - dotRadiusPx - 2;
        return [left, y * k - h * 0.5, x * k + dotRadiusPx + 4 + w, y * k + h * 0.5];
      }

      // Priorität 1: Eigene Marker + Text (immer sichtbar, reservieren Platz)
      mapLayer.selectAll("circle.map-custom-marker-dot")
        .attr("r", markerR)
        .attr("fill", pal.highlight)
        .attr("stroke", "#FFFFFF")
        .attr("stroke-width", 1.6 / k);
      mapLayer.selectAll("text.map-custom-marker-label")
        .attr("dx", 7.5 / k)
        .attr("dy", 6.2 / k)
        .attr("font-size", markerFontSize + "px")
        .attr("fill", pal.cityLabel)
        .attr("stroke", "#FFFFFF")
        .attr("stroke-width", 3.8 / k)
        .attr("paint-order", "stroke");
      mapLayer.selectAll("g.map-custom-marker").each(function (d) {
        if (!d || !isGeoVisible(d.lon, d.lat)) {
          this.style.display = "none";
          return;
        }
        this.style.display = "";
        const p = pointProjCache.get(d);
        if (p && isFinite(p.x) && isFinite(p.y)) {
          placedBoxes.push(makeRightBox(p.x, p.y, d.label || "", 19.0, 4.8));
          if (isInViewport(p.x, p.y)) placedInViewportCount += 1;
        }
      });

      // Priorität 2 & 3: Länder-Labels (hervorgehobene Länder zuerst, dann nach Fläche absteigend)
      const countrySel = mapLayer.selectAll("text.map-country-label")
        .style("display", cfg.show_labels ? null : "none")
        .attr("fill", function (d) {
          const nameEn = (d.properties && d.properties.name) || "";
          return hiSet.has(nameEn) ? "#FFFFFF" : pal.countryLabel;
        })
        .attr("font-size", countryFontSize + "px");

      if (cfg.show_labels) {
        const countryNodes = [];
        countrySel.each(function (d) {
          const nameEn = (d.properties && d.properties.name) || "";
          countryNodes.push({ el: this, d: d, hi: hiSet.has(nameEn) || isoSet.has(nameEn) });
        });
        countryNodes.sort(function (a, b) {
          if (a.hi !== b.hi) return a.hi ? -1 : 1;
          const ga = featureGeomCache.get(a.d);
          const gb = featureGeomCache.get(b.d);
          return ((gb && gb.area) || 0) - ((ga && ga.area) || 0);
        });
        countryNodes.forEach(function (item) {
          const d = item.d;
          const nameEn = (d.properties && d.properties.name) || "";
          if (isIsolatedMode && !isoSet.has(nameEn) && !hiSet.has(nameEn)) {
            item.el.setAttribute("opacity", "0");
            return;
          }
          const geom = featureGeomCache.get(d);
          const area = (geom && geom.area) || 0;
          const centroid = geom && geom.centroid;
          if (area * k * k < 180 || !centroid || !isInViewport(centroid[0], centroid[1])) {
            item.el.setAttribute("opacity", "0");
            return;
          }
          const box = makeCenteredBox(centroid[0], centroid[1], getCountryDeName(d), 19.0);
          if (overlapsAny(box)) {
            item.el.setAttribute("opacity", "0");
          } else {
            placedBoxes.push(box);
            placedInViewportCount += 1;
            item.el.setAttribute("opacity", "1");
          }
        });
      }

      // Priorität 4: Inseln & geografische Regionen im aktuellen Ausschnitt
      const regionFontSize = 17.5 / k;
      const placedRegions = [];
      if (cfg.show_region_labels) {
        const regionSource = (geoRef.places && geoRef.places.regions) || [];
        for (let i = 0; i < regionSource.length && placedRegions.length < 6; i++) {
          const r = regionSource[i];
          if (!isInViewport(r._px, r._py)) continue;
          if (!isGeoVisible(r.lon, r.lat)) continue;
          if (isIsolatedMode && !isPointInIsolatedCountries(r.lon, r.lat)) continue;
          if (k < 2.2 && r.scalerank > 2 && placedInViewportCount >= MIN_VIEWPORT_LABELS) continue;
          const box = makeCenteredBox(r._px, r._py, r.name, 17.5);
          if (!overlapsAny(box)) {
            placedBoxes.push(box);
            placedRegions.push(r);
            placedInViewportCount += 1;
          }
        }
      }
      const regionsLayer = mapLayer.select("g.map-regions-layer");
      if (!regionsLayer.empty()) {
        const regSel = regionsLayer.selectAll("text.map-region-label")
          .data(placedRegions, function (d) { return d.name + "_" + d.lon + "_" + d.lat; });
        regSel.exit().remove();
        regSel.enter()
          .append("text")
          .attr("class", "map-region-label")
          .attr("text-anchor", "middle")
          .attr("font-style", "italic")
          .attr("font-weight", "500")
          .attr("pointer-events", "none")
          .merge(regSel)
          .attr("x", function (d) { return d._px; })
          .attr("y", function (d) { return d._py; })
          .attr("font-size", regionFontSize + "px")
          .attr("fill", pal.countryLabel)
          .attr("opacity", "0.88")
          .text(function (d) { return d.name; });
      }

      // Priorität 5: Städte-Punkte & Labels (vorab sortiert nach Tier/Einwohner -> Single-Pass mit Early-Exit)
      const placedCities = [];
      if (cfg.show_cities) {
        const citySource = (geoRef.places && geoRef.places.cities && geoRef.places.cities.length > 0)
          ? geoRef.places.cities
          : (geoRef.labels.cities || []);
        const MAX_CITIES_IN_VIEW = 18;
        const fallbackCities = [];
        for (let i = 0; i < citySource.length; i++) {
          const c = citySource[i];
          if (!isInViewport(c._px, c._py)) continue;
          if (!isGeoVisible(c.lon, c.lat)) continue;
          if (isIsolatedMode && !isPointInIsolatedCountries(c.lon, c.lat)) continue;
          const t = c.tier || 3;
          const tierZoomOk =
            !(t === 1 && k < 1.5) &&
            !(t === 2 && k < 2.6) &&
            !(t === 3 && k < 5.5) &&
            !(t >= 4 && k < 9.0);
          if (!tierZoomOk) {
            if (placedInViewportCount + fallbackCities.length < MIN_VIEWPORT_LABELS) {
              fallbackCities.push(c);
            }
            continue;
          }
          const box = makeRightBox(c._px, c._py, c.name, 17.0, 3.2);
          if (!overlapsAny(box)) {
            placedBoxes.push(box);
            placedCities.push(c);
            placedInViewportCount += 1;
            if (placedCities.length >= MAX_CITIES_IN_VIEW) break;
          }
        }
        for (let i = 0; i < fallbackCities.length && placedInViewportCount < MIN_VIEWPORT_LABELS && placedCities.length < MAX_CITIES_IN_VIEW; i++) {
          const c = fallbackCities[i];
          const box = makeRightBox(c._px, c._py, c.name, 17.0, 3.2);
          if (!overlapsAny(box)) {
            placedBoxes.push(box);
            placedCities.push(c);
            placedInViewportCount += 1;
          }
        }
      }
      const citiesLayer = mapLayer.select("g.map-cities-layer");
      if (!citiesLayer.empty()) {
        const citySel = citiesLayer.selectAll("g.map-city")
          .data(placedCities, function (d) { return d.name + "_" + d.lon + "_" + d.lat; });
        citySel.exit().remove();
        const cityEnter = citySel.enter()
          .append("g")
          .attr("class", "map-city")
          .attr("pointer-events", "none");
        cityEnter.append("circle").attr("class", "map-city-dot");
        cityEnter.append("text")
          .attr("class", "map-city-label")
          .attr("font-weight", "400");
        const cityMerged = cityEnter.merge(citySel)
          .attr("transform", function (d) {
            return "translate(" + d._px.toFixed(2) + "," + d._py.toFixed(2) + ")";
          });
        cityMerged.select("circle.map-city-dot")
          .attr("r", dotR)
          .attr("fill", pal.cityDot);
        cityMerged.select("text.map-city-label")
          .attr("dx", 5.5 / k)
          .attr("dy", 5.6 / k)
          .attr("font-size", cityFontSize + "px")
          .attr("fill", pal.cityLabel)
          .text(function (d) { return d.name; });
      }

      // Weisser Label-Overlay geclippt auf hervorgehobene Länder (wechselt mid-word an Ländergrenzen!)
      const hiOverlay = mapLayer.select("g.map-hi-labels-overlay");
      if (!hiOverlay.empty()) {
        if (highlightedFeatures.length === 0) {
          hiOverlay.style("display", "none");
          hiOverlay.selectAll("*").remove();
        } else {
          hiOverlay.style("display", null);
          const hiRegSel = hiOverlay.selectAll("text.map-region-label-hi")
            .data(placedRegions, function (d) { return d.name + "_" + d.lon + "_" + d.lat; });
          hiRegSel.exit().remove();
          hiRegSel.enter()
            .append("text")
            .attr("class", "map-region-label-hi")
            .attr("text-anchor", "middle")
            .attr("font-style", "italic")
            .attr("font-weight", "500")
            .attr("pointer-events", "none")
            .merge(hiRegSel)
            .attr("x", function (d) { return d._px; })
            .attr("y", function (d) { return d._py; })
            .attr("font-size", regionFontSize + "px")
            .attr("fill", "#FFFFFF")
            .attr("opacity", "0.95")
            .text(function (d) { return d.name; });

          const hiCitySel = hiOverlay.selectAll("g.map-city-hi")
            .data(placedCities, function (d) { return d.name + "_" + d.lon + "_" + d.lat; });
          hiCitySel.exit().remove();
          const hiCityEnter = hiCitySel.enter()
            .append("g")
            .attr("class", "map-city-hi")
            .attr("pointer-events", "none");
          hiCityEnter.append("circle").attr("class", "map-city-dot-hi");
          hiCityEnter.append("text")
            .attr("class", "map-city-label-hi")
            .attr("font-weight", "400");
          const hiCityMerged = hiCityEnter.merge(hiCitySel)
            .attr("transform", function (d) {
              return "translate(" + d._px.toFixed(2) + "," + d._py.toFixed(2) + ")";
            });
          hiCityMerged.select("circle.map-city-dot-hi")
            .attr("r", dotR)
            .attr("fill", "#FFFFFF");
          hiCityMerged.select("text.map-city-label-hi")
            .attr("dx", 5.5 / k)
            .attr("dy", 5.6 / k)
            .attr("font-size", cityFontSize + "px")
            .attr("fill", "#FFFFFF")
            .text(function (d) { return d.name; });
        }
      }

      // Priorität 5: Ozean-/Meeres-Labels
      const oceanSel = mapLayer.selectAll("text.map-ocean-label")
        .style("display", (cfg.show_oceans && !isIsolatedMode) ? null : "none")
        .attr("fill", pal.oceanLabel)
        .attr("font-size", oceanFontSize + "px");

      if (cfg.show_oceans && !isIsolatedMode) {
        oceanSel.each(function (d) {
          const p = d ? pointProjCache.get(d) : null;
          if (!d || !isGeoVisible(d.lon, d.lat) || (d.tier === 2 && k < 1.8) || !p || !isFinite(p.x) || !isFinite(p.y)) {
            this.setAttribute("opacity", "0");
            return;
          }
          const box = makeCenteredBox(p.x, p.y, d.name, 21.0);
          if (overlapsAny(box)) {
            this.setAttribute("opacity", "0");
          } else {
            placedBoxes.push(box);
            this.setAttribute("opacity", "0.85");
          }
        });
      }
    }

    function renderIsolatedChips() {
      isolatedChipsBar.innerHTML = "";
      if (!cfg.isolated_countries || cfg.isolated_countries.length === 0) {
        isolatedChipsBar.style.display = "none";
        return;
      }
      isolatedChipsBar.style.display = "flex";
      const lbl = document.createElement("span");
      lbl.className = "map-toolbar-label";
      lbl.textContent = "Ausgeschnitten:";
      isolatedChipsBar.appendChild(lbl);

      cfg.isolated_countries.forEach(function (nameEn, idx) {
        const chip = document.createElement("span");
        chip.className = "map-marker-chip";
        const nameDe = (geoRef && geoRef.labels && geoRef.labels.countries && geoRef.labels.countries[nameEn]) || nameEn;
        const txt = document.createElement("span");
        txt.textContent = nameDe;
        const del = document.createElement("button");
        del.type = "button";
        del.className = "map-marker-chip-del";
        del.textContent = "×";
        del.title = "Land wieder normal anzeigen";
        del.addEventListener("click", function () {
          cfg.isolated_countries.splice(idx, 1);
          renderIsolatedChips();
          updateStylesAndLabels();
          scheduleExport();
          markDirty();
        });
        chip.appendChild(txt);
        chip.appendChild(del);
        isolatedChipsBar.appendChild(chip);
      });

      const resetAll = document.createElement("button");
      resetAll.type = "button";
      resetAll.className = "map-marker-chip";
      resetAll.style.cursor = "pointer";
      resetAll.textContent = "↺ Alle Länder einblenden";
      resetAll.addEventListener("click", function () {
        cfg.isolated_countries = [];
        renderIsolatedChips();
        updateStylesAndLabels();
        scheduleExport();
        markDirty();
      });
      isolatedChipsBar.appendChild(resetAll);
    }

    function renderMarkerChips() {
      markerChipsBar.innerHTML = "";
      if (!cfg.markers || cfg.markers.length === 0) {
        markerChipsBar.style.display = "none";
        return;
      }
      markerChipsBar.style.display = "flex";
      cfg.markers.forEach(function (m, idx) {
        const chip = document.createElement("span");
        chip.className = "map-marker-chip";

        const txt = document.createElement("span");
        txt.className = "map-marker-chip-text";
        txt.textContent = "📍 " + (m.label || "Marker");
        txt.title = "Klicken, um Text zu bearbeiten";
        txt.addEventListener("click", function () {
          const next = window.prompt("Marker-Text bearbeiten:", m.label || "");
          if (next !== null) {
            m.label = next.trim() || "Marker";
            renderCustomMarkers();
            renderMarkerChips();
            scheduleExport();
            markDirty();
          }
        });

        const del = document.createElement("button");
        del.type = "button";
        del.className = "map-marker-chip-del";
        del.textContent = "×";
        del.title = "Marker entfernen";
        del.addEventListener("click", function (ev) {
          ev.stopPropagation();
          cfg.markers.splice(idx, 1);
          renderCustomMarkers();
          renderMarkerChips();
          scheduleExport();
          markDirty();
        });

        chip.appendChild(txt);
        chip.appendChild(del);
        markerChipsBar.appendChild(chip);
      });
    }

    function renderCustomMarkers() {
      if (!mapLayer || !projection) return;
      mapLayer.selectAll("g.map-custom-marker").remove();
      const markerGroups = mapLayer.selectAll("g.map-custom-marker")
        .data(cfg.markers || [])
        .enter()
        .append("g")
        .attr("class", "map-custom-marker")
        .attr("transform", function (d) {
          const p = projection([d.lon, d.lat]);
          if (p) {
            pointProjCache.set(d, { x: p[0], y: p[1] });
            return "translate(" + p[0].toFixed(2) + "," + p[1].toFixed(2) + ")";
          }
          pointProjCache.set(d, { x: NaN, y: NaN });
          return "translate(-9999,-9999)";
        })
        .style("cursor", "pointer")
        .on("click", function (event, d) {
          event.stopPropagation();
          const next = window.prompt("Marker-Text bearbeiten (leer lassen zum Löschen):", d.label || "");
          if (next === null) return;
          const trimmed = next.trim();
          if (!trimmed) {
            const idx = cfg.markers.indexOf(d);
            if (idx >= 0) cfg.markers.splice(idx, 1);
          } else {
            d.label = trimmed;
          }
          renderCustomMarkers();
          renderMarkerChips();
          scheduleExport();
          markDirty();
        });

      markerGroups.append("circle").attr("class", "map-custom-marker-dot");
      markerGroups.append("text")
        .attr("class", "map-custom-marker-label")
        .attr("font-weight", "600")
        .text(function (d) { return d.label || ""; });

      updateStylesAndLabels();
    }

    function computeScaleBarInfo(visX, visY, visW, visH) {
      if (!projection || !currentTransform || !window.d3) return null;
      const d3 = window.d3;
      const midY = visY + visH * 0.5;
      const p1 = projection.invert(currentTransform.invert([visX + visW * 0.4, midY]));
      const p2 = projection.invert(currentTransform.invert([visX + visW * 0.6, midY]));
      if (!p1 || !p2 || !isFinite(p1[0]) || !isFinite(p2[0])) return null;
      const distKm = d3.geoDistance(p1, p2) * 6371;
      if (!isFinite(distKm) || distKm <= 0) return null;
      const pxSpan = visW * 0.2;
      const kmPerUnit = distKm / pxSpan;
      const targetUnits = visW * 0.16;
      const rawKm = targetUnits * kmPerUnit;
      const steps = [1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000];
      let bestKm = steps[0];
      for (let i = 0; i < steps.length; i++) {
        if (steps[i] <= rawKm * 1.25) bestKm = steps[i];
      }
      const barUnits = bestKm / kmPerUnit;
      return { km: bestKm, units: barUnits, label: bestKm >= 1000 ? (bestKm / 1000) + " 000 km" : bestKm + " km" };
    }

    function updateScaleBarUi() {
      if (!viewport || !scaleBarEl) return;
      const vw = viewport.clientWidth || BASE_W;
      const vh = viewport.clientHeight || cfg.viewport_height || 416;
      const sliceScale = Math.max(vw / BASE_W, vh / BASE_H);
      const offsetX = (vw - BASE_W * sliceScale) / 2;
      const offsetY = (vh - BASE_H * sliceScale) / 2;
      const visX = -offsetX / sliceScale;
      const visY = -offsetY / sliceScale;
      const visW = vw / sliceScale;
      const visH = vh / sliceScale;
      const info = computeScaleBarInfo(visX, visY, visW, visH);
      if (!info) {
        scaleBarEl.style.display = "none";
        return;
      }
      scaleBarEl.style.display = "inline-flex";
      const lineEl = scaleBarEl.querySelector(".map-scale-line");
      const txtEl = scaleBarEl.querySelector(".map-scale-text");
      if (lineEl) lineEl.style.width = Math.max(24, Math.round(info.units * sliceScale)) + "px";
      if (txtEl) txtEl.textContent = info.label;
    }

    function renderHillshadeDataUrl(visX, visY, visW, visH, targetW, targetH) {
      if (!geoRef || !geoRef.hillshade || !projection || !currentTransform || !cfg.show_relief) {
        return null;
      }
      const hs = geoRef.hillshade;
      const hsData = hs.data;
      const hsW = hs.width;
      const hsH = hs.height;
      const c = document.createElement("canvas");
      c.width = targetW;
      c.height = targetH;
      const ctx = c.getContext("2d");
      const out = ctx.createImageData(targetW, targetH);
      const outData = out.data;

      // Schatten-Farbe passend zum Farbschema
      const isBerry = cfg.color_preset === "lukb_berry_blue";
      const sr = isBerry ? 72 : 0;
      const sg = isBerry ? 12 : 34;
      const sb = isBerry ? 52 : 74;

      for (let py = 0; py < targetH; py++) {
        const vy = visY + ((py + 0.5) / targetH) * visH;
        for (let px = 0; px < targetW; px++) {
          const vx = visX + ((px + 0.5) / targetW) * visW;
          const basePt = currentTransform.invert([vx, vy]);
          const coords = projection.invert(basePt);
          if (!coords || !isFinite(coords[0]) || !isFinite(coords[1])) continue;
          const lon = coords[0];
          const lat = coords[1];
          if (lon < -180 || lon > 180 || lat < -90 || lat > 90) continue;

          const fx = ((lon + 180) / 360) * (hsW - 1);
          const fy = ((90 - lat) / 180) * (hsH - 1);
          const x0 = fx | 0;
          const y0 = fy | 0;
          const x1 = x0 + 1 < hsW ? x0 + 1 : x0;
          const y1 = y0 + 1 < hsH ? y0 + 1 : y0;
          const wx = fx - x0;
          const wy = fy - y0;

          const i00 = (y0 * hsW + x0) * 4;
          const i10 = (y0 * hsW + x1) * 4;
          const i01 = (y1 * hsW + x0) * 4;
          const i11 = (y1 * hsW + x1) * 4;
          const lum =
            (hsData[i00] * (1 - wx) + hsData[i10] * wx) * (1 - wy) +
            (hsData[i01] * (1 - wx) + hsData[i11] * wx) * wy;

          // Flaches Gelände in GRAY_HR_SR liegt bei ~165-175: nur echte Gebirgshänge (< 154) schattieren
          if (lum < 154) {
            const norm = (154 - lum) / 154;
            const alpha = Math.min(255, Math.round(Math.pow(norm, 1.1) * 340));
            const oi = (py * targetW + px) * 4;
            outData[oi] = sr;
            outData[oi + 1] = sg;
            outData[oi + 2] = sb;
            outData[oi + 3] = alpha;
          }
        }
      }
      ctx.putImageData(out, 0, 0);
      return c.toDataURL("image/png");
    }

    function updateHillshadeOverlay() {
      if (!hillshadeEl || !geoRef || !currentTransform) return;
      if (!cfg.show_relief || !geoRef.hillshade || !cfg.relief_alpha) {
        hillshadeEl.style("display", "none");
        return;
      }
      const vw = viewport.clientWidth || BASE_W;
      const vh = viewport.clientHeight || cfg.viewport_height || 416;
      const sliceScale = Math.max(vw / BASE_W, vh / BASE_H);
      const visX = -(vw - BASE_W * sliceScale) / (2 * sliceScale);
      const visY = -(vh - BASE_H * sliceScale) / (2 * sliceScale);
      const visW = vw / sliceScale;
      const visH = vh / sliceScale;

      const k = currentTransform.k || 1;
      const tx = currentTransform.x || 0;
      const ty = currentTransform.y || 0;
      const mapMinX = (visX - tx) / k;
      const mapMinY = (visY - ty) / k;
      const mapW = visW / k;
      const mapH = visH / k;

      const url = renderHillshadeDataUrl(visX, visY, visW, visH, 300, Math.max(150, Math.round(300 * (visH / visW))));
      if (!url) {
        hillshadeEl.style("display", "none");
        return;
      }
      hillshadeEl
        .style("display", null)
        .attr("x", mapMinX)
        .attr("y", mapMinY)
        .attr("width", mapW)
        .attr("height", mapH)
        .attr("opacity", cfg.relief_alpha)
        .attr("preserveAspectRatio", "none")
        .attr("href", url);
    }

    function exportCurrentSvgToAsset() {
      if (!svgEl || !svgEl.isConnected || !geoRef || !currentTransform) return;
      if (!state.article || state.article.id !== exportOriginArticleId) return;
      const vw = viewport.clientWidth || BASE_W;
      const vh = viewport.clientHeight || cfg.viewport_height || 295;
      const colWidthMm = blk.layout === "full" ? 176 : 84;
      const heightMm = Math.max(20, Math.min(100, parseInt(blk.chart_height_mm, 10) || 80));
      const outW = blk.layout === "full" ? 760 : 520;
      const outH = Math.max(120, Math.round(outW * (heightMm / colWidthMm)));
      const pal = getPalette();

      // d3Svg nutzt viewBox="0 0 BASE_W BASE_H" und preserveAspectRatio="xMidYMid slice"
      const sliceScale = Math.max(vw / BASE_W, vh / BASE_H);
      const renderedW = BASE_W * sliceScale;
      const renderedH = BASE_H * sliceScale;
      const offsetX = (vw - renderedW) / 2;
      const offsetY = (vh - renderedH) / 2;

      // Sichtbarer Bereich im BASE-Koordinatensystem [0..BASE_W, 0..BASE_H]:
      const visX = -offsetX / sliceScale;
      const visY = -offsetY / sliceScale;
      const visW = vw / sliceScale;
      const visH = vh / sliceScale;

      // ViewBox-Seitenverhältnis exakt an outW x outH anpassen, damit kein Whitespace (Letterboxing) entsteht
      const targetAspect = outH / outW;
      const curAspect = visH / visW;
      let exportVisW = visW;
      let exportVisH = visH;
      if (targetAspect > curAspect) {
        exportVisH = visW * targetAspect;
      } else {
        exportVisW = visH / targetAspect;
      }
      const centerX = visX + visW / 2;
      const centerY = visY + visH / 2;
      const exportVisX = centerX - exportVisW / 2;
      const exportVisY = centerY - exportVisH / 2;

      // In transformierte Map-Koordinaten umrechnen für Viewport-Culling beim SVG-Export
      const k = currentTransform.k || 1;
      const tx = currentTransform.x || 0;
      const ty = currentTransform.y || 0;
      const mapMinX = (exportVisX - tx) / k;
      const mapMaxX = (exportVisX + exportVisW - tx) / k;
      const mapMinY = (exportVisY - ty) / k;
      const mapMaxY = (exportVisY + exportVisH - ty) / k;

      const cloneG = mapLayer.node().cloneNode(true);
      // Zuerst Viewport-Culling auf ungekürzten Listen ausführen, damit die Indizes exakt zu features[] passen
      const activeCollection = (activeLod === "10m" && geoRef.countries10m) ? geoRef.countries10m : geoRef.countries50m;
      function cullFeatureList(selector, features) {
        if (!features) return;
        cloneG.querySelectorAll(selector).forEach(function (el, idx) {
          const f = features[idx];
          const geom = f ? featureGeomCache.get(f) : null;
          if (!geom || !geom.bounds) return;
          const b = geom.bounds;
          if (b[1][0] < mapMinX || b[0][0] > mapMaxX || b[1][1] < mapMinY || b[0][1] > mapMaxY) {
            el.remove();
          }
        });
      }
      cullFeatureList("path.map-country", activeCollection.features);
      const activeLakes = (activeLod === "10m" && geoRef.lakes10m) ? geoRef.lakes10m : geoRef.lakes;
      const activeRivers = (activeLod === "10m" && geoRef.rivers10m) ? geoRef.rivers10m : geoRef.rivers;
      if (activeLakes) cullFeatureList("path.map-lake", activeLakes.features);
      if (activeRivers) cullFeatureList("path.map-river", activeRivers.features);

      // Danach unsichtbare Elemente (display:none oder opacity:0) entfernen
      cloneG.querySelectorAll('[style*="display: none"], [style*="display:none"]').forEach(function (el) {
        el.remove();
      });
      cloneG.querySelectorAll('[opacity="0"]').forEach(function (el) {
        el.remove();
      });

      // Hochauflösendes Alpha-Hillshade für den exakten Export-Ausschnitt rendern
      const cloneHs = cloneG.querySelector("image.map-hillshade");
      if (cloneHs) {
        if (cfg.show_relief && geoRef.hillshade && cfg.relief_alpha > 0) {
          const expW = 560;
          const expH = Math.max(240, Math.round(expW * (exportVisH / exportVisW)));
          const hsUrl = renderHillshadeDataUrl(exportVisX, exportVisY, exportVisW, exportVisH, expW, expH);
          if (hsUrl) {
            cloneHs.setAttribute("x", mapMinX.toFixed(3));
            cloneHs.setAttribute("y", mapMinY.toFixed(3));
            cloneHs.setAttribute("width", (mapMaxX - mapMinX).toFixed(3));
            cloneHs.setAttribute("height", (mapMaxY - mapMinY).toFixed(3));
            cloneHs.setAttribute("opacity", String(cfg.relief_alpha));
            cloneHs.setAttribute("preserveAspectRatio", "none");
            cloneHs.setAttribute("href", hsUrl);
            cloneHs.removeAttribute("style");
          } else {
            cloneHs.remove();
          }
        } else {
          cloneHs.remove();
        }
      }

      const scaleInfo = computeScaleBarInfo(exportVisX, exportVisY, exportVisW, exportVisH);
      let scaleBarSvg = "";
      if (scaleInfo) {
        const sbPadX = exportVisW * 0.025;
        const sbPadY = exportVisH * 0.032;
        const sbX = exportVisX + sbPadX;
        const sbY = exportVisY + exportVisH - sbPadY;
        const sbTick = Math.max(2.5, exportVisH * 0.012);
        const sbStroke = Math.max(0.8, exportVisW * 0.0022);
        const sbFont = Math.max(5.5, exportVisW * 0.021);
        scaleBarSvg = [
          '  <g class="map-scale-bar">',
          '    <rect x="' + (sbX - sbPadX * 0.35).toFixed(2) + '" y="' + (sbY - sbFont - sbTick - sbPadY * 0.35).toFixed(2) + '" width="' + (scaleInfo.units + sbPadX * 0.7).toFixed(2) + '" height="' + (sbFont + sbTick + sbPadY * 0.65).toFixed(2) + '" rx="2" fill="rgba(255,255,255,0.82)"/>',
          '    <path d="M ' + sbX.toFixed(2) + " " + (sbY - sbTick).toFixed(2) + " L " + sbX.toFixed(2) + " " + sbY.toFixed(2) + " L " + (sbX + scaleInfo.units).toFixed(2) + " " + sbY.toFixed(2) + " L " + (sbX + scaleInfo.units).toFixed(2) + " " + (sbY - sbTick).toFixed(2) + '" fill="none" stroke="' + pal.cityLabel + '" stroke-width="' + sbStroke.toFixed(2) + '"/>',
          '    <text x="' + (sbX + scaleInfo.units * 0.5).toFixed(2) + '" y="' + (sbY - sbTick * 1.4).toFixed(2) + '" text-anchor="middle" font-size="' + sbFont.toFixed(2) + '" font-weight="500" fill="' + pal.cityLabel + '">' + scaleInfo.label + "</text>",
          "  </g>",
        ].join("\n");
      }

      const serializer = new XMLSerializer();
      const innerMarkup = serializer.serializeToString(cloneG);

      const isIsolatedExport = Array.isArray(cfg.isolated_countries) && cfg.isolated_countries.length > 0;
      const svgBgFill = isIsolatedExport ? "#FFFFFF" : pal.water;

      const svgDoc = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="' +
          exportVisX.toFixed(2) + " " + exportVisY.toFixed(2) + " " + exportVisW.toFixed(2) + " " + exportVisH.toFixed(2) +
          '" width="' + outW + '" height="' + outH + '" preserveAspectRatio="xMidYMid slice" font-family="Yoga Sans for LUKB, sans-serif">',
        '  <defs><clipPath id="lukb-map-clip"><rect x="' + exportVisX.toFixed(2) + '" y="' + exportVisY.toFixed(2) + '" width="' + exportVisW.toFixed(2) + '" height="' + exportVisH.toFixed(2) + '"/></clipPath></defs>',
        '  <rect x="' + exportVisX.toFixed(2) + '" y="' + exportVisY.toFixed(2) + '" width="' + exportVisW.toFixed(2) + '" height="' + exportVisH.toFixed(2) + '" fill="' + svgBgFill + '"/>',
        '  <g clip-path="url(#lukb-map-clip)">',
        "    " + innerMarkup,
        "  </g>",
        scaleBarSvg,
        "</svg>",
      ].join("\n");

      const bytes = new TextEncoder().encode(svgDoc);
      let bin = "";
      for (let i = 0; i < bytes.length; i++) {
        bin += String.fromCharCode(bytes[i]);
      }
      const b64 = btoa(bin);
      const dataUri = "data:image/svg+xml;base64," + b64;
      const newAssetId = "asset_" + Math.random().toString(36).substring(2, 12);

      state.assetCache[newAssetId] = dataUri;
      blk.asset_id = newAssetId;

      if (state.article && state.article.id) {
        E.sendShinyEvent("lukb_upload_asset", {
          asset_id: newAssetId,
          article_id: state.article.id,
          filename: "map_" + blk.id + ".svg",
          mime_type: "image/svg+xml",
          base64_data: b64,
        });
      }
      clearViewPending();
      statusBadge.textContent = "Gespeichert (" + Math.round(bytes.length / 1024) + " KB • 1:" + activeLod + ")";
      markDirty();
    }

    function scheduleExport() {
      statusBadge.textContent = "Aktualisiere Karte…";
      exportOriginArticleId = state.article ? state.article.id : "";
      if (exportTimer) clearTimeout(exportTimer);
      exportTimer = setTimeout(exportCurrentSvgToAsset, 360);
      if (!Array.isArray(state.mapExportTimers)) state.mapExportTimers = [];
      state.mapExportTimers.push(exportTimer);
    }

    function applyRegionPreset(presetKey, animate) {
      const p = REGION_PRESETS[presetKey];
      if (!p || !d3Svg || !zoomBehavior || !projection) return;
      const d3 = window.d3;
      if (cfg.projection === "orthographic") {
        cfg.rotate = [-p.lon, -p.lat];
        renderMapFeatures();
        const tOrtho = d3.zoomIdentity
          .translate(BASE_W / 2 * (1 - p.k), BASE_H / 2 * (1 - p.k))
          .scale(p.k);
        d3Svg.call(zoomBehavior.transform, tOrtho);
        return;
      }
      const pt = projection([p.lon, p.lat]);
      if (!pt) return;
      const t = d3.zoomIdentity
        .translate(BASE_W / 2 - pt[0] * p.k, BASE_H / 2 - pt[1] * p.k)
        .scale(p.k);
      if (animate) {
        d3Svg.transition().duration(350).call(zoomBehavior.transform, t);
      } else {
        d3Svg.call(zoomBehavior.transform, t);
      }
    }

    function getProjectionCacheKey() {
      if (cfg.projection === "orthographic") {
        return "ortho_" + cfg.rotate[0].toFixed(2) + "_" + cfg.rotate[1].toFixed(2);
      }
      return cfg.projection;
    }

    function renderMapFeatures() {
      if (!geoRef || !d3Svg) return;
      const d3 = window.d3;
      projection = createProjection(cfg.projection, cfg.rotate);
      pathGen = d3.geoPath().projection(projection);
      const projKey = getProjectionCacheKey();

      mapLayer.selectAll("*").remove();

      // Ozean-Sphäre / Graticule
      mapLayer.append("path")
        .datum({ type: "Sphere" })
        .attr("class", "map-sphere")
        .attr("d", pathGen);

      mapLayer.append("path")
        .datum(d3.geoGraticule10())
        .attr("class", "map-graticule")
        .attr("fill", "none")
        .attr("d", pathGen);

      const activeCollection = (activeLod === "10m" && geoRef.countries10m) ? geoRef.countries10m : geoRef.countries50m;
      const activeFeatures = activeCollection.features;

      // Länder-Flächen
      let dragMoved = false;
      mapLayer.selectAll("path.map-country")
        .data(activeFeatures)
        .enter()
        .append("path")
        .attr("class", "map-country")
        .attr("d", pathGen)
        .style("cursor", "pointer")
        .on("mousedown", function () { dragMoved = false; })
        .on("mousemove", function () { dragMoved = true; })
        .on("click", function (event, d) {
          if (dragMoved) return;
          if (markerMode) return;
          event.stopPropagation();
          const nameEn = (d.properties && d.properties.name) || "";
          if (!nameEn) return;
          const hiIdx = cfg.highlighted_countries.indexOf(nameEn);
          const isoIdx = cfg.isolated_countries.indexOf(nameEn);
          if (hiIdx < 0 && isoIdx < 0) {
            cfg.highlighted_countries.push(nameEn);
          } else if (hiIdx >= 0) {
            cfg.highlighted_countries.splice(hiIdx, 1);
            if (isoIdx < 0) cfg.isolated_countries.push(nameEn);
          } else {
            cfg.isolated_countries.splice(isoIdx, 1);
          }
          renderIsolatedChips();
          updateStylesAndLabels();
          scheduleExport();
          markDirty();
        })
        .append("title")
        .text(function (d) { return getCountryDeName(d); });

      // Alpha-Raster-Relief (Shaded Relief über Ländern, exakt auf Landmasse geclippt, unter Seen/Flüssen/Labels)
      const landClipId = "lukb-land-clip-" + blk.id;
      const hiClipId = "lukb-hi-clip-" + blk.id;
      const defs = mapLayer.append("defs");
      if (geoRef.land50m) {
        defs.append("clipPath")
          .attr("id", landClipId)
          .append("path")
          .datum(geoRef.land50m)
          .attr("d", pathGen);
      }
      defs.append("clipPath").attr("id", hiClipId);
      hillshadeEl = mapLayer.append("image")
        .attr("class", "map-hillshade")
        .attr("clip-path", geoRef.land50m ? "url(#" + landClipId + ")" : null)
        .attr("pointer-events", "none")
        .style("display", "none");

      // Seen (10m im Detail-Zoom)
      const activeLakes = (activeLod === "10m" && geoRef.lakes10m) ? geoRef.lakes10m : geoRef.lakes;
      if (activeLakes && activeLakes.features) {
        activeLakes.features.forEach(function (f) {
          const existing = featureGeomCache.get(f);
          if (!existing || existing.proj !== projKey) {
            featureGeomCache.set(f, { bounds: pathGen.bounds(f), proj: projKey });
          }
        });
        mapLayer.selectAll("path.map-lake")
          .data(activeLakes.features)
          .enter()
          .append("path")
          .attr("class", "map-lake")
          .attr("d", pathGen)
          .attr("pointer-events", "none");
      }

      // Flüsse (10m im Detail-Zoom)
      const activeRivers = (activeLod === "10m" && geoRef.rivers10m) ? geoRef.rivers10m : geoRef.rivers;
      if (activeRivers && activeRivers.features) {
        activeRivers.features.forEach(function (f) {
          const existing = featureGeomCache.get(f);
          if (!existing || existing.proj !== projKey) {
            featureGeomCache.set(f, { bounds: pathGen.bounds(f), proj: projKey });
          }
        });
        mapLayer.selectAll("path.map-river")
          .data(activeRivers.features)
          .enter()
          .append("path")
          .attr("class", "map-river")
          .attr("d", pathGen)
          .attr("pointer-events", "none");
      }

      // Länder-Labels & Bounding-Boxes für schnelles Culling vorberechnen
      activeFeatures.forEach(function (f) {
        const existing = featureGeomCache.get(f);
        if (!existing || existing.proj !== projKey) {
          featureGeomCache.set(f, {
            area: pathGen.area(f) || 0,
            centroid: pathGen.centroid(f),
            bounds: pathGen.bounds(f),
            proj: projKey,
          });
        }
      });

      mapLayer.selectAll("text.map-country-label")
        .data(activeFeatures.filter(function (f) {
          const g = featureGeomCache.get(f);
          return g && g.centroid && isFinite(g.centroid[0]) && isFinite(g.centroid[1]);
        }))
        .enter()
        .append("text")
        .attr("class", "map-country-label")
        .attr("x", function (d) { return featureGeomCache.get(d).centroid[0]; })
        .attr("y", function (d) { return featureGeomCache.get(d).centroid[1]; })
        .attr("text-anchor", "middle")
        .attr("font-weight", "500")
        .attr("pointer-events", "none")
        .text(function (d) { return getCountryDeName(d); });

      // Ozean-/Meeres-Labels
      mapLayer.selectAll("text.map-ocean-label")
        .data(geoRef.labels.oceans || [])
        .enter()
        .append("text")
        .attr("class", "map-ocean-label")
        .attr("x", function (d) {
          const p = projection([d.lon, d.lat]);
          pointProjCache.set(d, { x: p ? p[0] : NaN, y: p ? p[1] : NaN });
          return p ? p[0] : -9999;
        })
        .attr("y", function (d) {
          const p = pointProjCache.get(d);
          return p && isFinite(p.y) ? p.y : -9999;
        })
        .attr("text-anchor", "middle")
        .attr("font-style", "italic")
        .attr("pointer-events", "none")
        .text(function (d) { return d.name; });

      // Inseln / Regionen & Städte für aktuelle Projektion vorprojizieren (DOM wird dynamisch pro Viewport befüllt)
      const regionSource = (geoRef.places && geoRef.places.regions) || [];
      regionSource.forEach(function (d) {
        if (d._proj !== projKey) {
          const p = projection([d.lon, d.lat]);
          d._px = p ? p[0] : NaN;
          d._py = p ? p[1] : NaN;
          d._proj = projKey;
        }
      });
      mapLayer.append("g").attr("class", "map-regions-layer");

      const citySource = (geoRef.places && geoRef.places.cities && geoRef.places.cities.length > 0)
        ? geoRef.places.cities
        : (geoRef.labels.cities || []);
      citySource.forEach(function (d) {
        if (d._proj !== projKey) {
          const p = projection([d.lon, d.lat]);
          d._px = p ? p[0] : NaN;
          d._py = p ? p[1] : NaN;
          d._proj = projKey;
        }
      });
      mapLayer.append("g").attr("class", "map-cities-layer");
      mapLayer.append("g")
        .attr("class", "map-hi-labels-overlay")
        .attr("clip-path", "url(#" + hiClipId + ")")
        .attr("pointer-events", "none")
        .style("display", "none");

      renderCustomMarkers();
      renderIsolatedChips();
      renderMarkerChips();
      updateHillshadeOverlay();
    }

    // D3 initialisieren sobald Geo-Daten geladen sind
    if (window.d3 && window.topojson) {
      const d3 = window.d3;
      d3Svg = d3.select(viewport)
        .insert("svg", ":first-child")
        .attr("class", "map-widget-svg")
        .attr("viewBox", "0 0 " + BASE_W + " " + BASE_H)
        .attr("preserveAspectRatio", "xMidYMid slice");
      svgEl = d3Svg.node();
      mapLayer = d3Svg.append("g").attr("class", "map-root-layer");

      function checkLodSwitch(kVal) {
        if (!geoRef) return false;
        const wantLod = kVal >= 4.0 ? "10m" : "50m";
        if (wantLod === activeLod) return false;
        if (wantLod === "10m") {
          if (geoRef.countries10m) {
            activeLod = "10m";
            renderMapFeatures();
            return true;
          }
          loadGeo10mData().then(function (c10) {
            if (c10 && geoRef) {
              geoRef.countries10m = c10;
              if ((currentTransform ? currentTransform.k : 1) >= 4.0 && activeLod !== "10m") {
                activeLod = "10m";
                renderMapFeatures();
              }
            }
          });
          return false;
        }
        activeLod = "50m";
        renderMapFeatures();
        return true;
      }

      let zoomRafId = null;
      currentTransform = d3.zoomIdentity;
      zoomBehavior = d3.zoom()
        .scaleExtent([0.85, 120])
        .filter(function (event) {
          // Im Globus-Modus: Drag dreht die Kugel (via d3.drag), Rad/Buttons zoomen
          if (cfg.projection === "orthographic" && event.type === "mousedown") {
            return false;
          }
          return !event.ctrlKey && !event.button;
        })
        .on("zoom", function (event) {
          currentTransform = event.transform;
          mapLayer.attr("transform", currentTransform.toString());
          cfg.k = currentTransform.k;
          cfg.tx = currentTransform.x;
          cfg.ty = currentTransform.y;
          checkLodSwitch(currentTransform.k);
          if (!zoomRafId) {
            zoomRafId = requestAnimationFrame(function () {
              zoomRafId = null;
              updateStylesAndLabels();
            });
          }
        })
        .on("end", function (event) {
          if (zoomRafId) {
            cancelAnimationFrame(zoomRafId);
            zoomRafId = null;
          }
          checkLodSwitch(currentTransform ? currentTransform.k : 1);
          updateStylesAndLabels();
          updateHillshadeOverlay();
          if (event.sourceEvent) {
            markViewPending();
          }
        });

      d3Svg.call(zoomBehavior);

      // Globus-Rotation per Maus-Drag im Orthographic-Modus
      let orthoDragRaf = null;
      let orthoDidDrag = false;
      function updateGlobePathsInPlace() {
        if (!mapLayer || !projection || !pathGen) return;
        const projKey = getProjectionCacheKey();
        mapLayer.select(".map-sphere").attr("d", pathGen);
        mapLayer.select(".map-graticule").attr("d", pathGen);
        mapLayer.selectAll("path.map-country").attr("d", pathGen);
        mapLayer.selectAll("path.map-relief").attr("d", pathGen);
        mapLayer.selectAll("path.map-lake").attr("d", pathGen);
        mapLayer.selectAll("path.map-river").attr("d", pathGen);
        mapLayer.selectAll("defs clipPath path").attr("d", pathGen);
        mapLayer.selectAll("path.map-country").each(function (f) {
          featureGeomCache.set(f, {
            area: pathGen.area(f) || 0,
            centroid: pathGen.centroid(f),
            bounds: pathGen.bounds(f),
            proj: projKey,
          });
        });
        mapLayer.selectAll("text.map-country-label")
          .attr("x", function (d) { const g = featureGeomCache.get(d); return g && g.centroid && isFinite(g.centroid[0]) ? g.centroid[0] : -9999; })
          .attr("y", function (d) { const g = featureGeomCache.get(d); return g && g.centroid && isFinite(g.centroid[1]) ? g.centroid[1] : -9999; });
        mapLayer.selectAll("text.map-ocean-label").each(function (d) {
          const p = projection([d.lon, d.lat]);
          pointProjCache.set(d, { x: p ? p[0] : NaN, y: p ? p[1] : NaN });
          this.setAttribute("x", p ? p[0] : -9999);
          this.setAttribute("y", p ? p[1] : -9999);
        });
        const regSrc = (geoRef && geoRef.places && geoRef.places.regions) || [];
        regSrc.forEach(function (d) {
          const p = projection([d.lon, d.lat]);
          d._px = p ? p[0] : NaN;
          d._py = p ? p[1] : NaN;
          d._proj = projKey;
        });
        const citSrc = (geoRef && geoRef.places && geoRef.places.cities && geoRef.places.cities.length > 0)
          ? geoRef.places.cities
          : ((geoRef && geoRef.labels && geoRef.labels.cities) || []);
        citSrc.forEach(function (d) {
          const p = projection([d.lon, d.lat]);
          d._px = p ? p[0] : NaN;
          d._py = p ? p[1] : NaN;
          d._proj = projKey;
        });
        mapLayer.selectAll("g.map-custom-marker").attr("transform", function (d) {
          const p = projection([d.lon, d.lat]);
          pointProjCache.set(d, p ? { x: p[0], y: p[1] } : { x: NaN, y: NaN });
          return p ? ("translate(" + p[0].toFixed(2) + "," + p[1].toFixed(2) + ")") : "translate(-9999,-9999)";
        });
        updateStylesAndLabels();
      }

      const globeDragBehavior = d3.drag()
        .filter(function (event) {
          return cfg.projection === "orthographic" && !markerMode && !event.button;
        })
        .on("start", function () {
          orthoDidDrag = false;
        })
        .on("drag", function (event) {
          if (cfg.projection !== "orthographic" || !projection) return;
          if (Math.abs(event.dx) > 0 || Math.abs(event.dy) > 0) orthoDidDrag = true;
          const kVal = currentTransform ? currentTransform.k : 1;
          const sens = 0.35 / Math.max(0.6, kVal);
          cfg.rotate[0] = cfg.rotate[0] + event.dx * sens;
          cfg.rotate[1] = Math.max(-85, Math.min(85, cfg.rotate[1] - event.dy * sens));
          projection.rotate([cfg.rotate[0], cfg.rotate[1], 0]);
          if (!orthoDragRaf) {
            orthoDragRaf = requestAnimationFrame(function () {
              orthoDragRaf = null;
              updateGlobePathsInPlace();
            });
          }
        })
        .on("end", function () {
          if (orthoDragRaf) {
            cancelAnimationFrame(orthoDragRaf);
            orthoDragRaf = null;
          }
          if (orthoDidDrag) {
            updateGlobePathsInPlace();
            updateHillshadeOverlay();
            markViewPending();
          }
        });
      d3Svg.call(globeDragBehavior);

      markerBtn.addEventListener("click", function () {
        markerMode = !markerMode;
        markerBtn.classList.toggle("active", markerMode);
        viewport.classList.toggle("marker-mode", markerMode);
        hintBadge.textContent = markerMode
          ? "Auf die Karte klicken, um einen Marker + Text zu setzen"
          : getDefaultHintText();
      });

      d3Svg.on("click", function (event) {
        if (!markerMode || !projection || !currentTransform) return;
        const pt = window.d3.pointer(event, svgEl);
        const basePt = currentTransform.invert(pt);
        const coords = projection.invert(basePt);
        if (!coords || !isFinite(coords[0]) || !isFinite(coords[1])) return;
        const label = window.prompt("Beschriftung für den Marker:", "Standort / Fokus");
        if (label !== null && label.trim() !== "") {
          cfg.markers.push({
            id: "m_" + Math.random().toString(36).substring(2, 9),
            lon: Number(coords[0].toFixed(4)),
            lat: Number(coords[1].toFixed(4)),
            label: label.trim(),
          });
          renderCustomMarkers();
          renderMarkerChips();
          scheduleExport();
          markDirty();
        }
        markerMode = false;
        markerBtn.classList.remove("active");
        viewport.classList.remove("marker-mode");
        hintBadge.textContent = getDefaultHintText();
      });

      loadGeoData()
        .then(function (geo) {
          geoRef = geo;
          renderMapFeatures();
          if (cfg.tx !== null && cfg.ty !== null) {
            const restored = d3.zoomIdentity.translate(cfg.tx, cfg.ty).scale(cfg.k || 1);
            d3Svg.call(zoomBehavior.transform, restored);
          } else {
            applyRegionPreset("europe", false);
          }
          if (!blk.asset_id) {
            scheduleExport();
          } else {
            statusBadge.textContent = "Bereit (Offline-Vektor)";
          }
        })
        .catch(function (err) {
          console.error("Map-Daten konnten nicht geladen werden:", err);
          statusBadge.textContent = "Fehler beim Laden der Kartendaten";
        });

      function onGeoExtrasReady() {
        if (!svgEl || !svgEl.isConnected) {
          window.removeEventListener("lukb_geo_extras_ready", onGeoExtrasReady);
          return;
        }
        if (geoRef) {
          renderMapFeatures();
          updateStylesAndLabels();
          if (!blk.asset_id) {
            scheduleExport();
          }
        }
      }
      window.addEventListener("lukb_geo_extras_ready", onGeoExtrasReady);
    } else {
      statusBadge.textContent = "D3 / TopoJSON nicht geladen";
    }

    // Toolbar-Events
    applyViewBtn.addEventListener("click", function () {
      if (exportTimer) {
        clearTimeout(exportTimer);
        exportTimer = null;
      }
      exportCurrentSvgToAsset();
    });

    regionSel.addEventListener("change", function () {
      if (regionSel.value) {
        applyRegionPreset(regionSel.value, true);
        markViewPending();
      }
    });

    projSel.addEventListener("change", function () {
      cfg.projection = projSel.value;
      hintBadge.textContent = getDefaultHintText();
      renderMapFeatures();
      applyRegionPreset("world", false);
      scheduleExport();
      markDirty();
    });

    colorSel.addEventListener("change", function () {
      cfg.color_preset = colorSel.value;
      updateHillshadeOverlay();
      updateStylesAndLabels();
      scheduleExport();
      markDirty();
    });

    zoomInBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (d3Svg && zoomBehavior) {
        d3Svg.transition().duration(200).call(zoomBehavior.scaleBy, 1.45);
        markViewPending();
      }
    });

    zoomOutBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (d3Svg && zoomBehavior) {
        d3Svg.transition().duration(200).call(zoomBehavior.scaleBy, 1 / 1.45);
        markViewPending();
      }
    });

    zoomResetBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      applyRegionPreset("europe", true);
      markViewPending();
    });

    // Zeile 5: Höheneinstellung (wie bei Zeitreihen-Charts) & Synchronisation mit Kartenfenster
    const MAP_HEIGHT_PRESETS = [
      { label: "50 mm", val: 50, title: "Kompakt (50 mm)" },
      { label: "65 mm", val: 65, title: "Mittel (65 mm)" },
      { label: "80 mm (Standard)", val: 80, title: "Standardhöhe (80 mm)" },
      { label: "95 mm", val: 95, title: "Gross (95 mm)" },
    ];
    let heightBar = null;
    if (typeof E.createChartHeightBar === "function") {
      heightBar = E.createChartHeightBar(blk, MAP_HEIGHT_PRESETS, function () {
        syncViewportToPdfAspect();
        scheduleExport();
        markDirty();
      });
      const lblEl = heightBar.querySelector("label.field-label");
      if (lblEl) lblEl.textContent = "Kartenhöhe (PDF & Web):";
      container.appendChild(heightBar);
    }

    // Vertikale Ausdehnung des Kartenfensters per Drag-Handle
    resizeHandle.addEventListener("mousedown", function (e) {
      e.preventDefault();
      e.stopPropagation();
      const startY = e.clientY;
      const startH = viewport.clientHeight || cfg.viewport_height;
      const dimSpan = resizeHandle.querySelector(".map-resize-dim");
      const colWidthMm = blk.layout === "full" ? 176 : 84;
      const vw = viewport.clientWidth || (blk.layout === "full" ? 640 : 460);
      document.body.style.cursor = "ns-resize";

      function onMove(ev) {
        const nextH = Math.max(120, Math.min(720, Math.round(startH + (ev.clientY - startY))));
        viewport.style.height = nextH + "px";
        cfg.viewport_height = nextH;
        const approxMm = Math.max(20, Math.min(100, Math.round(((nextH / vw) * colWidthMm) / 2) * 2));
        blk.chart_height_mm = approxMm;
        if (dimSpan) dimSpan.textContent = approxMm + " mm (" + nextH + " px)";
        if (heightBar) {
          const numInp = heightBar.querySelector('input[type="number"]');
          if (numInp) numInp.value = approxMm;
          heightBar.querySelectorAll("button").forEach(function (btn) {
            btn.classList.toggle("active", parseInt(btn.textContent, 10) === approxMm);
          });
        }
      }

      function onUp() {
        document.body.style.cursor = "";
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
        syncViewportToPdfAspect();
        scheduleExport();
        markDirty();
      }

      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });

    const srcWrap = document.createElement("div");
    const srcLbl = document.createElement("label");
    srcLbl.className = "field-label";
    srcLbl.textContent = "Quellenangabe / Fussnote unter der Karte";
    const srcInp = document.createElement("input");
    srcInp.type = "text";
    srcInp.className = "cms-input";
    srcInp.placeholder = "Quelle: Luzerner Kantonalbank, Natural Earth";
    srcInp.value = blk.source || "";
    srcInp.addEventListener("input", function () {
      blk.source = srcInp.value;
      markDirty();
    });
    srcWrap.appendChild(srcLbl);
    srcWrap.appendChild(srcInp);
    container.appendChild(srcWrap);
  }

  Object.assign(E, {
    buildMapBlockBody: buildMapBlockBody,
  });
})();
