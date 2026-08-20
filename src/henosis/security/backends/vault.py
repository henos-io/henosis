"""HashiCorp Vault backend — stub; not yet implemented."""

from __future__ import annotations

from henosis.security.backends.base import SecretsBackend


class VaultBackend(SecretsBackend):
    def resolve(self, template: str) -> str:
        raise NotImplementedError("Vault backend not yet implemented")
