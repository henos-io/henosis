# Henosis

Henosis is a **federated asset-intelligence context layer**. It exposes your
data — entities, relationships, and time-series observations — as a queryable
ontology and an interactive Canvas, **without copying or storing your data**.
Your Snowflake tables stay authoritative; Henosis stores only schema and routing.

## What this app installs

A [Snowpark Container Services](https://docs.snowflake.com/en/developer-guide/snowpark-container-services/overview)
service running two containers in **your** account:

- **engine** — the query engine (REST + MCP), federating over the data you grant.
- **canvas** — the web UI, exposed as a single public endpoint. It proxies all
  data calls to the engine internally, so only the Canvas endpoint is public and
  every request is authenticated by Snowflake.

## Setup

1. **Grant privileges** when prompted:
   - `CREATE COMPUTE POOL` — to run the containers.
   - `CREATE WAREHOUSE` — to query the data Henosis federates.
   - `BIND SERVICE ENDPOINT` — to expose the Canvas UI.
2. **Bind a data source** — grant `USAGE` on the database(s) you want Henosis to
   expose (the `Data to federate` reference). In-account data is queried under
   the app's role using the ambient service session — **no credentials leave your
   account**.
3. **Start the app** — run the start procedure:
   ```sql
   CALL app_public.start_app();
   ```
4. **Open Canvas** — from the app's endpoints, open the `canvas` URL.

## Optional: external sources

To federate a source outside Snowflake (e.g. an OSIsoft PI Web API historian),
grant the optional `External source access` (External Access Integration) and
`External source credentials` (Secret) references. These are **off by default** —
Henosis performs no outbound network access unless you approve them.

## Principles

Henosis never stores your entity, relationship, or observation data — it
federates. The ontology is compiled from declarative YAML; there is no
domain-specific logic baked into the code.
