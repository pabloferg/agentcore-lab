// Draws the charts the agent describes, as SVG, with no chart library.
// The agent only sends data (type, title, labels, series of [x, y] points), already checked by
// check_chart in app/agent/local_tools/charts.py. Every label is set with textContent, so text
// from the model can never become HTML or script.
"use strict";

window.drawChart = (function () {
  const SVG = "http://www.w3.org/2000/svg";
  // NEW in P4: colours the model may ask for, BY NAME only (the agent's charts.py checks the same
  // list). The page decides what each name looks like, so no colour code from the model is used.
  // Each name points at a colour defined in app.css (--c-teal and so on), so the page's look and
  // its chart colours are set in one place.
  const NAMES = ["teal", "orange", "blue", "purple", "pink", "green", "red", "amber", "gray"];
  const NAMED = Object.fromEntries(NAMES.map((name) => [name, `var(--c-${name})`]));
  const DEFAULT_ORDER = ["teal", "orange", "blue", "purple", "pink"]; // when no colour is asked for
  const colorFor = (s, i) =>
    Object.prototype.hasOwnProperty.call(NAMED, s.color) ? NAMED[s.color] : NAMED[DEFAULT_ORDER[i % DEFAULT_ORDER.length]];
  const W = 640, H = 300;
  const M = { top: 16, right: 16, bottom: 44, left: 64 };
  const DATE = /^\d{4}-\d{2}-\d{2}$/;

  function el(name, attrs = {}, text) {
    const node = document.createElementNS(SVG, name);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const fmt = (v) => Number(v).toLocaleString(undefined, { maximumSignificantDigits: 6 });
  const fmtDate = (s) => new Date(s + "T00:00:00Z").toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

  // Round axis steps (1, 2, 5 × 10^n) so tick labels look tidy
  function ticks(min, max, count = 5) {
    if (min === max) { min -= 1; max += 1; }
    const raw = (max - min) / count;
    const power = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= raw);
    const start = Math.floor(min / step) * step;
    const out = [];
    for (let v = start; v <= max + step * 0.5; v += step) out.push(Number(v.toPrecision(12)));
    return out;
  }

  function showTip(event, text) {
    const tip = document.getElementById("tooltip");
    tip.textContent = text;
    tip.hidden = false;
    tip.style.left = `${event.clientX + 12}px`;
    tip.style.top = `${event.clientY + 12}px`;
  }
  const hideTip = () => { document.getElementById("tooltip").hidden = true; };
  function tipOn(node, text) {
    node.addEventListener("mousemove", (e) => showTip(e, text));
    node.addEventListener("mouseleave", hideTip);
  }

  return function drawChart(chart) {
    const figure = document.createElement("figure");
    figure.className = "chart";
    const caption = document.createElement("figcaption");
    caption.textContent = chart.title;
    figure.append(caption);

    const series = chart.series;
    const allX = [...new Set(series.flatMap((s) => s.points.map((p) => String(p[0]))))];
    const isDates = allX.every((x) => DATE.test(x));
    if (isDates) allX.sort();
    const ys = series.flatMap((s) => s.points.map((p) => p[1]));
    const isBar = chart.type === "bar";
    let yMin = Math.min(...ys), yMax = Math.max(...ys);
    if (isBar) { yMin = Math.min(0, yMin); yMax = Math.max(0, yMax); }
    else { const pad = (yMax - yMin) * 0.08 || Math.abs(yMax) * 0.05 || 1; yMin -= pad; yMax += pad; }
    const yTicks = ticks(yMin, yMax);
    yMin = Math.min(yMin, yTicks[0]); yMax = Math.max(yMax, yTicks[yTicks.length - 1]);

    const plotW = W - M.left - M.right, plotH = H - M.top - M.bottom;
    const y = (v) => M.top + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
    // x position: by date for time series (gaps for weekends stay visible), else evenly spaced
    let x, band = plotW / allX.length;
    if (isDates && !isBar) {
      const t = allX.map((d) => Date.parse(d + "T00:00:00Z"));
      const t0 = t[0], t1 = t[t.length - 1] || t0 + 1;
      x = (d) => M.left + (t1 === t0 ? plotW / 2 : ((Date.parse(d + "T00:00:00Z") - t0) / (t1 - t0)) * plotW);
    } else {
      x = (d) => M.left + band * (allX.indexOf(String(d)) + 0.5);
    }

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": chart.title });
    // grid lines and y labels
    for (const v of yTicks) {
      svg.append(el("line", { x1: M.left, x2: W - M.right, y1: y(v), y2: y(v), class: "grid" }));
      svg.append(el("text", { x: M.left - 8, y: y(v), class: "tick", "text-anchor": "end", "dominant-baseline": "middle" }, fmt(v)));
    }
    // x labels: at most about 7, so they never overlap
    const every = Math.ceil(allX.length / 7);
    allX.forEach((d, i) => {
      if (i % every !== 0 && i !== allX.length - 1) return;
      if (i === allX.length - 1 && i % every !== 0 && allX.length > 7) return;
      const label = isDates ? fmtDate(d) : d;
      svg.append(el("text", { x: x(d), y: H - M.bottom + 18, class: "tick", "text-anchor": "middle" }, label));
    });
    if (chart.x_label) svg.append(el("text", { x: M.left + plotW / 2, y: H - 6, class: "axis-label", "text-anchor": "middle" }, chart.x_label));
    if (chart.y_label) {
      svg.append(el("text", { x: -(M.top + plotH / 2), y: 14, class: "axis-label", "text-anchor": "middle", transform: "rotate(-90)" }, chart.y_label));
    }

    series.forEach((s, i) => {
      const color = colorFor(s, i);
      if (isBar) {
        const inner = (band * 0.7) / series.length;
        for (const [px, py] of s.points) {
          const left = x(px) - (band * 0.7) / 2 + inner * i;
          const top = Math.min(y(py), y(0));
          const bar = el("rect", { x: left, y: top, width: Math.max(inner - 2, 1), height: Math.max(Math.abs(y(py) - y(0)), 1), rx: 3 });
          bar.style.fill = color;
          tipOn(bar, `${s.name} · ${px}: ${fmt(py)}`);
          svg.append(bar);
        }
      } else {
        const points = [...s.points].sort((a, b) => allX.indexOf(String(a[0])) - allX.indexOf(String(b[0])));
        const d = points.map((p, j) => `${j ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join("");
        const line = el("path", { d, fill: "none", "stroke-width": 2.5, "stroke-linejoin": "round" });
        line.style.stroke = color;
        svg.append(line);
        for (const [px, py] of points) {
          const dot = el("circle", { cx: x(px), cy: y(py), r: points.length > 60 ? 2.5 : 4, class: "dot", "stroke-width": 2 });
          dot.style.stroke = color;
          tipOn(dot, `${s.name} · ${isDates ? fmtDate(px) : px}: ${fmt(py)}`);
          svg.append(dot);
        }
      }
    });
    figure.append(svg);

    if (series.length > 1) {
      const legend = document.createElement("div");
      legend.className = "legend";
      series.forEach((s, i) => {
        const item = document.createElement("span");
        const swatch = document.createElement("i");
        swatch.style.background = colorFor(s, i);
        item.append(swatch, document.createTextNode(s.name));
        legend.append(item);
      });
      figure.append(legend);
    }
    return figure;
  };
})();
