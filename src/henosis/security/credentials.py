"""Resolves credential templates in a connection's config dict, and
selects the configured SecretsBackend for a project.
"""

from __future__ import annotations

from typing import Any

from henosis.ontology.models import Project, SecretsBackendName
from henosis.security.backends.base import SecretsBackend
from henosis.security.backends.env import EnvBackend
from henosis.security.backends.snowflake import SnowflakeSecretsBackend
from henosis.security.backends.vault import VaultBackend


def get_backend_for_name(secrets_backend: SecretsBackendName | str) -> SecretsBackend:
    """Same dispatch as `get_backend`, keyed by the backend name alone —
    lets a caller with no live `Project` model (e.g. registry.py, which
    only has the compiled `ontology.duckdb`'s `project_settings` row)
    select a backend without re-parsing the project's YAML.
    """
    if secrets_backend == SecretsBackendName.vault or secrets_backend == "vault":
        return VaultBackend()
    if secrets_backend == SecretsBackendName.snowflake or secrets_backend == "snowflake":
        return SnowflakeSecretsBackend()
    return EnvBackend()


def get_backend(project: Project) -> SecretsBackend:
    return get_backend_for_name(project.security.secrets_backend)


def resolve_connection_config(config: dict[str, Any], backend: SecretsBackend) -> dict[str, Any]:
    """Resolves every ${VAR} template among the config's string values.
    Non-string values (ints, bools, etc.) pass through unchanged.
    """
    return {
        key: backend.resolve(value) if isinstance(value, str) else value
        for key, value in config.items()
    }
