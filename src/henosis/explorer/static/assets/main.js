// henosis explorer — vanilla JS, no build step. Talks to /v1/... and
// /health only; every render is driven generically by whatever fields
// the API response has (no hardcoded EntityType names or properties).

const state = {
  types: [],           // [{name, extends, abstract, description}]
  typeDetails: {},      // name -> full get_type() response (cached)
  selectedType: null,
  graphBuilt: false,
};

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

async function fetchJSON(url, options) {
  const start = performance.now();
  const res = await fetch(url, options);
  const ms = Math.round(performance.now() - start);
  let data;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return { ok: res.ok, status: res.status, data, ms };
}

// ---- top nav ----

function showTab(name) {
  document.querySelectorAll("#nav-tabs .tbtn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === name);
  });
  document.querySelectorAll(".tab-view").forEach((v) => v.classList.remove("active"));
  document.getElementById("tab-" + name).classList.add("active");
}

document.querySelectorAll("#nav-tabs .tbtn").forEach((btn) => {
  btn.addEventListener("click", () => showTab(btn.dataset.tab));
});

async function initHealth() {
  try {
    const { ok } = await fetchJSON("/health");
    document.getElementById("health-dot").classList.toggle("up", ok);
  } catch {
    document.getElementById("health-dot").classList.remove("up");
  }
}

// ---- ontology: type list ----

async function initTypes() {
  const { data } = await fetchJSON("/v1/types");
  state.types = (data && data.types) || [];
  document.getElementById("type-count").textContent = `${state.types.length} types`;

  const list = document.getElementById("ent-list");
  list.innerHTML = state.types
    .map((t) => `<div class="ent-row" data-type="${escapeHtml(t.name)}">${escapeHtml(t.name)}</div>`)
    .join("");
  list.querySelectorAll(".ent-row").forEach((el) => {
    el.addEventListener("click", () => selectType(el.dataset.type));
  });

  // The Query tab's type dropdowns are rendered from state.types on demand
  // (see renderQueryFields); refresh it now that types are loaded.
  initQuery();

  if (state.types.length > 0) selectType(state.types[0].name);
}

async function getTypeDetail(name) {
  if (!state.typeDetails[name]) {
    const { data } = await fetchJSON(`/v1/types/${encodeURIComponent(name)}`);
    state.typeDetails[name] = data;
  }
  return state.typeDetails[name];
}

async function selectType(name) {
  state.selectedType = name;
  document.querySelectorAll("#ent-list .ent-row").forEach((el) => {
    el.classList.toggle("active", el.dataset.type === name);
  });
  // Keep the graph in step even while it is hidden, so switching to it shows
  // the selected type already highlighted rather than a neutral graph.
  if (highlightGraphType) highlightGraphType(name);
  const detail = await getTypeDetail(name);
  renderDetail(detail);
}

