"""Default secrets backend — resolves ${VAR} from environment variables."""

from __future__ import annotations

import os
import re

from henosis.security.backends.base import CredentialError, SecretsBackend

_TEMPLATE_RE = re.compile(r"\$\{([^}]+)\}")


class EnvBackend(SecretsBackend):
    def resolve(self, template: str) -> str:
        def replacer(match: re.Match[str]) -> str:
            var = match.group(1)
            value = os.environ.get(var)
            if value is None:
                raise CredentialError(
                    f"Environment variable '{var}' is not set. "
                    f"Required by connection config: {template!r}"
                )
            return value

        return _TEMPLATE_RE.sub(replacer, template)
