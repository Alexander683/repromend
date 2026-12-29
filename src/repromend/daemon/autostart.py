# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""Início automático do daemon quando a pessoa entra no computador.

- Windows: uma entrada em `HKCU\\...\\Run` (por usuário, sem administrador) abre um
  supervisor sem janela, que sobe o daemon e o reabre se ele cair.
- Linux: um serviço de usuário do systemd. macOS: um LaunchAgent. Os dois já reabrem o
  processo sozinhos.

O daemon iniciado assim escuta só em 127.0.0.1. A configuração fica em
`~/.repromend/autostart.json`: só caminhos e a porta, nenhuma chave.
"""

import json
import os
import plistlib
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx

from repromend.daemon import workspace

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ReproMend"
UNIT_NAME = "repromend.service"
AGENT_LABEL = "io.github.boarreto.repromend"
# Definida no processo que o início automático abre: o Docker pode ainda estar subindo.
AUTOSTARTED_ENV = "REPROMEND_AUTOSTARTED"
HOST = "127.0.0.1"
MAX_LOG_BYTES = 5_000_000
COMMAND_TIMEOUT_SECONDS = 30
# Supervisor do Windows: espera entre reinícios e desiste se o daemon cai logo ao abrir.
MAX_QUICK_CRASHES = 5
QUICK_CRASH_SECONDS = 60
MAX_WAIT_SECONDS = 60


@dataclass(frozen=True)
class Config:
    repo: str
    state_dir: str
    port: int


class AutostartError(RuntimeError):
    """O sistema recusou ligar ou desligar o início automático."""


def config_file() -> Path:
    return workspace.memory_file().with_name("autostart.json")


def log_file() -> Path:
    return config_file().with_name("daemon.log")


def load() -> Config | None:
    try:
        raw = json.loads(config_file().read_text(encoding="utf-8"))
        return Config(repo=str(raw["repo"]), state_dir=str(raw["state_dir"]), port=int(raw["port"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save(config: Config) -> None:
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(config), indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _python() -> str:
    """O Python com console. O supervisor roda no `pythonw.exe`, que não serve para os filhos.

    Sem console, cada git ou docker chamado pelo daemon abriria uma janela própria, e um
    comando colado no terminal não mostraria nada.
    """
    current = Path(sys.executable)
    if current.name.lower() == "pythonw.exe":
        return str(current.with_name("python.exe"))
    return sys.executable


def serve_command(config: Config) -> list[str]:
    """O daemon com o mesmo Python de agora (o do ambiente virtual), sem depender do PATH."""
    return [
        *(_python(), "-m", "repromend", "serve", "--host", HOST, "--port", str(config.port)),
        *("--repo", config.repo, "--state-dir", config.state_dir),
    ]


def is_answering(port: int) -> bool:
    try:
        return httpx.get(f"http://{HOST}:{port}/health", timeout=2, trust_env=False).is_success
    except httpx.HTTPError:
        return False


# --- Windows ---


def _pythonw() -> str:
    """O Python sem janela, ao lado do atual."""
    windowless = Path(sys.executable).with_name("pythonw.exe")
    return str(windowless if windowless.is_file() else sys.executable)


def supervisor_command() -> list[str]:
    return [_pythonw(), "-m", "repromend.daemon.autostart"]


def _windows_enable() -> None:
    if sys.platform != "win32":
        raise AutostartError("só existe no Windows")
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(
            key,
            RUN_NAME,
            0,
            winreg.REG_SZ,
            subprocess.list2cmdline(supervisor_command()),
        )


def _windows_start() -> None:
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    subprocess.Popen(
        supervisor_command(),
        cwd=Path.home(),
        creationflags=flags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )


def _windows_disable() -> None:
    if sys.platform != "win32":
        raise AutostartError("só existe no Windows")
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, RUN_NAME)
    except FileNotFoundError:
        return


def _windows_registered() -> bool:
    if sys.platform != "win32":
        raise AutostartError("só existe no Windows")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, RUN_NAME)
    except OSError:
        return False
    return True


# --- Linux (systemd) e macOS (launchd) ---


def _run(*command: str, check: bool = True) -> None:
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if check:
            raise AutostartError(f"{command[0]}: {type(exc).__name__}") from exc
        return
    if check and result.returncode != 0:
        detail = result.stderr.strip()[:300] or f"código {result.returncode}"
        raise AutostartError(f"{' '.join(command[:3])}: {detail}")


def unit_path() -> Path:
    base = os.getenv("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user" / UNIT_NAME


def _systemd_quote(text: str) -> str:
    for char, escaped in (("\\", "\\\\"), ('"', '\\"'), ("%", "%%"), ("$", "$$")):
        text = text.replace(char, escaped)
    return f'"{text}"'


def systemd_unit(config: Config) -> str:
    command = " ".join(_systemd_quote(part) for part in serve_command(config))
    return (
        "[Unit]\nDescription=ReproMend\n\n"
        f"[Service]\nExecStart={command}\nEnvironment={AUTOSTARTED_ENV}=1\n"
        "Restart=on-failure\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{AGENT_LABEL}.plist"


def launch_agent(config: Config) -> bytes:
    return plistlib.dumps(
        {
            "Label": AGENT_LABEL,
            "ProgramArguments": serve_command(config),
            # O launchd não lê o PATH do terminal: sem ele, o git e o docker não são achados.
            "EnvironmentVariables": {AUTOSTARTED_ENV: "1", "PATH": os.getenv("PATH", "")},
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "StandardOutPath": str(log_file()),
            "StandardErrorPath": str(log_file()),
        }
    )


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


# --- Ligar, desligar e situação ---


def enable(config: Config) -> bool:
    """Liga o início automático. Devolve True se também abriu o daemon agora.

    Com um daemon já no ar nessa porta, nada é aberto: o início automático vale a partir do
    próximo login.
    """
    busy = is_answering(config.port)
    _save(config)
    if sys.platform == "win32":
        try:
            _windows_enable()
        except OSError as exc:
            raise AutostartError(f"o Windows recusou a entrada: {type(exc).__name__}") from exc
        if not busy:
            _windows_start()
    elif sys.platform == "darwin":
        domain = f"gui/{os.getuid()}"
        _write(agent_path(), launch_agent(config))
        if not busy:
            _run("launchctl", "bootout", f"{domain}/{AGENT_LABEL}", check=False)
            _run("launchctl", "bootstrap", domain, str(agent_path()))
    else:
        _write(unit_path(), systemd_unit(config).encode("utf-8"))
        _run("systemctl", "--user", "daemon-reload")
        _run("systemctl", "--user", "enable", UNIT_NAME)
        if not busy:
            _run("systemctl", "--user", "restart", UNIT_NAME)
    return not busy


def disable() -> bool:
    """Desliga e para o daemon que o início automático abriu. False se já estava desligado."""
    was_on = registered()
    if sys.platform == "win32":
        _windows_disable()
    elif sys.platform == "darwin":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{AGENT_LABEL}", check=False)
        agent_path().unlink(missing_ok=True)
    elif unit_path().exists():
        _run("systemctl", "--user", "disable", "--now", UNIT_NAME, check=False)
        unit_path().unlink(missing_ok=True)
        _run("systemctl", "--user", "daemon-reload", check=False)
    # O supervisor do Windows confere este arquivo e encerra o daemon quando ele some.
    config_file().unlink(missing_ok=True)
    return was_on


def registered() -> bool:
    if sys.platform == "win32":
        return _windows_registered()
    return (agent_path() if sys.platform == "darwin" else unit_path()).is_file()


def status() -> dict[str, Any]:
    config = load()
    on = registered() and config is not None
    return {
        "enabled": on,
        "repo": config.repo if on and config else None,
        "port": config.port if on and config else None,
        "command": cli_command("disable" if on else "enable"),
    }


def cli_command(action: str) -> str:
    """O comando para colar num terminal em qualquer pasta, sem ativar o ambiente virtual."""
    if sys.platform == "win32":
        python = "'" + _python().replace("'", "''") + "'"
        return f"& {python} -m repromend autostart {action}"
    return f"{shlex.quote(_python())} -m repromend autostart {action}"


# --- Supervisor (Windows) ---


def _open_log() -> Any:
    path = log_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.stat().st_size > MAX_LOG_BYTES:
        os.replace(path, path.with_suffix(".old.log"))
    return path.open("ab")


def _run_once(config: Config, poll_seconds: float) -> int | None:
    """Roda o daemon até ele sair. None: o início automático foi desligado ou mudou."""
    with _open_log() as log:
        process = subprocess.Popen(
            serve_command(config),
            cwd=Path.home(),
            env={**os.environ, AUTOSTARTED_ENV: "1", "PYTHONIOENCODING": "utf-8"},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            # Um console sem janela: o git e o docker que o daemon chama usam o mesmo, e
            # nenhuma janela de terminal pisca na tela.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        while process.poll() is None:
            if load() != config:
                process.terminate()
                process.wait(timeout=COMMAND_TIMEOUT_SECONDS)
                return None
            time.sleep(poll_seconds)
        return process.returncode


def supervise(
    run_once: Callable[[Config, float], int | None] = _run_once,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    poll_seconds: float = 1.0,
) -> None:
    """Mantém o daemon no ar. Sai quando ele é desligado ou cai várias vezes ao abrir."""
    crashes = 0
    while (config := load()) is not None:
        if is_answering(config.port):
            return  # já existe um daemon nessa porta: dois brigariam por ela
        started = clock()
        code = run_once(config, poll_seconds)
        if code == 0:
            return
        if code is None:
            continue
        crashes = crashes + 1 if clock() - started < QUICK_CRASH_SECONDS else 1
        if crashes >= MAX_QUICK_CRASHES:
            return
        sleep(min(MAX_WAIT_SECONDS, 5 * 2 ** (crashes - 1)))


if __name__ == "__main__":
    supervise()
