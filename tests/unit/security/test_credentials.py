from __future__ import annotations

from pathlib import Path

import pytest

from henosis.ontology.models import Project
from henosis.security.backends.base import CredentialError
from henosis.security.backends.env import EnvBackend
from henosis.security.backends.snowflake import SnowflakeSecretsBackend
from henosis.security.backends.vault import VaultBackend
from henosis.security.credentials import (
    get_backend,
    get_backend_for_name,
    resolve_connection_config,
)


def test_env_backend_resolves_set_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HENOSIS_TEST_PW", "hunter2")
    assert EnvBackend().resolve("${HENOSIS_TEST_PW}") == "hunter2"


def test_env_backend_raises_on_unset_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HENOSIS_TEST_UNSET", raising=False)
    with pytest.raises(CredentialError):
        EnvBackend().resolve("${HENOSIS_TEST_UNSET}")


def test_vault_backend_raises_not_implemented() -> None:
    with pytest.raises(NotImplementedError):
        VaultBackend().resolve("${vault:secret/x#key}")


def test_resolve_connection_config_only_touches_strings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HENOSIS_TEST_PW", "hunter2")
    config = {"host": "db", "password": "${HENOSIS_TEST_PW}", "port": 5432, "ssl": True}
    resolved = resolve_connection_config(config, EnvBackend())
    assert resolved == {"host": "db", "password": "hunter2", "port": 5432, "ssl": True}


def test_get_backend_defaults_to_env() -> None:
    project = Project.model_validate({"type": "Project", "name": "p", "version": "0.1.0"})
    assert isinstance(get_backend(project), EnvBackend)


def test_get_backend_selects_vault() -> None:
    project = Project.model_validate(
        {
            "type": "Project",
            "name": "p",
            "version": "0.1.0",
            "security": {"secrets_backend": "vault"},
        }
    )
    assert isinstance(get_backend(project), VaultBackend)


def test_get_backend_selects_snowflake() -> None:
    assert isinstance(get_backend_for_name("snowflake"), SnowflakeSecretsBackend)


def test_snowflake_backend_resolves_from_mounted_file(tmp_path: Path) -> None:
    (tmp_path / "PI_PASSWORD").write_text("s3cr3t\n")  # trailing newline is stripped
    backend = SnowflakeSecretsBackend(base_dir=str(tmp_path))
    assert backend.resolve("${PI_PASSWORD}") == "s3cr3t"


def test_snowflake_backend_raises_when_secret_absent(tmp_path: Path) -> None:
    backend = SnowflakeSecretsBackend(base_dir=str(tmp_path))
    with pytest.raises(CredentialError):
        backend.resolve("${MISSING_SECRET}")


def test_snowflake_backend_honours_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "TOKEN").write_text("from-env-dir")
    monkeypatch.setenv("HENOSIS_SECRETS_DIR", str(tmp_path))
    assert SnowflakeSecretsBackend().resolve("${TOKEN}") == "from-env-dir"
