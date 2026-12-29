# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

import os
import subprocess
import threading
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from docker.errors import DockerException, ImageNotFound
from typer.testing import CliRunner

from repromend.daemon import api, cli, doctor
from repromend.daemon.orchestrator.loop import HealingOutcome
from repromend.daemon.settings import SettingsStore
from repromend.daemon.storage import EventStore
from repromend.schemas.events import ErrorEvent

SCOPE = """\
version: 1
sandbox:
  base_image: "app:test"
agents:
  - name: "guardian"
    owner_paths: ["app/**"]
    test_commands: {unit: "pytest"}
"""


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("LLM_MODEL", "GEMINI_API_KEY", "REPROMEND_SCOPE_FILE", "REPROMEND_STATE_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_MODEL", "gemini/modelo")
    monkeypatch.setenv("GEMINI_API_KEY", "valor-ficticio-da-chave")
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "app/main.py").write_text("x = 1\n", encoding="utf-8")
    (root / "agent-scope.yaml").write_text(SCOPE, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _docker(missing: bool = False) -> Any:
    def get(name: str) -> None:
        if missing:
            raise ImageNotFound(name)

    return SimpleNamespace(ping=lambda: True, images=SimpleNamespace(get=get))


def _failures(repo: Path, connect: Any = _docker) -> dict[str, doctor.Check]:
    settings = SettingsStore(repo.parent / "state" / "settings.json")
    checks = doctor.run_checks(repo, repo / "agent-scope.yaml", settings, connect)
    assert all(check.action for check in checks if not check.ok)
    return {check.name: check for check in checks if not check.ok}


def test_doctor_all_ok(repo: Path) -> None:
    assert _failures(repo) == {}


def test_doctor_docker_down(repo: Path) -> None:
    def down() -> Any:
        raise DockerException("fora do ar")

    assert set(_failures(repo, down)) == {"Docker"}


def test_doctor_missing_image(repo: Path) -> None:
    failures = _failures(repo, lambda: _docker(missing=True))
    assert "docker build -t app:test" in failures["Imagem da sandbox"].action


def test_doctor_missing_key(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY")
    assert "GEMINI_API_KEY" in _failures(repo)["Modelo"].action
    monkeypatch.setenv("LLM_MODEL", "manual/x")
    assert _failures(repo) == {}


def test_doctor_owner_path_without_files(repo: Path) -> None:
    text = SCOPE.replace("app/**", "src/nada/**")
    (repo / "agent-scope.yaml").write_text(text, encoding="utf-8")
    assert "src/nada/**" in _failures(repo)["Agente guardian"].detail


def test_doctor_invalid_scope_and_missing_repo(repo: Path) -> None:
    (repo / "agent-scope.yaml").write_text("agents: []\n", encoding="utf-8")
    assert "validate-config" in _failures(repo)["Aplicação"].action
    assert set(_failures(repo / "nada")) == {"Aplicação"}


def test_doctor_repo_without_commit(repo: Path, tmp_path: Path) -> None:
    empty = tmp_path / "vazio"
    empty.mkdir()
    (empty / "agent-scope.yaml").write_text(SCOPE, encoding="utf-8")
    _git(empty, "init", "-q")
    assert set(_failures(empty)) == {"Commit"}


def test_doctor_command_exit_codes_and_no_key(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = ["doctor", "--repo", str(repo), "--state-dir", str(repo.parent / "state")]
    monkeypatch.setattr(doctor.docker, "from_env", lambda **_: _docker())
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "valor-ficticio" not in result.output

    monkeypatch.setattr(doctor.docker, "from_env", lambda **_: _docker(missing=True))
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 1 and "[FALTA] Imagem da sandbox" in result.output
    assert not (repo.parent / "state").exists()


DAY = 86400


def _incident(store: EventStore, event_id: str, age_days: float, *, finished: bool = True) -> None:
    store.save_event(
        ErrorEvent(
            event_id=event_id,
            fingerprint="fp",
            exception_type="ValueError",
            exception_message="m",
            culprit_file="app/a.py",
            culprit_function="f",
            frames=[],
        )
    )
    store.append_progress(event_id, "received")
    (store.llm_dir / event_id).mkdir(parents=True)
    (store.llm_dir / event_id / "01.prompt.md").write_text("p", encoding="utf-8")
    store.drafts_dir.mkdir(exist_ok=True)
    (store.drafts_dir / f"pr_{event_id}.md").write_text("d", encoding="utf-8")
    if finished:
        store.save_outcome(event_id, "guardian", HealingOutcome(status="fixed", iterations_used=1))
    _age(store._incident_files(event_id), age_days)


def _age(paths: list[Path], days: float) -> None:
    when = time.time() - days * DAY
    for path in paths:
        for item in [*path.rglob("*"), path]:
            os.utime(item, (when, when))


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def store(tmp_path: Path) -> EventStore:
    store = EventStore(tmp_path / "state")
    _incident(store, "velho", 100)
    _incident(store, "novo", 1)
    _incident(store, "rodando", 100, finished=False)
    _incident(store, "refeito", 100)
    store.append_progress("refeito", "received")  # replay agora de um incidente antigo
    store.memory_dir.mkdir()
    (store.memory_dir / "guardian.md").write_text("- nota\n", encoding="utf-8")
    (store.state_dir / "settings.json").write_text("{}", encoding="utf-8")
    store.proactive_dir.mkdir()
    (store.proactive_dir / "7-abc-guardian.json").write_text("{}", encoding="utf-8")
    kept = [store.memory_dir, store.state_dir / "settings.json"]
    _age([*kept, store.proactive_dir / "7-abc-guardian.json"], 100)
    return store


def test_prune_removes_only_old_finished_incidents(store: EventStore) -> None:
    before = _files(store.state_dir)
    dry = store.prune(timedelta(days=90), dry_run=True)
    assert _files(store.state_dir) == before

    result = store.prune(timedelta(days=90))
    assert result == dry
    assert result.removed == ["velho", "proactive/7-abc-guardian.json"]
    assert result.unfinished == ["rodando"] and result.failed == []
    gone = before - _files(store.state_dir)
    assert gone == {
        "events/velho.json",
        "outcomes/velho.json",
        "progress/velho.jsonl",
        "llm/velho/01.prompt.md",
        "pr_drafts/pr_velho.md",
        "proactive/7-abc-guardian.json",
    }


def test_prune_reports_what_it_could_not_delete(
    store: EventStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*_: Any, **__: Any) -> None:
        raise PermissionError("em uso")

    monkeypatch.setattr("repromend.daemon.storage.shutil.rmtree", locked)
    result = store.prune(timedelta(days=90))
    assert result.failed == ["velho"]
    # O evento sai por último: o incidente continua visível para a próxima limpeza.
    assert store.has_event("velho")


def test_prune_command(store: EventStore) -> None:
    args = ["prune", "--state-dir", str(store.state_dir), "--older-than"]
    for bad in ("90", "0d", "-1d", "x"):
        assert CliRunner().invoke(cli.app, [*args, bad]).exit_code == 2
    dry = CliRunner().invoke(cli.app, [*args, "90d", "--dry-run"])
    assert dry.exit_code == 0 and "Seriam apagados: 2" in dry.output
    assert store.has_event("velho")
    done = CliRunner().invoke(cli.app, [*args, "90d"])
    assert "Apagados: 2" in done.output and "sem" not in done.output.split("Mantidos")[0]
    assert not store.has_event("velho") and store.has_event("novo")


def test_retention_is_off_by_default_and_ignores_bad_values(
    store: EventStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(api.RETENTION_ENV, raising=False)
    assert api._retention_days() == 0
    for bad in ("abc", "-5", "1.5", "0"):
        monkeypatch.setenv(api.RETENTION_ENV, bad)
        assert api._retention_days() == 0
    monkeypatch.setenv(api.RETENTION_ENV, "90")
    assert api._retention_days() == 90

    monkeypatch.setattr(api, "event_store", store)
    stop = threading.Event()
    stop.set()
    api._prune_loop(90, stop)
    assert not store.has_event("velho") and store.has_event("rodando")