// `described` is decided once per EntityType, not per section: identity, state
// and observations sit under one another, so they must have the same columns
// or they read as a ragged staircase.
function propTable(props, described) {
  if (!props || props.length === 0) return '<p class="empty-note">none</p>';
  const rows = props
    .map(
      (p) => `<tr>
        <td class="mono">${escapeHtml(p.name)}</td>
        <td class="muted">${escapeHtml(p.value_type)}</td>
        <td class="muted">${p.unit ? escapeHtml(p.unit) : "—"}</td>
        <td class="muted">${p.enum_values ? escapeHtml(p.enum_values.join(" · ")) : "—"}</td>
        ${described ? `<td class="prop-desc">${p.description ? escapeHtml(p.description) : "—"}</td>` : ""}
        <td>${p.derived ? '<span class="badge">derived</span>' : ""}</td>
      </tr>`
    )
    .join("");
  return `<table class="prop-table prop-cols${described ? " has-desc" : ""}">
    <thead><tr><th>property</th><th>type</th><th>unit</th><th>values</th>${described ? "<th>description</th>" : ""}<th></th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function relTable(rels) {
  if (!rels || rels.length === 0) return '<p class="empty-note">none</p>';
  const rows = rels
    .map(
      (r) => `<tr>
        <td class="mono">${escapeHtml(r.name)}</td>
        <td class="mono">${escapeHtml(r.target_type)}</td>
        <td class="muted">${escapeHtml(r.cardinality)}</td>
        <td class="muted">${r.temporal ? "temporal" : "—"}</td>
      </tr>`
    )
    .join("");
  return `<table class="prop-table">
    <thead><tr><th>name</th><th>target</th><th>cardinality</th><th></th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

function renderDetail(d) {
  const el = document.getElementById("ent-detail");
  if (!d || d.error) {
    el.innerHTML = `<p class="empty-note">${escapeHtml((d && d.message) || "not found")}</p>`;
    return;
  }
  let html = `<div class="detail-header">
    <h2>${escapeHtml(d.name)}</h2>
    ${d.extends ? `<span class="pill">extends ${escapeHtml(d.extends)}</span>` : ""}
    ${d.abstract ? '<span class="pill">abstract</span>' : ""}
    ${d.has_data_source ? '<span class="pill blue">has data source</span>' : '<span class="pill">schema only</span>'}
  </div>`;
  if (d.description) html += `<p class="detail-desc">${escapeHtml(d.description)}</p>`;

  // One decision for every section of this type — see propTable.
  const described = [d.identity, d.state, d.observations].some((list) =>
    (list || []).some((p) => p.description)
  );
  html += `<div class="section-label">Identity</div>${propTable(d.identity, described)}`;
  html += `<div class="section-label">State</div>${propTable(d.state, described)}`;
  if (d.observations && d.observations.length > 0) {
    html += `<div class="section-label">Observations</div>${propTable(d.observations, described)}`;
  }
  html += `<div class="section-label">Relationships</div>${relTable(d.relationships)}`;

  if (d.spatial) {
    html += `<div class="section-label">Spatial</div><div class="raw-json">${escapeHtml(JSON.stringify(d.spatial, null, 2))}</div>`;
  }
  if (d.lifecycle) {
    html += `<div class="section-label">Lifecycle</div><div class="raw-json">${escapeHtml(JSON.stringify(d.lifecycle, null, 2))}</div>`;
  }
  if (d.documents && d.documents.length > 0) {
    html += `<div class="section-label">Documents</div><div class="raw-json">${escapeHtml(JSON.stringify(d.documents, null, 2))}</div>`;
  }
  el.innerHTML = html;
}

// ---- ontology: detail/graph sub-nav ----

document.querySelectorAll("#ent-subnav .tbtn").forEach((btn) => {
  btn.addEventListener("click", async () => {
    document.querySelectorAll("#ent-subnav .tbtn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const isGraph = btn.dataset.subview === "graph";
    document.getElementById("ent-detail").style.display = isGraph ? "none" : "block";
    document.getElementById("ent-graph").style.display = isGraph ? "block" : "none";
    if (isGraph && !state.graphBuilt) {
      state.graphBuilt = true;
      await buildTypeGraph();
    }
  });
});

// ---- ontology: type-relationship graph (schema only, no instance data) ----

async function buildTypeGraph() {
  await Promise.all(state.types.map((t) => getTypeDetail(t.name)));

  const nodes = state.types.map((t) => ({ id: t.name, abstract: t.abstract }));
  const nodeIds = new Set(nodes.map((n) => n.id));
  const links = [];
  for (const t of state.types) {
    const detail = state.typeDetails[t.name];
    for (const r of (detail && detail.relationships) || []) {
      if (nodeIds.has(r.target_type)) {
        links.push({ source: t.name, target: r.target_type, label: r.name, cardinality: r.cardinality });
      }
    }
  }
  renderGraph(nodes, links);
  if (state.selectedType) highlightGraphType(state.selectedType);
}

// Graph palette — read from the `--g-*` CSS tokens (main.css) so the D3
// canvas tracks the same design tokens as the rest of the explorer. These
// are literal colors in CSS precisely so getComputedStyle resolves them.
const rootStyle = getComputedStyle(document.documentElement);
const gv = (name) => rootStyle.getPropertyValue(name).trim();
const GRAPH = {
  node: gv("--g-node"),
  nodeAbstract: gv("--g-node-abstract"),
  border: gv("--g-border"),
  text: gv("--g-text"),
  edge: gv("--g-edge"),
  edgeLabel: gv("--g-edge-label"),
  arrow: gv("--g-arrow"),
  accent: gv("--g-accent"),
  selectedFill: gv("--g-selected-fill"),
};

// Set by renderGraph: highlights a node by EntityType name, or null before the
// graph has been built (the Graph sub-view is rendered lazily, on first open).
let highlightGraphType = null;

function renderGraph(nodes, links) {
  const canvas = document.getElementById("graph-canvas");
  canvas.innerHTML = "";
  const W = canvas.clientWidth || 800;
  const H = canvas.clientHeight || 560;

  const NW = (n) => Math.max(80, n.id.length * 7.5 + 30);
  const NH = 36;
  const nodeData = nodes.map((n) => ({ ...n, w: NW(n) }));
  const linkData = links.map((l) => ({ ...l }));

  const svg = d3.select(canvas).append("svg").attr("width", W).attr("height", H);
  const defs = svg.append("defs");
  defs.append("marker")
    .attr("id", "arrow").attr("viewBox", "0 -4 8 8")
    .attr("refX", 8).attr("refY", 0).attr("markerWidth", 5).attr("markerHeight", 5)
    .attr("orient", "auto")
    .append("path").attr("d", "M0,-4L8,0L0,4").attr("fill", GRAPH.arrow);

  const container = svg.append("g");
  const zoom = d3.zoom().scaleExtent([0.25, 4]).on("zoom", (e) => container.attr("transform", e.transform));
  svg.call(zoom);
  svg.on("dblclick.zoom", () => svg.transition().duration(400).call(zoom.transform, d3.zoomIdentity));

  const sim = d3.forceSimulation(nodeData)
    .force("link", d3.forceLink(linkData).id((d) => d.id).distance(160).strength(0.5))
    .force("charge", d3.forceManyBody().strength(-600))
    .force("center", d3.forceCenter(W / 2, H / 2))
    .force("collide", d3.forceCollide((d) => d.w / 2 + 20));

  const edgeG = container.append("g");
  const edgePath = edgeG.selectAll("path").data(linkData).enter().append("path")
    .attr("fill", "none").attr("stroke", GRAPH.edge).attr("stroke-width", 1.5).attr("marker-end", "url(#arrow)");
  const edgeLabel = edgeG.selectAll("text").data(linkData).enter().append("text")
    .attr("text-anchor", "middle").attr("font-family", "var(--font-mono), monospace").attr("font-size", 9).attr("fill", GRAPH.edgeLabel)
    .text((d) => d.label);

  const nodeG = container.append("g");
  const nodeEl = nodeG.selectAll("g").data(nodeData).enter().append("g")
    .attr("cursor", "pointer")
    .call(d3.drag()
      .on("start", (ev, d) => { if (!ev.active) sim.alphaTarget(0.3).restart(); d.fx = d.x; d.fy = d.y; })
      .on("drag", (ev, d) => { d.fx = ev.x; d.fy = ev.y; })
      .on("end", (ev, d) => { if (!ev.active) sim.alphaTarget(0); d.fx = null; d.fy = null; }))
    .on("click", (ev, d) => selectType(d.id));

  const nodeRect = nodeEl.append("rect")
    .attr("width", (d) => d.w).attr("height", NH)
    .attr("x", (d) => -d.w / 2).attr("y", -NH / 2).attr("rx", 7)
    .attr("fill", (d) => (d.abstract ? GRAPH.nodeAbstract : GRAPH.node))
    .attr("stroke", GRAPH.border);

  nodeEl.append("text").attr("text-anchor", "middle").attr("y", 4)
    .attr("font-size", 11).attr("fill", GRAPH.text).text((d) => d.id);

  function rectEdge(x1, y1, x2, y2, hw, hh) {
    const dx = x2 - x1, dy = y2 - y1, d = Math.sqrt(dx * dx + dy * dy) || 1;
    const ux = dx / d, uy = dy / d;
    const tx = Math.abs(ux) > 1e-3 ? hw / Math.abs(ux) : Infinity;
    const ty = Math.abs(uy) > 1e-3 ? hh / Math.abs(uy) : Infinity;
    const t = Math.min(tx, ty);
    return { x: x1 + ux * t, y: y1 + uy * t };
  }

  sim.on("tick", () => {
    edgePath.attr("d", (d) => {
      const s = rectEdge(d.source.x, d.source.y, d.target.x, d.target.y, d.source.w / 2 + 1, NH / 2 + 1);
      const t = rectEdge(d.target.x, d.target.y, d.source.x, d.source.y, d.target.w / 2 + 10, NH / 2 + 10);
      return `M${s.x},${s.y}L${t.x},${t.y}`;
    });
    edgeLabel.attr("transform", (d) => `translate(${(d.source.x + d.target.x) / 2},${(d.source.y + d.target.y) / 2})`);
    nodeEl.attr("transform", (d) => `translate(${d.x},${d.y})`);
  });

  // Selecting a type on the left is the same gesture as clicking its node, so
  // it runs the same highlight — including the relationship panel.
  highlightGraphType = (typeName) => {
    const node = nodeData.find((n) => n.id === typeName);
    if (node) highlightNode(node, linkData, nodeRect);
  };
}

function highlightNode(d, linkData, nodeRect) {
  const connLinks = linkData.filter((l) => l.source.id === d.id || l.target.id === d.id);
  // The node alone carries the selection; edges keep their resting style so the
  // graph's shape stays readable rather than repainting on every selection.
  nodeRect
    .attr("fill", (n) => (n.id === d.id ? GRAPH.selectedFill : n.abstract ? GRAPH.nodeAbstract : GRAPH.node))
    .attr("stroke", (n) => (n.id === d.id ? GRAPH.accent : GRAPH.border))
    .attr("stroke-width", (n) => (n.id === d.id ? 2 : 1));

  const info = document.getElementById("graph-info");
  info.classList.add("visible");
  document.getElementById("graph-info-name").textContent = d.id;
  document.getElementById("graph-info-rels").innerHTML = connLinks
    .map((l) => {
      const out = l.source.id === d.id;
      const other = out ? l.target.id : l.source.id;
      return `<div class="graph-rel-row">
        <span class="graph-rel-arrow">${out ? "→" : "←"}</span>
        <span class="graph-rel-label">${escapeHtml(l.label)}</span>
        <span class="graph-rel-target">${escapeHtml(other)}</span>
      </div>`;
    })
    .join("");
}

// ---- query tab ----
// Data-driven REST console: every /v1 endpoint is declared once in ENDPOINTS
// with the input fields it needs (drawn from the FIELDS catalogue) and a
// build() that assembles its request. Adding an endpoint is one entry here —
// the form, URL preview, and Run all follow. Kept in lockstep with
// serving/api/routes/ (ENGINE_INTERFACE.md).

const enc = encodeURIComponent;

// Assemble a query string, dropping empty/false values. Array values become
// repeated params (e.g. ?types=Well&types=Field).
function qs(params) {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "" || v === false) continue;
    if (Array.isArray(v)) v.forEach((item) => item !== "" && sp.append(k, item));
    else sp.append(k, v);
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

// Comma-separated string -> trimmed array (or undefined when blank).
function csv(s) {
  if (!s || !s.trim()) return undefined;
  return s.split(",").map((x) => x.trim()).filter(Boolean);
}

// Observation windows are relative, never hardcoded: a project's history is
// whatever its sources hold right now, so a fixed date queries an empty window
// (and /observations requires from+to, so a blank one is a 422).
const isoDaysAgo = (days) =>
  new Date(Date.now() - days * 86400000).toISOString().slice(0, 19) + "Z";

// Field catalogue. kind: text | number | textarea | select | type (entity-type
// dropdown) | checkbox. def seeds the initial value; ph is a placeholder.
const FIELDS = {
  type: { label: "Entity type", kind: "type" },
  id: { label: "Entity ID", kind: "text", mono: true, ph: "well:moomba-12" },
  fields: { label: "Fields (comma-sep)", kind: "text", mono: true, ph: "identity.*,state.*" },
  at: { label: "As-of time (ISO, opt)", kind: "text", mono: true, ph: isoDaysAgo(30) },
  limit: { label: "Limit", kind: "number", def: "50" },
  limit200: { label: "Limit", kind: "number", def: "200" },
  offset: { label: "Offset", kind: "number", def: "0" },
  filters: { label: "Filters (JSON)", kind: "textarea", mono: true, ph: '{"state.status": "active"}' },
  facetField: { label: "Facet field", kind: "text", mono: true, ph: "state.status" },
  docName: { label: "Document name", kind: "text", mono: true, ph: "completion_report" },
  relationship: { label: "Relationship", kind: "text", mono: true, ph: "field" },
  relationshipOpt: { label: "Relationship (opt)", kind: "text", mono: true, ph: "field" },
  direction: { label: "Direction", kind: "select", options: ["outbound", "inbound"] },
  targetType: { label: "Target type (opt)", kind: "text", ph: "Field" },
  maxDepth: { label: "Max depth", kind: "number", def: "4" },
  maxNodes: { label: "Max nodes", kind: "number", def: "60" },
  maxNodesGraph: { label: "Max nodes", kind: "number", def: "2000" },
  property: { label: "Observation property", kind: "text", mono: true, ph: "gas_rate" },
  from: { label: "From (ISO time)", kind: "text", mono: true, def: isoDaysAgo(30) },
  to: { label: "To (ISO time)", kind: "text", mono: true, def: isoDaysAgo(0) },
  resolution: { label: "Resolution (opt)", kind: "text", ph: "1h" },
  aggregation: { label: "Aggregation", kind: "text", def: "mean", ph: "mean · min · max · sum" },
  q: { label: "Search text", kind: "text", ph: "moomba" },
  types: { label: "Types (comma-sep, opt)", kind: "text", ph: "Well,Field" },
  typeFilter: { label: "Type filter (opt)", kind: "text", ph: "Well" },
  ids: { label: "IDs (comma-sep, opt)", kind: "text", mono: true, ph: "well:m-12,well:m-19" },
  expr: { label: "CEL expression", kind: "textarea", mono: true, ph: "entity.type=='Well' && has_obs(entity,'gas_rate')" },
  project: { label: "Project (JSON, opt)", kind: "textarea", mono: true, ph: '{"gas_rate":"latest(entity,\'gas_rate\')"}' },
  orderBy: { label: "Order by (opt)", kind: "text", mono: true, ph: "gas_rate" },
  descending: { label: "Descending", kind: "checkbox" },
  subjectType: { label: "Subject type (opt)", kind: "text", ph: "Well" },
  action: { label: "Action name", kind: "text", mono: true, ph: "raise_work_order" },
  subject: { label: "Subject ID (opt)", kind: "text", mono: true, ph: "well:moomba-12" },
  params: { label: "Params (JSON, opt)", kind: "textarea", mono: true, ph: '{"priority":"high"}' },
};

// Endpoint registry. `v` is the collected field values. build() returns
// { method, url, body? }.
const ENDPOINTS = [
  { key: "get", group: "Entities", label: "GET entity by ID",
    desc: "Fetch one entity, optionally at a past time.",
    fields: ["type", "id", "fields", "at"],
    build: (v) => ({ method: "GET", url: `/v1/entities/${enc(v.type)}/${enc(v.id)}${qs({ fields: v.fields, at: v.at })}` }) },
  { key: "list", group: "Entities", label: "GET entity list",
    desc: "List entities of a type (paged).",
    fields: ["type", "fields", "limit", "offset"],
    build: (v) => ({ method: "GET", url: `/v1/entities/${enc(v.type)}${qs({ fields: v.fields, limit: v.limit, offset: v.offset })}` }) },
  { key: "search", group: "Entities", label: "POST entity search",
    desc: "Filter entities by field values.",
    fields: ["type", "filters", "fields", "at", "limit", "offset"],
    build: (v) => {
      const body = { filters: v.filters ? JSON.parse(v.filters) : null, limit: Number(v.limit), offset: Number(v.offset) };
      if (v.fields) body.fields = csv(v.fields);
      if (v.at) body.at = v.at;
      return { method: "POST", url: `/v1/entities/${enc(v.type)}/search`, body };
    } },
  { key: "facets", group: "Entities", label: "GET facet values",
    desc: "Distinct values + counts for a field.",
    fields: ["type", "facetField", "limit"],
    build: (v) => ({ method: "GET", url: `/v1/entities/${enc(v.type)}/facets/${enc(v.facetField)}${qs({ limit: v.limit })}` }) },
  { key: "document", group: "Entities", label: "GET document",
    desc: "Resolve a named document link for an entity.",
    fields: ["type", "id", "docName"],
    build: (v) => ({ method: "GET", url: `/v1/entities/${enc(v.type)}/${enc(v.id)}/documents/${enc(v.docName)}` }) },

  { key: "relationships", group: "Relationships & graph", label: "GET relationships",
    desc: "Related entities, one hop.",
    fields: ["type", "id", "relationshipOpt", "direction", "targetType", "fields"],
    build: (v) => ({ method: "GET", url: `/v1/entities/${enc(v.type)}/${enc(v.id)}/relationships${qs({ relationship: v.relationshipOpt, direction: v.direction, target_type: v.targetType, fields: v.fields })}` }) },
  { key: "traverse", group: "Relationships & graph", label: "GET traverse",
    desc: "Bounded multi-hop walk from an entity.",
    fields: ["type", "id", "relationship", "direction", "maxDepth", "maxNodes", "targetType"],
    build: (v) => ({ method: "GET", url: `/v1/entities/${enc(v.type)}/${enc(v.id)}/traverse${qs({ relationship: v.relationship, direction: v.direction, max_depth: v.maxDepth, max_nodes: v.maxNodes, target_type: v.targetType })}` }) },
  { key: "graph", group: "Relationships & graph", label: "GET graph",
    desc: "Instance graph slice (nodes + edges).",
    fields: ["relationshipOpt", "typeFilter", "ids", "maxNodesGraph"],
    build: (v) => ({ method: "GET", url: `/v1/graph${qs({ relationship: v.relationshipOpt, type: v.typeFilter, ids: v.ids, max_nodes: v.maxNodesGraph })}` }) },

  { key: "observations", group: "Observations", label: "GET observations",
    desc: "Time-series window for a property.",
    fields: ["type", "id", "property", "from", "to", "resolution", "aggregation"],
    build: (v) => ({ method: "GET", url: `/v1/entities/${enc(v.type)}/${enc(v.id)}/observations${qs({ property: v.property, from: v.from, to: v.to, resolution: v.resolution, aggregation: v.aggregation })}` }) },
  { key: "latest", group: "Observations", label: "GET latest observation",
    desc: "Most recent value of a property.",
    fields: ["type", "id", "property"],
    build: (v) => ({ method: "GET", url: `/v1/entities/${enc(v.type)}/${enc(v.id)}/observations/latest${qs({ property: v.property })}` }) },

  { key: "select", group: "Query", label: "GET select (CEL)",
    desc: "Filter + project a set via a CEL expression.",
    fields: ["expr", "types", "project", "orderBy", "descending", "limit200"],
    build: (v) => ({ method: "GET", url: `/v1/select${qs({ expr: v.expr, types: csv(v.types), project: v.project, order_by: v.orderBy, descending: v.descending, limit: v.limit200 })}` }) },
  { key: "fulltext", group: "Query", label: "GET full-text search",
    desc: "Fuzzy text search across entities.",
    fields: ["q", "types", "fields", "limit"],
    build: (v) => ({ method: "GET", url: `/v1/search${qs({ q: v.q, types: csv(v.types), fields: v.fields, limit: v.limit })}` }) },

  { key: "actions", group: "Actions", label: "GET list actions",
    desc: "Declared actions, optionally by subject type.",
    fields: ["subjectType"],
    build: (v) => ({ method: "GET", url: `/v1/actions${qs({ subject_type: v.subjectType })}` }) },
  { key: "action", group: "Actions", label: "GET action detail",
    desc: "One action's params + schema.",
    fields: ["action"],
    build: (v) => ({ method: "GET", url: `/v1/actions/${enc(v.action)}` }) },
  { key: "perform", group: "Actions", label: "POST perform action",
    desc: "Execute an action (routed to its source).",
    fields: ["action", "subject", "params"],
    build: (v) => {
      const body = {};
      if (v.subject) body.subject = v.subject;
      if (v.params) body.params = JSON.parse(v.params);
      return { method: "POST", url: `/v1/actions/${enc(v.action)}`, body };
    } },
];

const endpointByKey = Object.fromEntries(ENDPOINTS.map((e) => [e.key, e]));
// Persisted field values, keyed by field name, so switching endpoints keeps
// shared inputs (type, id, ...) filled in.
const qvals = {};

function currentEndpoint() {
  return endpointByKey[document.getElementById("qry-endpoint").value] || ENDPOINTS[0];
}

// Populate the endpoint dropdown, grouped by `group` via <optgroup>.
function initEndpointSelect() {
  const sel = document.getElementById("qry-endpoint");
  const groups = [];
  for (const ep of ENDPOINTS) {
    let g = groups.find((x) => x.name === ep.group);
    if (!g) groups.push((g = { name: ep.group, items: [] }));
    g.items.push(ep);
  }
  sel.innerHTML = groups
    .map(
      (g) => `<optgroup label="${escapeHtml(g.name)}">${g.items
        .map((ep) => `<option value="${ep.key}">${escapeHtml(ep.label)}</option>`)
        .join("")}</optgroup>`
    )
    .join("");
}

function renderQueryFields() {
  const ep = currentEndpoint();
  document.getElementById("qry-endpoint-desc").textContent = ep.desc || "";
  const host = document.getElementById("qry-fields");
  host.innerHTML = ep.fields
    .map((name) => {
      const f = FIELDS[name];
      // Seed the persisted value with the field's default the first time.
      if (qvals[name] === undefined) qvals[name] = f.def ?? (f.kind === "checkbox" ? false : "");
      const val = qvals[name];
      let control;
      if (f.kind === "type") {
        const opts = state.types
          .map((t) => `<option value="${escapeHtml(t.name)}"${t.name === val ? " selected" : ""}>${escapeHtml(t.name)}</option>`)
          .join("");
        control = `<select data-field="${name}">${opts}</select>`;
      } else if (f.kind === "select") {
        const opts = f.options
          .map((o) => `<option value="${o}"${o === val ? " selected" : ""}>${o}</option>`)
          .join("");
        control = `<select data-field="${name}">${opts}</select>`;
      } else if (f.kind === "checkbox") {
        control = `<label class="qcheck"><input type="checkbox" data-field="${name}"${val ? " checked" : ""} /> ${escapeHtml(f.label)}</label>`;
        return `<div class="qfield">${control}</div>`;
      } else if (f.kind === "textarea") {
        control = `<textarea data-field="${name}"${f.mono ? ' class="mono"' : ""} placeholder="${escapeHtml(f.ph || "")}">${escapeHtml(val)}</textarea>`;
      } else {
        const type = f.kind === "number" ? "number" : "text";
        control = `<input type="${type}" data-field="${name}"${f.mono ? ' class="mono"' : ""} placeholder="${escapeHtml(f.ph || "")}" value="${escapeHtml(val)}" />`;
      }
      return `<div class="qfield"><label>${escapeHtml(f.label)}</label>${control}</div>`;
    })
    .join("");

  host.querySelectorAll("[data-field]").forEach((el) => {
    const name = el.dataset.field;
    const evt = el.type === "checkbox" || el.tagName === "SELECT" ? "change" : "input";
    el.addEventListener(evt, () => {
      qvals[name] = el.type === "checkbox" ? el.checked : el.value;
      updateUrlPreview();
    });
  });
  // If the type select seeded to a real type, remember it.
  if (state.types.length && qvals.type && !state.types.some((t) => t.name === qvals.type)) {
    qvals.type = state.types[0].name;
  }
  updateUrlPreview();
}

function buildRequest() {
  const ep = currentEndpoint();
  const v = {};
  for (const name of ep.fields) {
    const raw = qvals[name];
    v[name] = typeof raw === "string" ? raw.trim() : raw;
  }
  return ep.build(v);
}

function updateUrlPreview() {
  try {
    const req = buildRequest();
    document.getElementById("url-preview").textContent = req.body
      ? `${req.method} ${req.url}\n${JSON.stringify(req.body, null, 2)}`
      : `${req.method} ${req.url}`;
  } catch {
    document.getElementById("url-preview").textContent = "(fill in the form to preview)";
  }
}

function initQuery() {
  initEndpointSelect();
  // Default the entity-type value to the first real type once loaded.
  if (state.types.length && !qvals.type) qvals.type = state.types[0].name;
  document.getElementById("qry-endpoint").addEventListener("change", renderQueryFields);
  renderQueryFields();
}

document.getElementById("run-btn").addEventListener("click", async () => {
  let req;
  try {
    req = buildRequest();
  } catch (e) {
    alert(`Invalid JSON in one of the fields: ${e.message}`);
    return;
  }
  const options = req.body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(req.body) }
    : { method: "GET" };
  const { ok, status, data, ms } = await fetchJSON(req.url, options);
  const statusEl = document.getElementById("resp-status");
  statusEl.textContent = `${status}`;
  statusEl.className = ok ? "ok" : "err";
  document.getElementById("resp-meta").textContent = `${ms} ms`;
  document.getElementById("resp-body").innerHTML = jsonWithIdLinks(data);
});

// ---- entity view: one instance, composed from three reads ----

// An id is only clickable when its type travels with it — the API validates
// `{type}` in the path against the id's prefix, so a bare id is not enough to
// build a URL. Walk a response for objects carrying both and index them.
function collectEntityRefs(node, out = new Map()) {
  if (Array.isArray(node)) {
    node.forEach((n) => collectEntityRefs(n, out));
  } else if (node && typeof node === "object") {
    const type = node.type || node.entity_type;
    if (typeof node.id === "string" && typeof type === "string") out.set(node.id, type);
    Object.values(node).forEach((v) => collectEntityRefs(v, out));
  }
  return out;
}

function idLink(type, id, label) {
  return `<a class="idlink" data-type="${escapeHtml(type)}" data-id="${escapeHtml(id)}">${escapeHtml(label ?? id)}</a>`;
}

// Pretty-printed JSON with every known entity id turned into a link. One pass
// over the text looking each quoted string up in the ref index — replacing
// per id instead would rescan the whole response once per id. An id that
// appears only as `from_id`/`to_id` still resolves, because the same response
// carries it as a node elsewhere.
function jsonWithIdLinks(data) {
  const refs = collectEntityRefs(data);
  const html = escapeHtml(JSON.stringify(data, null, 2));
  if (refs.size === 0) return html;
  // Keyed by the escaped id: that is the form present in `html`.
  const byEscaped = new Map();
  for (const [id, type] of refs) byEscaped.set(escapeHtml(id), { id, type });
  return html.replace(/&quot;([^&]*?)&quot;/g, (match, value) => {
    const ref = byEscaped.get(value);
    return ref ? `&quot;${idLink(ref.type, ref.id)}&quot;` : match;
  });
}

// One id click anywhere opens that entity.
document.addEventListener("click", (ev) => {
  const link = ev.target.closest(".idlink");
  if (!link) return;
  ev.preventDefault();
  openEntity(link.dataset.type, link.dataset.id);
});

function kvTable(obj) {
  const entries = Object.entries(obj || {});
  if (entries.length === 0) return '<p class="empty-note">none</p>';
  const rows = entries
    .map(([k, v]) => `<tr>
        <td class="mono">${escapeHtml(k)}</td>
        <td>${v === null || v === undefined ? '<span class="muted">—</span>' : escapeHtml(typeof v === "object" ? JSON.stringify(v) : v)}</td>
      </tr>`)
    .join("");
  return `<table class="prop-table"><tbody>${rows}</tbody></table>`;
}

// Latest value of every declared observation property, one call each. A
// property with no data 404s — those rows are dropped rather than shown empty.
async function latestObservations(type, id, properties) {
  const results = await Promise.all(
    properties.map(async (prop) => {
      const { ok, data } = await fetchJSON(
        `/v1/entities/${enc(type)}/${enc(id)}/observations/latest?property=${enc(prop.name)}`
      );
      return ok && data ? { name: prop.name, unit: prop.unit, ...data } : null;
    })
  );
  return results.filter(Boolean);
}

function observationTable(rows) {
  if (rows.length === 0) return '<p class="empty-note">no observation data</p>';
  const body = rows
    .map((r) => `<tr>
        <td class="mono">${escapeHtml(r.name)}</td>
        <td>${escapeHtml(r.value)}${r.unit ? ` <span class="muted">${escapeHtml(r.unit)}</span>` : ""}</td>
        <td class="muted">${escapeHtml(r.at)}</td>
      </tr>`)
    .join("");
  return `<table class="prop-table">
    <thead><tr><th>property</th><th>latest</th><th>at</th></tr></thead>
    <tbody>${body}</tbody>
  </table>`;
}

// `res` is the raw /relationships response: a failed read must read as failed,
// not as an entity with no relationships.
function relationshipTable(res) {
  if (!res.ok) {
    const detail = (res.data && res.data.detail) || {};
    return `<p class="empty-note err">${escapeHtml(detail.error || res.status)}: ${escapeHtml(detail.message || "request failed")}</p>`;
  }
  const items = res.data && res.data.items;
  if (!items || items.length === 0) return '<p class="empty-note">none</p>';
  const rows = items
    .map((it) => {
      const t = it.target || {};
      const name = (t.identity && t.identity.name) || "";
      return `<tr>
        <td class="mono">${escapeHtml(it.relationship)}</td>
        <td class="muted">${escapeHtml(t.type || "")}</td>
        <td class="mono">${t.id ? idLink(t.type, t.id) : ""}</td>
        <td>${escapeHtml(name)}</td>
      </tr>`;
    })
    .join("");
  return `<table class="prop-table">
    <thead><tr><th>relationship</th><th>type</th><th>id</th><th>name</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>`;
}

// Cross-type finder over `/v1/search` — the engine's own name/id match, so it
// reaches every page of every type rather than a fetched slice. Debounced so a
// burst of keystrokes settles into one request.
const SEARCH_LIMIT = 8;
const searchInput = document.getElementById("entity-search-input");
const searchResults = document.getElementById("entity-search-results");
let searchTimer = null;
let searchSeq = 0;

function clearSearchResults() {
  searchResults.innerHTML = "";
}

async function runEntitySearch(q) {
  const seq = ++searchSeq;
  const { ok, data } = await fetchJSON(`/v1/search?q=${enc(q)}&limit=${SEARCH_LIMIT}`);
  if (seq !== searchSeq) return; // a later keystroke already won
  const items = (ok && data && data.items) || [];
  if (items.length === 0) {
    searchResults.innerHTML = '<div class="search-note">no matches</div>';
    return;
  }
  searchResults.innerHTML = items
    .map((it) => `<div class="search-hit" data-type="${escapeHtml(it.type)}" data-id="${escapeHtml(it.id)}">
        <span>${escapeHtml((it.identity && it.identity.name) || it.id)}</span>
        <span class="hit-type">${escapeHtml(it.type)}</span>
        <span class="hit-id">${escapeHtml(it.id)}</span>
      </div>`)
    .join("");
}

searchInput.addEventListener("input", () => {
  const q = searchInput.value.trim();
  clearTimeout(searchTimer);
  if (!q) {
    searchSeq++; // discard any in-flight response
    clearSearchResults();
    return;
  }
  searchTimer = setTimeout(() => runEntitySearch(q), 250);
});

// Click a hit to open it; Enter opens the first.
searchResults.addEventListener("click", (ev) => {
  const hit = ev.target.closest(".search-hit");
  if (hit) chooseHit(hit);
});
searchInput.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") {
    clearSearchResults();
  } else if (ev.key === "Enter") {
    const first = searchResults.querySelector(".search-hit");
    if (first) chooseHit(first);
  }
});

