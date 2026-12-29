# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""`replay` e `audit-pr` usam as conexões salvas no painel, como o daemon."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from repromend.daemon import cli
from repromend.daemon.settings import SettingsStore
from repromend.schemas.config import AgentScopeConfig, SandboxConfig, TestCommandsConfig


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SettingsStore:
    for name in ("LLM_MODEL", "LLM_API_BASE", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    store = SettingsStore(tmp_path / "settings.json")
    store.update({"llm_model": "gemini/a", "llm_api_key": "chave-ficticia-gemini"})
    return store


def test_access_for_active_and_sibling_models(settings: SettingsStore) -> None:
    assert settings.access_for("gemini/a").api_key == "chave-ficticia-gemini"
    assert settings.access_for("gemini/b").api_key == "chave-ficticia-gemini"


def test_access_never_sends_a_key_to_another_provider_or_server(
    settings: SettingsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings.access_for("openai/x").api_key is None
    monkeypatch.setenv("LLM_MODEL", "gemini/a")
    monkeypatch.setenv("LLM_API_BASE", "http://127.0.0.1:9")
    other = settings.access_for("openai/x")
    assert other.api_key is None and other.api_base is None
    # Outro servidor do mesmo provedor: a chave salva também não vai.
    assert settings.access_for("gemini/b").api_key is None


def test_audit_pr_uses_the_saved_connection(
    settings: SettingsStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = AgentScopeConfig(
        name="g", owner_paths=["app/**"], test_commands=TestCommandsConfig(unit="pytest")
    )
    config = SimpleNamespace(agents=[agent], sandbox=SandboxConfig())
    seen: dict[str, Any] = {}

    def fake_audit(*_: Any, **kwargs: Any) -> Any:
        seen["model"] = kwargs["model"]
        raise RuntimeError("falhou com chave-ficticia-gemini")

    def fake_orchestrator(**kwargs: Any) -> Any:
        seen.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(cli, "load_scope_config", lambda _: config)
    monkeypatch.setattr(
        cli, "collect_changesets", lambda *_, **__: [SimpleNamespace(agent_name="g")]
    )
    monkeypatch.setattr(cli, "SandboxRunner", lambda _: SimpleNamespace())
    monkeypatch.setattr(cli, "HealingOrchestrator", fake_orchestrator)
    monkeypatch.setattr(cli.proactive_auditor, "audit_changeset", fake_audit)
    args = ["audit-pr", "--repo-path", str(tmp_path), "--state-dir", str(tmp_path)]
    result = CliRunner().invoke(cli.app, args)

    assert result.exit_code == 2
    assert seen["model"] == "gemini/a" and seen["api_key"] == "chave-ficticia-gemini"
    assert "chave-ficticia-gemini" in seen["known_secrets"]
