---
name: visualize
description: Turn henosis data into a published page built around one question, with charts, maps, network diagrams and 3D models where they help, in the henosis look. Use when the user asks to show, visualise, map, chart, report on or build a page/artifact/dashboard of henosis entities, observations, networks, defects or work orders.
---

# Visualise henosis data as a page

Build each page around the question asked, not around a fixed set of widgets. The
page states the answer, then shows only the evidence that supports it.

Files in this skill's directory:

- `theme.css` — henosis tokens and base styles. Paste it into the page's `<style>`.
- `helpers.js` — formatting, status pills, time chart, flow diagram, geometry and
  live-data helpers. Paste it into an inline `<script>` before the page's own code.
- `leaflet.css` — the Leaflet rules a map needs. Paste it in only when the page has a map.

Follow the Artifact tool's page rules as well (quickstart, theme-aware tokens,
CDN allowlist). This skill adds what is specific to henosis.

## 1. Shape the page

1. **Headline that states the finding**, e.g. "Corvel to Arlen Trunkline is
   running above its pressure limit". Not a page-type label.
2. **Key numbers**: the two to five figures the finding rests on, with units.
3. **Evidence**: the visuals the question needs, nothing more (see section 2).
4. **One or two sentences of interpretation** where the data alone could mislead.
   Example: a segment reads over its limit but is isolated, so it is not the cause.
5. **A table of the entities involved**, if there are more than a few.
6. **Provenance footer**: which henosis tools supplied the data, the latest
   reading's timestamp, the last sync time, and anything that was unavailable.

## 2. Pick visuals from the schema

Call `get_type` for each type involved (in one turn) and let its shape decide:

| Schema has | Visual | Helper |
|---|---|---|
| `observations` | Time chart, one property per chart, with limits drawn on it | `henosis.timeChart` |
| `relationships` with `kind: network` | Flow diagram from `traverse` output | `henosis.flow` |
| `spatial.geometry` with geographic frame | Map | Leaflet + `henosis.geometry` |
| `documents` with `model/gltf-binary` | 3D model, defects as markers at their local coordinates | three.js |
| Event relationships (defects, work orders) | List with severity pills | `henosis.pill` |

Link visuals when several show the same entities. Selecting a well on the map
should update the 3D view and the defect list. Keep one `selected` variable and
a list of listeners.

## 3. Get the data

- Follow the henosis server's own guidance: discover with `list_types`/`get_type`,
  use one `find` with `project`/`order_by` instead of per-entity loops (names work
  as ids), `aggregate` for roll-ups, `traverse` for networks and `observations`
  for time series (one call for many entities).
- **Coordinates are not in the default projection.** Ask for them with
  `fields: ["spatial.*"]` (or `["*"]`) on `find`. `spatial.geometry` is a GeoJSON
  *string*; parse it with `henosis.geometry`.
- Defects and other local-frame entities carry coordinates in the parent model's
  space, e.g. `[0.05, -2.40, 0.05]` metres from the wellhead origin.
- **Find the data window before charting.** Readings may end well before today.
  Query a wide range at a coarse `resolution` (`7d`) first, then narrow down.
  Use `format: "tsv"` for long series.
- If a source fails (for example a historian that is offline), say so on the page
  and render the missing values as `—`. Never invent or estimate values.
- Derived properties (`derived: true` in `get_type`) carry their formula. Quote it
  when a number needs explaining.

## 4. Theme

Apply the henosis look at a high level; `theme.css` already carries the values.

- **Neutral surfaces, restraint.** True greys with no tint. Information comes from
  content, not decoration: no gradients, glows or ornamental cards.
- **Colour roles.** `--primary` racing green is the brand colour and also means
  healthy. `--selected` violet marks only what the viewer has selected.
  `--warning` and `--critical` are for status only. `--unknown` grey is for
  missing status, never a fake green.
- **Colour is never the only signal.** Every status pill gets a shape glyph
  (`henosis.pill` adds it). Lines that are off or isolated are dashed as well as grey.
- **Fonts.** Sora for headings only, Inter for everything else, and JetBrains Mono
  for entity IDs, coordinates, timestamps and numbers in tables.
  `well:749` set in mono is the signature detail; apply it consistently.
- **One corner radius** (`--radius`) everywhere.
- **Charts.** True time axis (uneven sampling renders unevenly). The unit is shown
  once, on the axis. Series colours follow `--chart-1…5` in order. Draw limits as
  a dashed line, with a faint critical band beyond them.
- Absent values render `—`, never `0` or blank. Show entity names to readers and
  keep IDs in mono as secondary text.

Load the fonts with:

```html
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;500&family=Sora:wght@500;600&display=swap">
```

## 5. Helpers (`helpers.js`)

All helpers are on `window.henosis` and build DOM with `textContent`, so data is never parsed as markup.

