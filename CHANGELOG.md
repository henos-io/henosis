# Changelog

## Unreleased

## 0.6.0

- **Live readings from files**: `/v1/stream` watches observations backed by per-entity
  Parquet files and pushes new rows as they land, so a project fed by a poller stays live
  in Canvas without refetching.
- **`/v1/mix`**: one observation summed across a selection per time bucket and split by a
  field (output by fuel), with negatives in their own group where asked (battery charging).
- **How fresh a source is**: connection tests report a file source's path and last change,
  and the newest reading per observation.
- **Project views**: pages in `canvas/views/<name>/` are served at `/views/<name>/` and
  listed at `/api/views`; Canvas hosts them in its navigation.
- **Field names match regardless of case** when unambiguous (`entity.NAME`,
  `entity.state.Status`).
- **Canvas**: mix and over-time pages, live readings, project views, documents.
- **Faster time-window aggregates**: `avg`, `min`, `max`, `sum` and `count` over a window
  in `find` and `aggregate` read a whole page of entities in one grouped query (run by the
  source itself on Snowflake) instead of one query per entity. Ranking 8,000 wells by
  30-day average went from 575 s to 0.34 s.
- **Batched reads bind no per-id parameters**: id lists are inlined, which Postgres and
  MySQL sources can push down, and the engine no longer pays for DuckDB retrying a missing
  pandas import on every parameter.
- **`traverse` reaches deep networks**: it walks one level at a time, so merging networks
  stay linear, and `max_depth` can go up to 50 (was 5).

## 0.5.0

- **A smaller, more forgiving MCP surface for agents**: 9 tools instead of 19. `find`
  replaces `select`, `get_entity`, `list_entities`, `count_entities` and `search_entities`;
  `observations` replaces `get_observations` and `get_latest_observation` and reads many
  entities at once; `traverse` takes `outage=true` for what `impact` did; `actions` lists
  actions and action requests; `perform_action` is the only tool that writes. The REST API
  and Canvas are unchanged.
- **Names work as ids** in every MCP tool and in `near`/`within`/`distance_km`
  ("Arlen 012", "Corvel to Arlen Trunkline", "WO-2002"); a name that matches several
  entities returns the candidates.
- **Shorter expressions**: `entity.name` without the section, `entity.<relationship>` for
  `related(...)`, and `latest()` returns null when there is no data, so it no longer needs a
  `has_obs` guard.
- **Compact results**: `find` returns id, type, name and the columns asked for, instead of
  every field of every entity; `get_type` drops empty keys; `list_types` carries each type's
  field, enum, observation and relationship names.
- **`find` scopes names to `types`**: `find(names=["Instrument Crew Delta"], types=["Crew"])`
  resolves the crew even where an activity mentions the same name.
- **DuckDB is held below 2.0** for now. DuckDB 2 refuses to register in-memory data while an
  earlier query result is unread, which broke live streams, PI historian reads and REST-source
  connectors on fresh installs.
- **Fixed**: `aggregate` grouped by a relationship (`related(entity,'well')`) failed; it now
  groups by each related entity and names the groups.

## 0.4.1

- **The oil and gas example is now fully fictional**: `cooper-basin` becomes `oil-gas`
  (`examples/oil_gas/`). The operator, basin, licences, fields, wells, pipelines, plant,
  compressors and formations all have invented names, so no synthetic defect, reading or
  work order is attached to a real company's asset. The network is mirrored and moved to
  northern NSW, so it no longer sits on the real field; its layout is credited to its public
  sources. `cooper-basin` and `halcyon-basin` still work as aliases for now.
- **Fictional aircraft registrations**: the aircraft fleet example registers its aircraft
  under `Q-`, a prefix no country holds, instead of real Australian `VH-` marks. The data is
  otherwise unchanged.
- **Notice banner**: a `notice` in `canvas/presentation.json` shows as a one-line banner above
  every Canvas page. All three examples use it to say their data is fictional.
- **Stacked entity layout**: a `layout: stacked` hint on a type shows its trends and its
  network one under the other in the main column, opens the location and puts the 3D model
  under it, with any other tabs below. Wells in the oil and gas example use it.

## 0.4.0

