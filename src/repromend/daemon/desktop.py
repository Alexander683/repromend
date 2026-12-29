# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""Notificações no computador em que o daemon roda, sem webhook nem integração.

Usa o que cada sistema já traz: as notificações do Windows (pelo PowerShell), o `osascript`
no macOS e o `notify-send` no Linux. O texto do erro é dado de fora: ele vai por variável de
ambiente ou como argumento separado, nunca dentro do código de um script.

Num container ou num servidor sem área de trabalho não há onde mostrar: `problem()` diz
isso, e o ciclo segue igual.
"""

import base64
import html
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

SETTING_ENV = "REPROMEND_DESKTOP_NOTIFICATIONS"
# Endereço do daemon nesta máquina (definido por `repromend serve`): é o que abre no clique.
LOCAL_URL_ENV = "REPROMEND_LOCAL_URL"
TIMEOUT_SECONDS = 15
MAX_TITLE_CHARS = 120
MAX_TEXT_CHARS = 240

# De onde vem a preferência: o ambiente, ou o painel (ver alerts.use_lookup).
_lookup: Callable[[str], str | None] = os.getenv


def use_lookup(lookup: Callable[[str], str | None]) -> None:
    global _lookup
    _lookup = lookup


# A chave AppUserModelId é por usuário e só dá o nome "ReproMend" ao aviso: sem ela, ele
# apareceria como "Windows PowerShell".
_WINDOWS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$key = 'HKCU:\Software\Classes\AppUserModelId\ReproMend'
if (-not (Test-Path $key)) {
  New-Item -Path $key -Force | Out-Null
  New-ItemProperty -Path $key -Name DisplayName -Value 'ReproMend' -Force | Out-Null
}
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType = WindowsRuntime]
$e = { param($t) [System.Security.SecurityElement]::Escape($t) }
$open = ''
if ($env:REPROMEND_TOAST_LINK) {
  $open = ' activationType="protocol" launch="' + (& $e $env:REPROMEND_TOAST_LINK) + '"'
}
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml('<toast' + $open + '><visual><binding template="ToastGeneric"><text>' +
  (& $e $env:REPROMEND_TOAST_TITLE) + '</text><text>' + (& $e $env:REPROMEND_TOAST_TEXT) +
  '</text></binding></visual></toast>')
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('ReproMend').Show($toast)
"""  # noqa: E501
_MAC_SCRIPT = (
    "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
)


def mode() -> str:
    """`results` (padrão: o desfecho de cada incidente), `all` (também o começo) ou `off`."""
    value = (_lookup(SETTING_ENV) or "results").strip().lower()
    return value if value in ("all", "off") else "results"


def problem() -> str | None:
    """Por que não dá para notificar nesta máquina, ou None."""
    if Path("/.dockerenv").exists():
        return "O daemon roda num container, sem acesso à área de trabalho."
    if sys.platform == "win32":
        return None if shutil.which("powershell") else "O PowerShell não foi encontrado."
    if sys.platform == "darwin":
        return None if shutil.which("osascript") else "O osascript não foi encontrado."
    if not shutil.which("notify-send"):
        return "Instale o notify-send (pacote libnotify-bin ou libnotify)."
    if not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        return "Não há área de trabalho nesta sessão."
    return None


def _clean(text: str, limit: int) -> str:
    """Uma linha, sem caracteres de controle (inválidos no XML do Windows)."""
    flat = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _command(title: str, text: str, link: str | None) -> tuple[list[str], dict[str, str]]:
    if sys.platform == "win32":
        script = base64.b64encode(_WINDOWS_SCRIPT.encode("utf-16-le")).decode("ascii")
        return (
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", script],
            {
                "REPROMEND_TOAST_TITLE": title,
                "REPROMEND_TOAST_TEXT": text,
                "REPROMEND_TOAST_LINK": link or "",
            },
        )
    if sys.platform == "darwin":
        return ["osascript", "-e", _MAC_SCRIPT, title, text], {}
    # O corpo do notify-send aceita marcação (<b>, <a href>): vai escapado.
    return ["notify-send", "--app-name=ReproMend", "--", title, html.escape(text)], {}


def send(title: str, text: str, link: str | None = None) -> tuple[bool, str]:
    """Mostra um aviso e devolve (deu certo, o que aconteceu)."""
    reason = problem()
    if reason:
        return False, reason
    if link and not link.startswith(("http://", "https://")):
        link = None
    command, extra = _command(_clean(title, MAX_TITLE_CHARS), _clean(text, MAX_TEXT_CHARS), link)
    try:
        result = subprocess.run(
            command,
            env={**os.environ, **extra},
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
            # Sem isto, uma janela de terminal pisca na tela no Windows.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"o sistema não mostrou o aviso: {type(exc).__name__}"
    if result.returncode != 0:
        return False, f"o sistema recusou o aviso (código {result.returncode})"
    return True, "enviada"


def _incident_link(event_id: str) -> str | None:
    base = (os.getenv(LOCAL_URL_ENV) or "").strip().rstrip("/")
    return f"{base}/ui?incident={event_id}" if base else None


def _in_background(title: str, text: str, link: str | None) -> None:
    # Abrir o PowerShell leva cerca de um segundo: o ciclo não espera por isso.
    threading.Thread(
        target=send, args=(title, text, link), name="repromend-notify", daemon=True
    ).start()


def notify_result(payload: dict[str, Any]) -> None:
    """O desfecho de um incidente, a partir do mesmo conteúdo do alerta por webhook."""
    if mode() == "off" or problem():
        return
    incident = payload.get("incident") or {}
    lines = [str(incident.get("culprit") or ""), str(payload.get("action") or "")]
    link = payload.get("pr_url") or _incident_link(str(incident.get("event_id") or ""))
    _in_background(
        str(payload.get("title") or "ReproMend"), " · ".join(line for line in lines if line), link
    )


def notify_started(event_id: str, exception_type: str, culprit: str) -> None:
    if mode() != "all" or problem():
        return
    _in_background(
        f"Erro recebido: {exception_type}",
        f"{culprit} · o ciclo de correção começou.",
        _incident_link(event_id),
    )
