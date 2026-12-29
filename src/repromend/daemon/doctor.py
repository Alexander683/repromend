# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""`repromend doctor`: confere a instalação antes do primeiro incidente.

Não chama o modelo (gastaria tokens) e nunca mostra chave nem token, só se existem.
"""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import docker
from docker.errors import DockerException, ImageNotFound

from repromend.daemon.git_repo import list_files, resolve_commit
from repromend.daemon.orchestrator.manual_llm import is_manual_model
from repromend.daemon.preflight import repo_problem
from repromend.daemon.settings import SettingsStore, provider_key_env
from repromend.schemas.config import ScopeFileConfig, load_scope_config

DOCKER_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    action: str = ""


def _docker_client() -> Any:
    return docker.from_env(timeout=DOCKER_TIMEOUT_SECONDS)


def _repo_checks(repo_path: Path, scope_file: Path) -> tuple[list[Check], ScopeFileConfig | None]:
    problem = repo_problem(repo_path, scope_file)
    if problem:
        return [Check("Aplicação", False, problem["message"], problem["action"])], None
    config = load_scope_config(scope_file)
    checks = [
        Check("Aplicação", True, str(repo_path)),
        Check("agent-scope.yaml", True, f"{len(config.agents)} agente(s)"),
    ]
    try:
        files = list_files(repo_path, resolve_commit(repo_path, "HEAD", "HEAD"))
    except (OSError, ValueError, subprocess.SubprocessError):
        action = "A sandbox clona um commit: rode git add e git commit na aplicação."
        return [*checks, Check("Commit", False, "O repositório não tem commit.", action)], config
    checks.append(Check("Commit", True, f"{len(files)} arquivo(s) no commit atual"))
    for agent in config.agents:
        empty = [
            pattern
            for pattern in agent.owner_paths
            if not any(fnmatch(path, pattern) for path in files)
        ]
        if empty:
            checks.append(
                Check(
                    f"Agente {agent.name}",
                    False,
                    f"owner_paths sem nenhum arquivo no commit: {', '.join(empty)}",
                    "Corrija o caminho no agent-scope.yaml, ou faça commit dos arquivos.",
                )
            )
        else:
            checks.append(Check(f"Agente {agent.name}", True, ", ".join(agent.owner_paths)))
    return checks, config


def _docker_checks(config: ScopeFileConfig | None, connect: Callable[[], Any]) -> list[Check]:
    try:
        client = connect()
        client.ping()
    except (DockerException, OSError):
        action = "Abra o Docker Desktop (ou inicie o serviço docker) e tente de novo."
        return [Check("Docker", False, "O Docker não respondeu.", action)]
    checks = [Check("Docker", True, "respondendo")]
    if config is None:
        return checks
    image = config.sandbox.base_image
    try:
        client.images.get(image)
    except ImageNotFound:
        action = (
            f"Monte com docker build -t {image} -f <seu Dockerfile> . "
            f"ou baixe com docker pull {image}."
        )
        checks.append(Check("Imagem da sandbox", False, f"{image} não existe aqui.", action))
    except (DockerException, OSError) as exc:
        detail = f"Não deu para consultar {image}: {type(exc).__name__}"
        checks.append(Check("Imagem da sandbox", False, detail, "Veja o estado do Docker."))
    else:
        checks.append(Check("Imagem da sandbox", True, image))
    return checks


def _model_check(settings: SettingsStore) -> Check:
    model = settings.get("llm_model")
    if not model:
        action = "Defina LLM_MODEL ou escolha um modelo em Conexões, no painel."
        return Check("Modelo", False, "Nenhum modelo configurado.", action)
    if is_manual_model(model):
        return Check("Modelo", True, f"{model} (modo manual, sem chave)")
    key_env = provider_key_env(model)
    if key_env is None:
        return Check("Modelo", True, f"{model} (este provedor pode não precisar de chave)")
    if settings.get("llm_api_key"):
        return Check("Modelo", True, f"{model} (chave definida)")
    return Check(
        "Modelo",
        False,
        f"{model} está sem chave.",
        f"Defina {key_env} ou salve a chave em Conexões, no painel.",
    )


def run_checks(
    repo_path: Path,
    scope_file: Path,
    settings: SettingsStore,
    connect: Callable[[], Any] = _docker_client,
) -> list[Check]:
    checks, config = _repo_checks(repo_path, scope_file)
    return [*checks, *_docker_checks(config, connect), _model_check(settings)]
