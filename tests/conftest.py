# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.
"""Travas que valem para a suíte inteira."""

import os
import sys
from pathlib import Path

import litellm
import pytest

from repromend.daemon import autostart, desktop, workspace
from repromend.daemon.webhook_log import WebhookLog


@pytest.fixture(autouse=True)
def _no_real_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    # Um teste que chegue ao modelo de verdade faria chamada paga pela rede quando houver
    # chave no ambiente. Quem precisa do modelo troca `completion` por um dublê.
    def _blocked(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Teste tentou chamar o modelo de verdade; use um dublê.")

    monkeypatch.setattr(litellm, "completion", _blocked)


@pytest.fixture(autouse=True)
def _no_real_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    # Nenhum teste mostra aviso na tela nem muda o login de quem roda a suíte. Quem testa
    # estas partes troca `subprocess.run` e as funções do sistema por dublês.
    def _blocked(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Teste tentou mexer no sistema de verdade; use um dublê.")

    monkeypatch.setattr(desktop, "problem", lambda: "Desligado nos testes.")
    for name in ("_windows_enable", "_windows_disable", "_windows_start", "_run"):
        monkeypatch.setattr(autostart, name, _blocked)
    monkeypatch.setattr(autostart, "registered", lambda: False)


@pytest.fixture(autouse=True)
def _isolated_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    # `serve` guarda a última aplicação na pasta da pessoa e define as duas variáveis no
    # processo: nenhum teste pode mexer nas de quem roda a suíte nem nas do teste seguinte.
    folder: Path = tmp_path_factory.mktemp("memoria")
    monkeypatch.setattr(workspace, "memory_file", lambda: folder / "apps.json")
    # O registro de webhooks nasce apontando para a pasta de estado de quem roda a suíte.
    # Só quando o teste já carregou a API: importá-la aqui criaria a pasta de verdade.
    api = sys.modules.get("repromend.daemon.api")
    if api is not None:
        monkeypatch.setattr(api, "webhook_log", WebhookLog(folder / "webhooks.json"))
    for name in (workspace.REPO_ENV, workspace.STATE_ENV):
        monkeypatch.setenv(name, os.getenv(name, ""))
        monkeypatch.delenv(name)
