"""Snowflake secrets backend — resolves ${VAR} from Snowflake SECRET objects
that Snowpark Container Services mounts into the engine container.

In a Native App the consumer grants a SECRET reference and the SPCS service
specification mounts it into the container at a directory path
(`containers.secrets` -> `directoryPath`, see snowflake/service_spec.yaml). Each
${VAR} names a file in that directory holding the decrypted value, so henosis
reads the mounted file rather than an environment variable. The base directory
defaults to /snowflake/secrets and is overridable via HENOSIS_SECRETS_DIR (for
local testing and non-default mount paths).

This is the Path-B credential path (feature 012, external federation via EAI).
In-account Snowflake sources authenticate with the ambient service token
(SnowflakeConnector `use_spcs_session`) and never reach a SecretsBackend at all.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from henosis.security.backends.base import CredentialError, SecretsBackend

_TEMPLATE_RE = re.compile(r"\$\{([^}]+)\}")
_DEFAULT_SECRETS_DIR = "/snowflake/secrets"


class SnowflakeSecretsBackend(SecretsBackend):
    def __init__(self, base_dir: str | None = None) -> None:
        self._base = Path(base_dir or os.environ.get("HENOSIS_SECRETS_DIR", _DEFAULT_SECRETS_DIR))

    def resolve(self, template: str) -> str:
        def replacer(match: re.Match[str]) -> str:
            var = match.group(1)
            path = self._base / var
            try:
                return path.read_text().strip()
            except OSError as e:
                raise CredentialError(
                    f"Secret '{var}' not readable at {str(path)!r}. "
                    f"Required by connection config: {template!r}. Ensure the SPCS service "
                    "spec mounts the granted SECRET reference at this directory (feature 012)."
                ) from e

        return _TEMPLATE_RE.sub(replacer, template)
