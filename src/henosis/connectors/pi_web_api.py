"""The built-in `pi_web_api` fallback connector — OSIsoft / AVEVA PI, read
through PI Web API (REST/JSON over HTTPS).

PI is the historian nearly every upstream operator keeps SCADA time-series in,
so this is the credible SCADA-federation source for the Cooper Basin demo:
entities stay in the asset registry, observations come
from PI. Like `rest.py` it is view-registration-shaped, not ATTACH-shaped — it
*fetches* a tag's recorded values and (slice 2) registers them as a session
DuckDB view so observations flow through planner.py's ordinary SQL builders,
never writing to ontology.duckdb (federation).

Tag resolution: an observation binding carries a `tag_template` (flat PI point
naming), e.g. `MOOMBA.WELL_{entity_id}.GAS_RATE`. `{entity_id}` is substituted
with the prefix-stripped, upper-cased raw id. PI Web API addresses every
resource by an opaque `WebId`, so the connector resolves tag → WebId once and
caches it (a PI deployment has thousands of tags but a bounded set per query).

Scope (slice 1, this cut): connect/auth, a base-URL `health_check` (so
`test_connection` works before any binding exists), and the tag-series fetch
primitives (`resolve_web_id`, `fetch_series`, `fetch_latest`). The engine seam
that turns a `tag_template` observation binding into a registered view — so
`get_observations`/derived-state read PI — is slice 2.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

import requests

from henosis.connectors.fallback_base import (
    ConnectorContext,
    FetchRequest,
    HenosisConnector,
)
from henosis.engine.types import ConnectorError

if TYPE_CHECKING:  # pyarrow is a transitive (duckdb) dep; keep the import lazy.
    import pyarrow as pa

_DEFAULT_TIMEOUT_SECONDS = 15

# PI Web API summary types keyed by the henosis aggregation name — used when a
# resolution/aggregation is requested (slice 2). `last`/`first` map to the
# recorded-value endpoints instead.
_PI_SUMMARY_TYPE = {
    "avg": "Average",
    "min": "Minimum",
    "max": "Maximum",
    "sum": "Total",
    "count": "Count",
    "stddev": "StdDev",
}


def _apply_auth(session: requests.Session, config: dict[str, Any], name: str) -> None:
    """Attach the connection's resolved auth to the session. Credentials are
    already resolved from `${ENV_VAR}` templates (security.credentials) — this
    never sees a template and never logs a value."""
    auth = str(config.get("auth") or "none").strip().lower()
    if auth in ("none", ""):
        return
    if auth == "basic":
        username, password = config.get("username"), config.get("password")
        if not username or not password:
            raise ConnectorError(
                f"pi_web_api connection {name!r} auth 'basic' requires 'username' and 'password'"
            )
        session.auth = (str(username), str(password))
        return
    if auth == "bearer":
        token = config.get("token")
        if not token:
            raise ConnectorError(f"pi_web_api connection {name!r} auth 'bearer' requires a 'token'")
        session.headers["Authorization"] = f"Bearer {token}"
        return
    # `kerberos` is a real PI mode but needs requests_kerberos (optional dep);
    # surface a clear error rather than silently downgrading auth.
    raise ConnectorError(
        f"pi_web_api connection {name!r} auth {auth!r} is unsupported "
        f"(expected one of basic / bearer / none)"
    )


class PiWebApiConnector(HenosisConnector):
    """One instance per attached `pi_web_api` connection. `connect` validates
    config and builds the authenticated HTTP session; the fetch primitives read
    a resolved PI point (tag) over PI Web API."""

    type_name = "pi_web_api"

    def __init__(self) -> None:
        self._ctx: ConnectorContext | None = None
        self._session: requests.Session | None = None
        self._base_url: str | None = None
        self._web_id_cache: dict[str, str] = {}

    def connect(self, ctx: ConnectorContext) -> None:
        config = ctx.connection
        base_url = config.get("url")
        if not base_url:
            raise ConnectorError(
                f"pi_web_api connection {ctx.connection_name!r} requires a 'url' "
                f"(the PI Web API base, e.g. https://pi.example.com/piwebapi)"
            )
        session = requests.Session()
        session.verify = bool(config.get("verify_ssl", True))
        _apply_auth(session, config, ctx.connection_name)
        self._ctx = ctx
        self._session = session
        self._base_url = str(base_url).rstrip("/")

    @property
    def base_url(self) -> str | None:
        return self._base_url

    def _timeout(self) -> float:
        cfg = self._ctx.connection if self._ctx is not None else {}
        return float(cfg.get("timeout_seconds", _DEFAULT_TIMEOUT_SECONDS))

    def health_check(self) -> bool:
        """Reachability of the PI Web API base — a cheap GET on the service root
        (which returns the API's Links object). Lets a `pi_web_api` connection
        pass `test_connection` before any observation binding exists. Raises
        OSError when unreachable, satisfying the probe contract callers expect."""
        if self._session is None or self._base_url is None:
            return False
        try:
            resp = self._session.get(self._base_url, timeout=self._timeout())
        except requests.RequestException as e:
            raise OSError(f"pi_web_api base URL unreachable: {e}") from e
        return resp.status_code < 500

    def resolve_web_id(self, tag: str) -> str:
        """tag (PI point name) -> WebId, cached. Raises ConnectorError if the
        point does not exist."""
        if tag in self._web_id_cache:
            return self._web_id_cache[tag]
        assert self._session is not None and self._base_url is not None
        resp = self._session.get(
            f"{self._base_url}/points",
            params={"nameFilter": tag, "selectedFields": "Items.WebId;Items.Name"},
            timeout=self._timeout(),
        )
        resp.raise_for_status()
        items = resp.json().get("Items", [])
        if not items:
            # User-facing message stays clean; the offending tag is kept on
            # `cause` so a misconfigured binding is still diagnosable from logs.
            raise ConnectorError(
                "No Data Available", cause=LookupError(f"PI point not found: {tag!r}")
            )
        web_id = items[0]["WebId"]
        self._web_id_cache[tag] = web_id
        return web_id

    def fetch_series(self, tag: str, from_: datetime, to: datetime) -> pa.RecordBatch:
        """Recorded values of a PI point between `from_` and `to`, as an Arrow
        batch of (ts, value) — the shape planner.py's observation query builders
        read (slice 2 registers this as a view). Bad-quality samples become NULL
        values, not dropped, so a gap is visible rather than silently absent."""
        import pyarrow as pa

        web_id = self.resolve_web_id(tag)
        assert self._session is not None and self._base_url is not None
        resp = self._session.get(
            f"{self._base_url}/streams/{web_id}/recorded",
            params={
                "startTime": from_.isoformat(),
                "endTime": to.isoformat(),
                "selectedFields": "Items.Timestamp;Items.Value;Items.Good",
            },
            timeout=self._timeout(),
        )
        resp.raise_for_status()
        items = resp.json().get("Items", [])
        timestamps: list[str] = []
        values: list[float | None] = []
        for item in items:
            timestamps.append(item["Timestamp"])
            values.append(_numeric_value(item))
        return pa.record_batch(
            [pa.array(timestamps, type=pa.string()), pa.array(values, type=pa.float64())],
            names=["ts", "value"],
        )

    def fetch_latest(self, tag: str) -> tuple[str, float | None] | None:
        """The current value of a PI point, or None when the point has no
        good current value. (ts, value)."""
        web_id = self.resolve_web_id(tag)
        assert self._session is not None and self._base_url is not None
        resp = self._session.get(
            f"{self._base_url}/streams/{web_id}/value",
            params={"selectedFields": "Timestamp;Value;Good"},
            timeout=self._timeout(),
        )
        resp.raise_for_status()
        data = resp.json()
        if not data:
            return None
        return data["Timestamp"], _numeric_value(data)

    @staticmethod
    def resolve_tag(entity_id: str, template: str) -> str:
        """Substitute a henosis entity id into a PI tag template. Strips the id
        prefix and normalises to PI's flat-tag convention (upper, '-'→'_'):
        `well:HX-247` + `PLANT.WELL_{entity_id}.GAS_RATE` -> `PLANT.WELL_HX_247.GAS_RATE`."""
        raw_id = entity_id.split(":", 1)[-1].replace("-", "_").upper()
        return template.replace("{entity_id}", raw_id)

    # --- HenosisConnector entity-source surface: not applicable to PI ---------
    # PI is an observation-only source — entities and relationships come from the
    # asset registry, not the historian. These raise rather than serve rows.

    def fetch(self, request: FetchRequest) -> pa.RecordBatch:
        raise ConnectorError(
            "pi_web_api is an observation (tag) source — it has no entity bindings; "
            "bind entity identity/relationships to the asset registry instead"
        )

    def fetch_relationships(
        self, connection_name: str, relationship: str, since: datetime | None = None
    ) -> pa.RecordBatch:
        raise ConnectorError("pi_web_api has no relationship bindings")

    def close(self) -> None:
        if self._session is not None:
            self._session.close()


def _numeric_value(item: dict[str, Any]) -> float | None:
    """Extract a numeric value from a PI Web API value object. PI returns
    digital states as nested objects and marks bad quality via `Good: false`;
    both yield NULL so a query sees a gap, not a bogus number."""
    if item.get("Good") is False:
        return None
    raw = item.get("Value")
    if isinstance(raw, dict):  # a digital state, not a number
        raw = raw.get("Value")
    return float(raw) if isinstance(raw, (int, float)) else None
