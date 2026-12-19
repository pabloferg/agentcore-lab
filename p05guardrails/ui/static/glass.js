// The "liquid" in liquid glass: near its rounded edge, a thick pane of glass bends the light, so
// what is behind it looks pulled and curved at the rim. CSS alone can't bend light, but Chrome
// and Edge can run an SVG filter on what is behind an element (backdrop-filter: url(#...)).
//
// For each glass pane this file builds one SVG filter, the pane's size:
// 1. A "displacement map", made of plain shapes: its red says how far to shift the background
//    sideways at each point, its green how far up or down (half-strength = no shift). In the
//    middle nothing moves. Within EDGE pixels of the rim the background is pulled in from
//    further inside, more and more towards the edge, so it looks stretched round a curve.
//    Each band is a rectangle softened with a blur that runs one way only (sideways for the
//    left and right edges, up-down for the top and bottom), so the bands don't mix.
// 2. feDisplacementMap, which moves the background by that map.
// app.css puts the filter into the pane's backdrop-filter through the --lens variable, between
// the blur and the colour boost. The filter is rebuilt whenever a pane changes size.
//
// (A picture used as the map, the usual way, works in a normal filter but Chromium ignores it
// behind an element. Shapes drawn outside the pane are clipped away there too: so everything
// below stays inside the pane.)
//
// Safari and Firefox can't run SVG filters behind an element (they would show no glass at all),
// so there this file does nothing and the panes keep the plain blur from app.css. The same if
// the computer is set to reduce transparency. Nothing here reads the chat or loads anything.
"use strict";

(function () {
  const PANES = ".top-actions > *, .composer, .card, .events, .attachment, .suggestion";
  const EDGE = 18;      // how far in from the rim the bending reaches (CSS pixels)
  const STRENGTH = 44;  // the background moves up to about half this at the very rim (pixels)
  // On small panes (the buttons at the top are 34px tall) both shrink, so the bending stays at
  // the rim instead of covering the whole button

  // Only Chromium browsers (Chrome, Edge, Brave...) have navigator.userAgentData, and only they
  // can filter the backdrop through SVG. A plain feature test is no help: Safari accepts the
  // CSS but then draws no glass at all.
  if (!navigator.userAgentData) return;
  if (matchMedia("(prefers-reduced-transparency: reduce)").matches) return;

  const SVG = "http://www.w3.org/2000/svg";
  const defs = document.createElementNS(SVG, "svg");
  defs.setAttribute("class", "lens-defs");
  defs.setAttribute("aria-hidden", "true");
  document.body.append(defs);

  function node(name, attributes, children = []) {
    const element = document.createElementNS(SVG, name);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
    element.append(...children);
    return element;
  }
  const merge = (result, inputs, all) =>
    node("feMerge", { result, ...all }, inputs.map((input) => node("feMergeNode", { in: input })));

  // The primitives for one pane, width w by height h
  function lensParts(w, h) {
    const all = { x: 0, y: 0, width: w, height: h };
    const edge = Math.min(EDGE, Math.min(w, h) * 0.3);
    const strength = STRENGTH * (edge / EDGE);
    const soft = edge / 3;     // how soft each band's inner edge is
    const inset = edge * 0.6;  // where the band is half-strength
    // One direction (sideways: channel 0 = red; up-down: channel 1 = green)
    const band = (channel) => {
      const c = (value) => (channel === 0 ? `rgb(${value},0,0)` : `rgb(0,${value},0)`);
      const [first, second] = channel === 0
        ? [{ x: 0, y: 0, width: w / 2, height: h }, { x: w / 2, y: 0, width: w / 2, height: h }]
        : [{ x: 0, y: 0, width: w, height: h / 2 }, { x: 0, y: h / 2, width: w, height: h / 2 }];
      const inner = channel === 0
        ? { x: inset, y: 0, width: Math.max(1, w - 2 * inset), height: h }
        : { x: 0, y: inset, width: w, height: Math.max(1, h - 2 * inset) };
      const k = `c${channel}`;
      return [
        node("feFlood", { "flood-color": c(128), result: `${k}base`, ...all }),            // no shift
        node("feFlood", { "flood-color": c(255), result: `${k}a`, ...first }),             // left/top half: pull from further in
        node("feFlood", { "flood-color": c(0), result: `${k}b`, ...second }),              // right/bottom half: the other way
        merge(`${k}dir`, [`${k}a`, `${k}b`], all),
        node("feFlood", { "flood-color": "#000", result: `${k}in0`, ...inner }),            // the calm middle...
        node("feGaussianBlur", { in: `${k}in0`, stdDeviation: channel === 0 ? `${soft} 0` : `0 ${soft}`, result: `${k}in`, ...all }), // ...with soft edges
        node("feComposite", { in: `${k}dir`, in2: `${k}in`, operator: "out", result: `${k}edge`, ...all }), // keep only the bands
        merge(`${k}map`, [`${k}base`, `${k}edge`], all),
      ];
    };
    return [
      ...band(0),
      ...band(1),
      node("feComposite", { in: "c0map", in2: "c1map", operator: "arithmetic", k1: 0, k2: 1, k3: 1, k4: 0, result: "map", ...all }),
      node("feDisplacementMap", { in: "SourceGraphic", in2: "map", scale: strength, xChannelSelector: "R", yChannelSelector: "G" }),
    ];
  }

  let count = 0;
  const lenses = new Map(); // pane -> { filter, size }

  function update(pane) {
    const w = Math.round(pane.offsetWidth), h = Math.round(pane.offsetHeight);
    if (!w || !h) return; // hidden for now
    let lens = lenses.get(pane);
    if (!lens) {
      // Work on colours as they are: otherwise the browser converts them first, and "half-strength
      // = no shift" would no longer be the middle, moving the whole background sideways
      lens = { filter: node("filter", { id: `lens-${++count}`, "color-interpolation-filters": "sRGB" }), size: "" };
      defs.append(lens.filter);
      lenses.set(pane, lens);
    }
    if (lens.size === `${w}x${h}`) return;
    lens.size = `${w}x${h}`;
    lens.filter.replaceChildren(...lensParts(w, h));
    pane.style.setProperty("--lens", `url(#${lens.filter.id})`);
    pane.classList.add("lensed");
  }

  // Rebuild a pane's filter when its size changes, at most once per frame
  const waiting = new Set();
  const watcher = new ResizeObserver((entries) => {
    for (const entry of entries) waiting.add(entry.target);
    requestAnimationFrame(() => { for (const pane of waiting) update(pane); waiting.clear(); });
  });
  for (const pane of document.querySelectorAll(PANES)) watcher.observe(pane);
})();