function chooseHit(hit) {
  clearSearchResults();
  searchInput.value = "";
  openEntity(hit.dataset.type, hit.dataset.id);
}

// Common media types in the shipped examples; anything else downloads under
// the document's own name and lets the OS work the type out.
const DOC_EXTENSIONS = {
  "model/gltf-binary": "glb",
  "application/pdf": "pdf",
  "application/x-las": "las",
  "image/png": "png",
  "image/jpeg": "jpg",
  "text/csv": "csv",
  "application/json": "json",
};

// Every declared document, with a download link for the ones actually bound to
// a source — an unbound one is declared-but-not-retrievable (the API answers
// 400), so it is listed and explained rather than linked into an error.
function documentList(type, id, documents) {
  if (!documents || documents.length === 0) return '<p class="empty-note">none</p>';
  return documents
    .map((d) => {
      const ext = DOC_EXTENSIONS[d.media_type];
      const filename = ext ? `${d.name}.${ext}` : d.name;
      const url = `/v1/entities/${enc(type)}/${enc(id)}/documents/${enc(d.name)}`;
      const link = d.has_data_source
        ? `<a href="${url}" download="${escapeHtml(filename)}">${escapeHtml(d.name)}</a>`
        : `<span>${escapeHtml(d.name)}</span>`;
      const note = d.has_data_source
        ? (d.cardinality === "many" ? '<span class="doc-note">many — first match</span>' : "")
        : '<span class="doc-note">no data source</span>';
      return `<div class="doc-row">${link}
        <span class="doc-media">${escapeHtml(d.media_type)}</span>${note}</div>`;
    })
    .join("");
}