- **Faster first loads**: a list that shows derived figures (deferred gas, loading against
  rating) works them out for every entity in one grouped read per source instead of one
  entity at a time, and `select` prefetches derived values it ranks or projects by. The
  read-only result cache now serves a stale result straight away and refreshes it in the
  background, so a page is only slow the first time it is ever asked for.

- **Action approval**: an action declared `approval: required` isn't run when asked for; it
  waits as a pending request until a person approves or rejects it
  (`POST /v1/action-requests/{id}/approve|reject`). Requests made over MCP are marked as
  from an agent, and MCP has no way to approve. The Canvas shows waiting requests on an
  Approvals page (with a count in the top bar) and on the subject's own page.
- **Action log**: every action request and its outcome (who asked, who decided, rows
  changed, any failure) is appended to `.henosis/action_log.jsonl`, readable at
  `GET /v1/action-requests` and with the MCP tool `list_action_requests`.
- **Fix**: SQL `execute` actions failed under `henosis serve`, which opens sources
  read-only. They now run on their own read-write connection to the target source.
- **Derived roll-ups beyond counts**: a `derived_from` input over related entities (`from:`)
  takes `agg: sum|avg|min|max` with `field:` (e.g. passengers on an aircraft's flights at
  risk), and `window` is optional (every related row counts). Sources without pushdown
  compute every entity's value in one grouped read, so a list doesn't rescan per row.
- **Canvas**: a `reason` hint shows why a record's status is abnormal under its header; a
  schedule `window` reads only items around now and opens at hour zoom for short items, with
  bars coloured by status, and goes full screen; datetimes show their time. A `suggestion`
  hint shows a likely fix in its own card under the reason, from a field or from the
  latest record of a plan type that links to the entity, with links to what it names and
  its action pre-filled. An `open` hint says which statuses count as open work.
- **State units**: a `state` property can declare `unit:`, so a derived figure such as a
  30-day average gas rate shows and converts like the observation it comes from.
- **Fix**: a `derived_from` input over related entities counted nothing when the related
  type's link column holds the full id (no `id_prefix` on the binding).
- **Key figures**: wells, pipelines, compressors, feeders and transformers in the examples
  gain derived figures (30-day production and deferral, 7-day peaks, open defects, outages
  and customer minutes lost). A `figures` hint orders them on the entity page.
