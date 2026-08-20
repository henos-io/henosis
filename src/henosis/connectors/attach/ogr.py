"""The OGR-backed geospatial built-in connectors (`arcgis`, `wfs`) — no ATTACH
catalog; each layer is read through DuckDB's `spatial` extension (GDAL OGR) as
an `ST_Read(...)` table function. Both are network-dependent (`best_effort`)
and return an `OgrAttachedConnection`, so they share this module."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

import duckdb

from henosis.connectors.attach._common import require_url
from henosis.connectors.attach_base import (
    AttachedConnection,
    DuckDBAttachConnector,
    OgrAttachedConnection,
)


class ArcgisConnector(DuckDBAttachConnector):
    """An ArcGIS MapServer/FeatureServer, read layer-by-layer through GDAL's
    ESRIJSON driver (DuckDB `spatial`). `config.url` is the service base
    (e.g. `.../Oil_Gas_Pipelines/MapServer`); each EntityType's
    `data_source.table` is a layer id (e.g. `"0"`). `where` / `out_fields` /
    `token` refine the query (`token` supports `${ENV_VAR}` for secured
    services). No ATTACH — the layer becomes an `ST_Read('ESRIJSON:...')`
    table function, so `expr:` transforms stay ordinary DuckDB SQL over it.
    Network-dependent, so `best_effort`: an offline compile warns rather than
    fails (like postgres/mysql)."""

    type_name = "arcgis"
    probe_tier = "best_effort"

    def attach(
        self, con: duckdb.DuckDBPyConnection, alias: str, config: dict[str, Any], project_dir: Path
    ) -> AttachedConnection:
        url = require_url(config, self.type_name)  # fail fast on config before network INSTALL
        con.execute("INSTALL spatial; LOAD spatial;")
        params = [
            ("where", str(config.get("where", "1=1"))),
            ("outFields", str(config.get("out_fields", "*"))),
            ("f", "json"),
        ]
        token = config.get("token")
        if token:
            params.append(("token", str(token)))
        # Preserve query operators GDAL needs literally (=, comma lists, *)
        # while percent-encoding spaces in a user `where` clause.
        query = "&".join(f"{k}={quote(v, safe='=,*')}" for k, v in params)
        return OgrAttachedConnection(driver="arcgis", service_url=url, query=query)


class WfsConnector(DuckDBAttachConnector):
    """An OGC Web Feature Service, read through GDAL's WFS driver (DuckDB
    `spatial`). `config.url` is the WFS endpoint; each EntityType's
    `data_source.table` is a feature-type name (the OGR `layer`). No ATTACH;
    same `best_effort`, `ST_Read`-backed shape as `arcgis`."""

    type_name = "wfs"
    probe_tier = "best_effort"

    def attach(
        self, con: duckdb.DuckDBPyConnection, alias: str, config: dict[str, Any], project_dir: Path
    ) -> AttachedConnection:
        url = require_url(config, self.type_name)  # fail fast on config before network INSTALL
        con.execute("INSTALL spatial; LOAD spatial;")
        return OgrAttachedConnection(driver="wfs", service_url=url)
