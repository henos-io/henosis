"""SecretsBackend interface."""

from __future__ import annotations

from abc import ABC, abstractmethod


class CredentialError(Exception):
    """Raised when a credential template cannot be resolved."""


class SecretsBackend(ABC):
    """Resolves credential templates in connection configs
    (Project.connections). Templates use ${VAR} syntax in YAML.

    Called at ATTACH time, not at parse time, so credentials are never
    stored in the ontology store or held in memory longer than needed.
    """

    @abstractmethod
    def resolve(self, template: str) -> str:
        """Resolve a single template string, e.g. "${DB_PASSWORD}".
        Raises CredentialError if the secret cannot be found.
        """