| Call | Does |
|---|---|
| `fmt(v, {unit, sig})` | Number with thousands separators, ≤ 4 significant digits, narrow space before the unit; `—` when absent |
| `when(iso)` | `d MMM HH:mm` this year, `d MMM yyyy` otherwise |
| `glyph(value)` | Deterministic status shape (● ▲ ■ ◆ ⬢ ★), the same mapping Canvas uses |
| `pill(text, tone, key)` | Status pill element; tone is `ok`, `warn`, `crit` or `off`; `key` sets the glyph when the label is more than the value |
| `geometry(entity)` | Parsed GeoJSON from `entity.spatial.geometry`, or `null` |
| `toLatLngs(geojson)` | Leaflet `[lat, lon]` arrays for points, lines and multilines |
| `timeChart(svg, {series, unit, threshold})` | Time chart drawn to scale; `series: [{label, points: [[iso, value], …]}]`, `threshold: {value, label}` |
| `flow(svg, {nodes, edges})` | Left-to-right flow diagram; `nodes: [{id, kind, name, sub, tone}]`, `edges` straight from `traverse` |
| `glb(id)` | `ArrayBuffer` from a base64 `<script type="application/octet-stream" id=…>` block |
| `live(server, tool, input, onData, {every, onError})` | Live, auto-refreshing read through the `mcp` capability (section 8) |

You choose the tone: from a severity enum, or from a threshold the ontology
describes (e.g. `constraint_ratio ≥ 1.0` is critical, `≥ 0.8` warning).
Glyphs are domain-neutral; they come from the value's text, not its meaning.

## 6. Maps

- Load Leaflet 1.9.4: `https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js`.
  Its stylesheet cannot load from the CDN, so paste `leaflet.css` into the page.
- **No tile basemap.** Pages cannot fetch outside tiles. Use the model's own
  polygons as the ground (Field, Licence, Basin geometries) on the `--ground` colour.
- Style layers with `className` and CSS classes from `theme.css` (`h-pl tone-crit`,
  `h-pt`, `h-area`), because SVG presentation attributes cannot read CSS
  variables. Set `fillOpacity: 1` on circle markers so the CSS fill shows.
- Pass `attributionControl: false`, `scrollWheelZoom: false`, and put the zoom
  control `topright` so it does not cover labels.
- Use permanent tooltips for well and facility names, and sticky tooltips on lines
  for ratios and status.

## 7. 3D models

- Load three r128 from cdnjs (`three.js/r128/three.min.js`) plus the matching
  `examples/js/loaders/GLTFLoader.js` and `examples/js/controls/OrbitControls.js`
  from `https://cdn.jsdelivr.net/npm/three@0.128.0/`.
- Artifacts do not serve `.glb` files. Read the model's bytes from the project's
  document store (the type's `documents` binding gives the path), base64 them into
  a `<script type="application/octet-stream" id="model-glb">` block, then
  `new THREE.GLTFLoader().parse(henosis.glb("model-glb"), "", onLoad, onError)`.
  Keep embedded models under about 5 MB.
- Draw a ground grid and anything below ground (casing, foundations) translucent,
  so downhole defects are visible. Place each defect as a severity-coloured
  sphere at its local coordinates, with an HTML label projected each frame.
- Read colours from the CSS tokens with `getComputedStyle`, and re-read them on
  theme change (`prefers-color-scheme` change plus a `MutationObserver` on
  `data-theme`).
- Always render a text fallback when WebGL or the libraries are unavailable.

## 8. Snapshot or live

**Default to a snapshot**: embed the queried data in the page, and state its
timestamp in the footer.

Make a page live only when the user asks for it to update or to be revisited:

- Declare the capability on publish:
  `capabilities: {mcp: {servers: [{server: "host:henosis", tools: ["find", "traverse", "observations", …]}]}}`.
  List only the tools the page calls.
- Call `henosis.live("host:henosis", tool, input, render, {every: 300000, onError})`
  per section. Pass the same arguments as the snapshot queries. The payload is the
  parsed tool result, the same shape you saw when querying.
- Keep the embedded snapshot as the first render and fallback. Show "Updated HH:mm"
  from `result.cache.storedAt`.
- Tell the user the limits: a locally run henosis server answers only in the
  Claude desktop app, only for the artifact's owner, and only while the server is
  connected. Anyone else needs henosis hosted as a remote connector. While the
  server is connected it holds the store's lock, so `compile`/`sync` need it
  disconnected (see the `ontology-workflow` skill).
- Handle errors by code; `henosis.live` passes the code to `onError`.
  `server_not_connected`: explain the desktop-app requirement.
  `needs_reauth`: ask the viewer to reconnect. `tool_error`: show the message in
  that section only. Keep last-good data on transient errors.

## 9. Check, then publish

Take one rendered look before publishing (preview, or one screenshot of the local
file). Check the chart scales, label collisions on the map, and that the 3D model
loaded. Fix what you see once, then publish. Do not loop.