// Leaflet is a CDN script, so treat it as optional: without it (offline, or a
// blocked CDN) the caller keeps the geometry it already printed.
let miniMap = null;

function renderMiniMap(geometry) {
  const host = document.getElementById("entity-map");
  if (!host || typeof L === "undefined") return false;
  if (miniMap) miniMap.remove();
  miniMap = L.map(host, { attributionControl: false, scrollWheelZoom: false });
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 18 }).addTo(miniMap);
  // circleMarker, not the default pin: Leaflet's default icon pulls image
  // files from its own dist path, which this app does not serve.
  const layer = L.geoJSON(geometry, {
    style: { color: "#0c4a32", weight: 2, fillOpacity: 0.12 },
    pointToLayer: (_f, latlng) =>
      L.circleMarker(latlng, { radius: 6, color: "#0c4a32", fillOpacity: 0.9 }),
  }).addTo(miniMap);
  const bounds = layer.getBounds();
  if (geometry.type === "Point") miniMap.setView(bounds.getCenter(), 11);
  else miniMap.fitBounds(bounds, { padding: [12, 12] });
  return true;
}

// `spatial.geometry` arrives as a GeoJSON string from the source column.
function parseGeometry(spatial) {
  const raw = spatial && spatial.geometry;
  if (!raw) return null;
  if (typeof raw === "object") return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

async function openEntity(type, id) {
  showTab("entity");
  const view = document.getElementById("entity-view");
  view.innerHTML = `<p class="empty-note">loading ${escapeHtml(id)} …</p>`;

  const [entityRes, relsRes, typeDetail] = await Promise.all([
    // spatial.* explicitly: geometry is not in the default field set.
    fetchJSON(`/v1/entities/${enc(type)}/${enc(id)}?fields=identity.*,state.*,spatial.*`),
    fetchJSON(`/v1/entities/${enc(type)}/${enc(id)}/relationships`),
    getTypeDetail(type),
  ]);

  if (!entityRes.ok) {
    const message = (entityRes.data && entityRes.data.detail && entityRes.data.detail.message) || "not found";
    view.innerHTML = `<p class="empty-note">${escapeHtml(id)}: ${escapeHtml(message)}</p>`;
    return;
  }
  const entity = entityRes.data;
  const observations = await latestObservations(type, id, (typeDetail && typeDetail.observations) || []);

  // The header spans both columns, so the rail's first label starts level with
  // Identity rather than riding above it.
  const header = `<div class="detail-header">
    <h2>${escapeHtml((entity.identity && entity.identity.name) || entity.id)}</h2>
    <span class="pill">${escapeHtml(entity.type)}</span>
  </div>
  <p class="entity-id">${escapeHtml(entity.id)}</p>`;
  let html = `<div class="section-label">Identity</div>${kvTable(entity.identity)}`;
  html += `<div class="section-label">State</div>${kvTable(entity.state)}`;
  html += `<div class="section-label">Latest observations</div>${observationTable(observations)}`;
  html += `<div class="section-label">Relationships</div>${relationshipTable(relsRes)}`;
  // Where it is and what we know about it go in a right rail: both are narrow,
  // and keeping them out of the main column leaves the tables running full
  // width rather than being interrupted by a tall map.
  const geometry = parseGeometry(entity.spatial);
  const documents = (typeDetail && typeDetail.documents) || [];
  let rail = "";
  if (geometry) rail += `<div class="section-label">Location</div><div id="entity-map"></div>`;
  if (documents.length > 0) {
    rail += `<div class="section-label">Documents</div>${documentList(type, id, documents)}`;
  }

  view.innerHTML = `${header}
  <div class="entity-layout">
    <div class="entity-main">${html}</div>
    ${rail ? `<aside class="entity-rail">${rail}</aside>` : ""}
  </div>`;

  // After insertion: Leaflet measures the container, so it must be in the DOM.
  if (geometry && !renderMiniMap(geometry)) {
    document.getElementById("entity-map").outerHTML =
      `<div class="raw-json">${escapeHtml(JSON.stringify(geometry))}</div>`;
  }
}

// ---- sources ----

async function initSources() {
  const { data } = await fetchJSON("/v1/connections");
  const connections = (data && data.connections) || [];

  const list = document.getElementById("source-list");
  list.innerHTML = connections
    .map(
      (c) => `
    <div class="source-card" data-name="${escapeHtml(c.name)}">
      <div class="source-card-head">
        <div class="source-id">${escapeHtml(c.name)}</div>
        <div class="status-indicator">
          <span class="status-dot"></span>
          <span class="status-label">untested</span>
        </div>
      </div>
      <span class="source-type-tag">${escapeHtml(c.connection_type)}</span>
      <div class="source-message"></div>
      <button class="source-test-btn">Test</button>
    </div>`
    )
    .join("");

  list.querySelectorAll(".source-card").forEach((card) => {
    card.querySelector(".source-test-btn").addEventListener("click", () => testSource(card));
  });
}

async function testSource(card) {
  const name = card.dataset.name;
  const btn = card.querySelector(".source-test-btn");
  const dot = card.querySelector(".status-dot");
  const label = card.querySelector(".status-label");
  const message = card.querySelector(".source-message");

  btn.disabled = true;
  btn.textContent = "Testing…";
  dot.className = "status-dot";
  label.className = "status-label";
  label.textContent = "testing…";

  const { ok, data } = await fetchJSON(`/v1/connections/${encodeURIComponent(name)}/test`, {
    method: "POST",
  });
  const passed = ok && data && data.ok;
  dot.className = "status-dot " + (passed ? "green" : "red");
  label.className = "status-label " + (passed ? "green" : "red");
  label.textContent = passed ? "healthy" : "unreachable";
  message.textContent = data
    ? `${data.message} (${Math.round(data.latency_ms)} ms)`
    : "test request failed";

  btn.disabled = false;
  btn.textContent = "Retest";
}

// ---- boot ----

document.getElementById("entity-view").innerHTML =
  '<p class="empty-note">Run a query, then click any entity id in the result to open it here.</p>';

initHealth();
initTypes();
initSources();
