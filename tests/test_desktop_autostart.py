# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""Avisos no computador e início automático, sem tocar no sistema de quem roda a suíte."""

import base64
import json
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from repromend.daemon import alerts, autostart, cli, desktop

EVIL = 'x"; Remove-Item C:\\ <b>&</b>\x07\n$(calc)'


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], dict[str, str]]]:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def run(command: list[str], env: dict[str, str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, env))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(desktop, "problem", lambda: None)
    monkeypatch.setattr(desktop.subprocess, "run", run)
    return calls


def test_error_text_never_becomes_code(
    ran: list[tuple[list[str], dict[str, str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    for platform in ("win32", "darwin", "linux"):
        monkeypatch.setattr(desktop.sys, "platform", platform)
        assert desktop.send(EVIL, EVIL, "javascript:alert(1)")[0]
    windows, mac, linux = ran
    script = base64.b64decode(windows[0][-1]).decode("utf-16-le")
    assert "Remove-Item" not in script and "Remove-Item" in windows[1]["REPROMEND_TOAST_TEXT"]
    assert windows[1]["REPROMEND_TOAST_LINK"] == ""
    assert "\n" not in windows[1]["REPROMEND_TOAST_TITLE"]
    assert "\x07" not in windows[1]["REPROMEND_TOAST_TITLE"]
    assert "Remove-Item" not in mac[0][2] and "Remove-Item" in mac[0][3]
    assert linux[0][2] == "--" and "&lt;b&gt;" in linux[0][4]


@pytest.mark.parametrize(
    ("mode", "expected"), [("results", 1), ("all", 2), ("off", 0), ("invalido", 1)]
)
def test_notifies_without_any_webhook(
    monkeypatch: pytest.MonkeyPatch, mode: str, expected: int
) -> None:
    shown: list[tuple[str, str, str | None]] = []
    monkeypatch.setattr(desktop, "problem", lambda: None)
    monkeypatch.setattr(desktop, "_in_background", lambda *args: shown.append(args))
    monkeypatch.setattr(desktop, "_lookup", lambda _name: mode)
    monkeypatch.setattr(alerts, "webhook_url", lambda: None)
    monkeypatch.setenv(desktop.LOCAL_URL_ENV, "http://127.0.0.1:8787")
    desktop.notify_started("e1", "KeyError", "app/a.py:f")
    alerts.notify(alerts.sample_alert(), lambda *_: None)
    assert len(shown) == expected
    if mode == "all":
        assert shown[0][2] == "http://127.0.0.1:8787/ui?incident=e1"


def test_a_machine_without_desktop_says_why() -> None:
    assert desktop.send("a", "b") == (False, "Desligado nos testes.")


# --- Início automático ---


@pytest.fixture
def config(tmp_path: Path) -> autostart.Config:
    return autostart.Config(repo=str(tmp_path / "meu app"), state_dir=str(tmp_path / "e"), port=9)


def test_unit_and_agent_keep_paths_whole(config: autostart.Config) -> None:
    unit = autostart.systemd_unit(autostart.Config('/a b/100%/$x"', "/e", 9))
    assert '"/a b/100%%/$$x\\""' in unit and "Restart=on-failure" in unit
    agent = plistlib.loads(autostart.launch_agent(config))
    assert config.repo in agent["ProgramArguments"] and agent["RunAtLoad"]
    assert "127.0.0.1" in autostart.serve_command(config)


def test_daemon_and_command_use_the_python_with_console(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config: autostart.Config
) -> None:
    """O supervisor roda no pythonw: herdá-lo abriria janelas e calaria o comando do painel."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "pythonw.exe"))
    assert autostart.serve_command(config)[0] == str(tmp_path / "python.exe")
    assert "pythonw" not in autostart.cli_command("disable")


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_supervisor_reopens_and_gives_up(
    monkeypatch: pytest.MonkeyPatch, config: autostart.Config
) -> None:
    autostart._save(config)
    monkeypatch.setattr(autostart, "is_answering", lambda _port: False)
    clock, waits, runs = _Clock(), [], []

    def crash(*_: object) -> int:
        runs.append(1)
        # A terceira execução dura bastante: a contagem de quedas seguidas recomeça.
        clock.now += 1000 if len(runs) == 3 else 1
        return 1

    autostart.supervise(crash, waits.append, clock)
    assert len(runs) == 2 + autostart.MAX_QUICK_CRASHES
    assert waits[:3] == [5, 10, 5] and max(waits) <= autostart.MAX_WAIT_SECONDS


def test_supervisor_stops_when_turned_off(
    monkeypatch: pytest.MonkeyPatch, config: autostart.Config
) -> None:
    autostart._save(config)
    monkeypatch.setattr(autostart, "is_answering", lambda _port: False)

    def turned_off(*_: object) -> None:
        autostart.config_file().unlink()

    autostart.supervise(turned_off, lambda _: None)
    # Outro daemon na mesma porta: o supervisor não disputa com ele.
    autostart._save(config)
    monkeypatch.setattr(autostart, "is_answering", lambda _port: True)
    autostart.supervise(lambda *_: pytest.fail("abriu um segundo daemon"), lambda _: None)


@pytest.mark.parametrize("busy", [True, False])
def test_enable_does_not_open_a_second_daemon(
    monkeypatch: pytest.MonkeyPatch, config: autostart.Config, busy: bool
) -> None:
    done: list[str] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(autostart, "is_answering", lambda _port: busy)
    monkeypatch.setattr(autostart, "_windows_enable", lambda: done.append("login"))
    monkeypatch.setattr(autostart, "_windows_start", lambda: done.append("agora"))
    assert autostart.enable(config) is not busy
    assert done == (["login"] if busy else ["login", "agora"])
    assert autostart.load() == config
    assert "KEY" not in json.dumps(autostart.config_file().read_text(encoding="utf-8"))


def test_cli_explains_and_warns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config: autostart.Config
) -> None:
    runner = CliRunner()
    missing = runner.invoke(cli.app, ["autostart", "enable", "--repo", str(tmp_path / "nada")])
    assert missing.exit_code == 1 and "não existe" in missing.output
    assert "desligado" in runner.invoke(cli.app, ["autostart", "status"]).output

    monkeypatch.setattr(cli, "repo_problem", lambda *_: None)
    monkeypatch.setattr(cli.autostart, "enable", lambda _config: True)
    monkeypatch.setenv("GEMINI_API_KEY", "chave-ficticia")
    result = runner.invoke(cli.app, ["autostart", "enable", "--repo", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "GEMINI_API_KEY" in result.output and "chave-ficticia" not in result.output