- **Canvas Overview**: leads with the flagged assets and what they put at risk (impact
  hints summed), then each asset type as a bar split by status and records by what is still
  open; an `overview.next` hint leads instead with the next hours of a scheduled type's
  flagged lanes (the fleet's flights). Problems draw their `cause` hint, a path of linked
  record types (system, part, defect, work order), as linked steps with their status.
- **Canvas Timeline**: chosen entities on one time axis, their readings and linked records
  as lanes, opened from any entity page; click a record to see what it links to.
- **Entity pickers in action forms**: a `pick` hint on an action parameter fills it by
  choosing an entity (filtered by an expression) instead of typing an id.
- **Streaming observations**: an observation bound with `topic_template` reads from a live
  source, `mqtt` (needs the `streaming` extra) or `replay` (a recorded Parquet feed played in
  real time). Readings are kept in memory for `retain_hours` and lost on restart; latest
  values, windows and derived inputs read from that buffer. One message can carry several
  observations: a JSON object whose keys each binding picks with `field`. Property details
  in `/v1/types` mark streamed observations (`streamed`).
- **`GET /v1/stream`**: server-sent events for a type's streamed observations, the latest
  reading of each first, then each new one. `snapshot=true` sends the latest and closes.
- **Location from an observation**: `spatial.from_observation` names a geometry
  observation whose latest reading is the entity's location, so moving assets work with
  maps, `within()`, `near()` and `distance_km()`.
- **Fix**: `serve`, `canvas` and `explorer` stop within a few seconds on Ctrl+C or a stop
  signal, closing open event streams, instead of waiting for every browser tab to disconnect.
- **Faster inbound relationships**: referring entities are read in batches (one read per type
  per 500 ids), not one by one; an aircraft with ~580 referrers went from ~2 s to ~0.16 s.
- **Examples**: `aircraft-fleet`, a regional turboprop fleet: aircraft built from systems
  and components, an availability-assessment logic component that explains why an aircraft
  can't fly, cost per flight hour, and a replayed transponder feed for live positions.
  Flights carry IATA-coded delays and each aircraft its dispatch reliability; engines carry
  trend monitoring (ITT, fuel flow, vibration); defects read like service difficulty reports
  with ATA chapter and MEL item. The schedule is planned independently of breakdowns, so a
  grounded aircraft's flights show as at risk with their passengers and connections; one
  aircraft is kept as an operational spare, and `reassign_flights` (approval required)
  swaps the flying onto another aircraft in the operations database.
  Every upcoming flight is checked for its aircraft (in service, and at the departure
  airport), its rostered crew, and station equipment a deferred item needs, with the reason
  in words; crew members, a standby crew and `replace_crew` (approval required) cover the
  crew side. A `disruption_recovery` logic component plans a fix for every at-risk flight
  (a free aircraft with any ferry it needs, or a standby crew member), allocating spares
  across the whole operation; its proposals come back as RecoveryAction records, which the
  per-flight `reassign_flight` and `assign_crew` actions apply.
  The fleet is now mixed: six 737-800 jets fly Adelaide to Melbourne, Sydney, Brisbane and
  Perth beside the turboprops, with their own systems, generated 3D model, spare and
  type-rated crew; swaps and suggestions stay within a type.

## 0.3.0

- **Performance page leads with losses**: what was lost, why and where, from a `losses`
  hint on a record type: totals, a trend, a ranking by cause, and the worst assets rolled up
  by a link. With `per`, losses are reported per customer (SAIDI and SAIFI) against targets
  on the roll-up entity.
- **Units from presentation hints**: a project declares its unit systems, conversions,
  large-value steps (e.g. mboe and mmboe) and abbreviations in `presentation.json`
  `units`. The chosen system is remembered per project.
- **`unique` on property details** in `/v1/types`: the canvas uses it to pick each type's
  code (UWI, NMI, work-order number).
- **Examples**: Cooper Basin gains Deferment records with a loss history and opens in US
  oilfield units. The energy distributor's outages are calibrated to typical Australian
  distributor reliability figures, with feeder categories, customer counts and targets. Type
  and field descriptions rewritten as plain definitions.
- **Fix**: derived values use their input defaults when an observation file is missing.

## 0.2.2

- **MCP Registry listing** now links the website and source repository and shows the
  henosis logo.

## 0.2.1

- **Ontology page in the canvas** (`/model`, the **Ontology** link in the top bar): your
  sources with live status, a map of every type, and for a selected type each field's
  source column or formula.
- **`GET /v1/sources`**: where each type, field, relationship, time series and document is
  read from (names only, never connection settings or credentials).
- **Location search** in `select` and `aggregate`: `near(entity, 'id', km)`,
  `within(entity, 'area id')` or a bounding box, and `distance_km` to rank by distance.
- **Run with nothing set up**: `henosis serve --example cooper-basin` (and `canvas`) builds
  the bundled example once and reuses it. Without a project, both now explain what to do
  instead of failing with a traceback.
- **MCP Registry listing**: `server.json` and the `mcp-name` marker for
  `io.github.henos-io/henosis`.
- README rewritten, with live demos and a tour; `CONTRIBUTING.md` and issue templates added.

## 0.2.0

- **henosis canvas, bundled.** `henosis canvas` opens the workspace on your project,
  served by the engine with nothing else to install: a map, a network view, 3D sites,
  a maintenance schedule, a performance summary and agent recommendations.
- **Claude Code plugin**: install from the henosis marketplace and run the engine via
  `uvx` with no separate Python install.
- **Read-only mode** (`--read-only`) for public demos: every action is refused and the
  canvas hides its action buttons.
- **Faster selections**: `select` and `aggregate` read observations and relationships
  for a whole page of entities at once, and `limit` now counts matches, not rows scanned.

## 0.1.0

First public release on PyPI as `henosis-engine`: the YAML ontology compiler,
relationship index, REST API (`/v1`), MCP server (`/mcp`), and connectors for AVEVA PI
Web API, PostgreSQL, MySQL, Snowflake, SQLite, REST, Parquet, CSV, ArcGIS and WFS.
