// henosis page helpers. Paste into an inline <script>; exposes window.henosis.
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const DASH = "—";
  const GLYPHS = ["●", "▲", "■", "◆", "⬢", "★"];

  function el(tag, attrs, parent, text) {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (text != null) e.textContent = text;
    if (parent) parent.appendChild(e);
    return e;
  }

  function fmt(v, o = {}) {
    if (v == null || Number.isNaN(v)) return DASH;
    const sig = o.sig ?? 4;
    const n = Math.abs(v) >= 10 ** sig ? Math.round(v) : Number(v.toPrecision(sig));
    const s = n.toLocaleString("en-AU", { maximumFractionDigits: 6 });
    return o.unit ? s + " " + o.unit : s;
  }

  function when(iso) {
    if (!iso) return DASH;
    const d = new Date(iso), now = new Date();
    const opts = d.getFullYear() === now.getFullYear()
      ? { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hour12: false }
      : { day: "numeric", month: "short", year: "numeric" };
    return d.toLocaleString("en-AU", opts);
  }

  // Same hash as henosis-canvas status-icon.tsx, so a value keeps its shape everywhere.
  function glyph(value) {
    if (!value) return "";
    let h = 0;
    for (let i = 0; i < value.length; i++) h = (Math.imul(31, h) + value.charCodeAt(i)) | 0;
    return GLYPHS[(h >>> 0) % GLYPHS.length];
  }

  // `key` picks the glyph when the label carries more than the status value, e.g. "4 critical".
  function pill(text, tone, key) {
    const p = document.createElement("span");
    p.className = "pill tone-" + (tone || "off");
    const g = document.createElement("span");
    g.setAttribute("aria-hidden", "true");
    g.textContent = glyph(String(key ?? text));
    p.append(g, document.createTextNode(String(text)));
    return p;
  }

  function geometry(entity) {
    const g = entity && entity.spatial && entity.spatial.geometry;
    if (!g) return null;
    try { return typeof g === "string" ? JSON.parse(g) : g; } catch { return null; }
  }

  function toLatLngs(gj) {
    const flip = ([lon, lat]) => [lat, lon];
    if (!gj) return null;
    if (gj.type === "Point") return flip(gj.coordinates);
    if (gj.type === "LineString") return gj.coordinates.map(flip);
    if (gj.type === "MultiLineString" || gj.type === "Polygon") return gj.coordinates.map(l => l.map(flip));
    if (gj.type === "MultiPolygon") return gj.coordinates.map(p => p.map(l => l.map(flip)));
    return null;
  }

  function niceStep(raw) {
    const e = 10 ** Math.floor(Math.log10(raw)), f = raw / e;
    return (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * e;
  }

  function niceDomain(lo, hi) {
    const span = hi - lo || Math.abs(hi) || 1;
    lo -= span * 0.08; hi += span * 0.08;
    const step = niceStep((hi - lo) / 5);
    return [Math.floor(lo / step) * step, Math.ceil(hi / step) * step, step];
  }

  // Time chart on a true time axis; one unit per chart.
  function timeChart(svg, o) {
    const W = 880, H = o.height || 260, L = 70, R = W - 60, T = 28, B = H - 28;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.classList.add("h-svg");
    svg.replaceChildren();
    const series = o.series.map((s, i) => ({
      ...s, cls: "h-s" + ((i % 5) + 1),
      pts: s.points.filter(p => p[1] != null).map(([t, v]) => [+new Date(t), +v]),
    }));
    const ts = series.flatMap(s => s.pts.map(p => p[0]));
    if (!ts.length) { el("text", { x: W / 2, y: H / 2, "text-anchor": "middle" }, svg, "No readings in this window"); return; }
    const vs = series.flatMap(s => s.pts.map(p => p[1]));
    if (o.threshold) vs.push(o.threshold.value);
    const t0 = Math.min(...ts), t1 = Math.max(...ts);
    const [v0, v1, step] = niceDomain(Math.min(...vs), Math.max(...vs));
    const x = t => L + (R - L) * (t - t0) / ((t1 - t0) || 1);
    const y = v => B - (v - v0) / (v1 - v0) * (B - T);

    if (o.threshold) el("rect", { class: "h-band", x: L, y: T, width: R - L, height: Math.max(0, y(o.threshold.value) - T) }, svg);
    for (let v = v0; v <= v1 + step / 2; v += step) {
      el("line", { class: "h-grid", x1: L, x2: R, y1: y(v), y2: y(v) }, svg);
      el("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, svg, fmt(v));
    }
    if (o.unit) el("text", { x: L - 8, y: T - 12, "text-anchor": "end" }, svg, o.unit);
    if (o.threshold) {
      const ty = y(o.threshold.value);
      el("line", { class: "h-limit", x1: L, x2: R, y1: ty, y2: ty }, svg);
      el("text", { x: R + 6, y: ty + 4, style: "fill:var(--foreground)" }, svg, o.threshold.label || "Limit");
    }
    series.forEach(s => {
      if (!s.pts.length) return;
      const line = s.pts.map(([t, v]) => x(t) + "," + y(v)).join(" ");
      if (series.length === 1) el("polygon", { class: "h-area " + s.cls, points: `${x(s.pts[0][0])},${B} ${line} ${x(s.pts.at(-1)[0])},${B}` }, svg);
      el("polyline", { class: "h-line " + s.cls, points: line }, svg);
      const [lt, lv] = s.pts.at(-1);
      el("circle", { class: s.cls, cx: x(lt), cy: y(lv), r: 4, style: "stroke:none" }, svg);
      el("text", { x: x(lt) - 8, y: y(lv) - 10, "text-anchor": "end", style: "fill:var(--foreground)" }, svg, fmt(lv));
    });
    const days = (t1 - t0) / 864e5;
    for (let i = 0; i <= 4; i++) {
      const t = t0 + (t1 - t0) * i / 4;
      const label = new Date(t).toLocaleString("en-AU", days > 2 ? { day: "numeric", month: "short" } : { hour: "2-digit", minute: "2-digit", hour12: false });
      el("text", { x: x(t), y: H - 6, "text-anchor": i === 0 ? "start" : i === 4 ? "end" : "middle" }, svg, label);
    }
  }

  // Left-to-right flow diagram; columns follow the longest path from a source.
  function flow(svg, { nodes, edges }) {
    const col = Object.fromEntries(nodes.map(n => [n.id, 0]));
    for (let i = 0; i < nodes.length; i++)
      edges.forEach(e => { if (e.from_id in col && e.to_id in col) col[e.to_id] = Math.max(col[e.to_id], col[e.from_id] + 1); });
    const cols = [];
    nodes.forEach(n => (cols[col[n.id]] ||= []).push(n));
    const NW = 156, NH = 56, CX = 178, RY = 84;
    const rows = Math.max(...cols.map(c => c.length));
    const W = cols.length * CX + 8, H = rows * RY + 12;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.classList.add("h-svg");
    svg.replaceChildren();
    const pos = {};
    cols.forEach((c, ci) => c.forEach((n, ri) => {
      pos[n.id] = { x: 8 + ci * CX, y: 10 + (rows - c.length) * RY / 2 + ri * RY };
    }));
    const byId = Object.fromEntries(nodes.map(n => [n.id, n]));
    edges.forEach(e => {
      const a = pos[e.from_id], b = pos[e.to_id];
      if (!a || !b) return;
      const x1 = a.x + NW, y1 = a.y + NH / 2, x2 = b.x, y2 = b.y + NH / 2, mx = (x1 + x2) / 2;
      el("path", { class: "h-edge" + (byId[e.from_id].tone === "off" ? " off" : ""), d: `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}` }, svg);
    });
    nodes.forEach(n => {
      const { x, y } = pos[n.id];
      const g = el("g", { class: "h-node tone-" + (n.tone || "off") }, svg);
      el("rect", { class: "box", x, y, width: NW, height: NH, rx: 6 }, g);
      el("text", { x: x + 10, y: y + 17, style: "font-size:10px;letter-spacing:.06em" }, g, (n.kind || "").toUpperCase());
      el("text", { class: "name", x: x + 10, y: y + 33 }, g, n.name || n.id);
      if (n.sub) el("text", { class: "state", x: x + 10, y: y + 48 }, g, (n.tone ? glyph(n.state || n.sub) + " " : "") + n.sub);
    });
  }

  function glb(id) {
    const b64 = document.getElementById(id).textContent.trim();
    return Uint8Array.from(atob(b64), c => c.charCodeAt(0)).buffer;
  }

  const LIVE_COPY = {
    unavailable: "Live data is not available in this view. Showing the published snapshot.",
    server_not_connected: "Live data needs the Claude desktop app with the henosis server connected. Showing the published snapshot.",
    needs_reauth: "Reconnect henosis to see live data.",
    not_granted: "Allow henosis for this page to see live data.",
    server_unavailable: "henosis is not answering. Showing the last readings.",
  };

  // Live read through the mcp capability; resolves to an unsubscribe, or null.
  async function live(server, tool, input, onData, o = {}) {
    const report = (code, err) => o.onError && o.onError(code, (err && code === "tool_error" && err.message) || LIVE_COPY[code] || "Live data failed: " + code, err);
    const mcp = window.claude && await window.claude.use("mcp");
    if (!mcp) { report("unavailable"); return null; }
    return mcp.watchTool(server, tool, input, ev => {
      if (ev.type === "data") onData(ev.result.payload, ev.result);
      else report(ev.error.code, ev.error);
    }, o.every ? { refetchInterval: o.every } : undefined);
  }

  window.henosis = { fmt, when, glyph, pill, geometry, toLatLngs, timeChart, flow, glb, live, DASH };
})();
