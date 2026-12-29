# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""Regressões da auditoria de segurança da 1.0 (cada teste falhava antes da correção)."""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from repromend.daemon import api
from repromend.daemon.sandbox import runner
from repromend.daemon.storage import EventStore
from repromend.schemas.events import ErrorEvent, RequestContext
from repromend.sdk.middleware import ReproMendMiddleware

TOKEN = "token-ficticio-de-teste"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmaWN0aWNpbyJ9.c2lnbmF0dXJlLWZha2U"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(api, "event_store", EventStore(tmp_path / "state"))
    monkeypatch.setenv("REPROMEND_TOKEN", TOKEN)
    return TestClient(api.app)


def _event(**overrides: Any) -> ErrorEvent:
    data: dict[str, Any] = {
        "event_id": "evt1",
        "fingerprint": "fp",
        "exception_type": "ValueError",
        "exception_message": "x",
        "culprit_file": "app/a.py",
        "culprit_function": "f",
        "frames": [],
        **overrides,
    }
    return ErrorEvent.model_validate(data)


# --- Sandbox ---


def test_sandbox_clone_shares_no_file_with_the_repository(tmp_path: Path) -> None:
    repo, workspace = tmp_path / "repo", tmp_path / "ws"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    author = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    for args in (["init", "-q"], ["add", "."], [*author, "commit", "-q", "-m", "base"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    validator = runner.SandboxRunner.__new__(runner.SandboxRunner)
    validator.repo_path = repo
    validator._prepare_workspace(workspace, "HEAD", {})

    objects = [p.relative_to(repo) for p in (repo / ".git/objects").rglob("*") if p.is_file()]
    assert objects
    copied = [path for path in objects if (workspace / path).is_file()]
    assert copied
    assert not [path for path in copied if os.path.samefile(repo / path, workspace / path)]


class _FakeDockerApi:
    def __init__(self, chunks: list[tuple[bytes | None, bytes | None]]) -> None:
        self.chunks = chunks

    def exec_create(self, container: str, cmd: list[str]) -> dict[str, str]:
        return {"Id": "e1"}

    def exec_start(self, exec_id: str, stream: bool, demux: bool) -> Iterator[Any]:
        assert stream and demux
        return iter(self.chunks)

    def exec_inspect(self, exec_id: str) -> dict[str, int]:
        return {"ExitCode": 3}


def test_sandbox_output_keeps_only_the_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "MAX_OUTPUT_BYTES", 10)
    chunks = [(b"a" * 7, None), (None, b"erro"), *[(b"b" * 7, None)] * 5, (b"fim", None)]
    container = type("C", (), {"id": "c1"})()
    container.client = type("D", (), {"api": _FakeDockerApi(chunks)})()
    assert runner.exec_tail(container, ["x"]) == (3, b"bbbbbbbfim", b"erro")


# --- API ---


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_api_map_is_not_public(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    ("method", "path"), [("PUT", "/api/settings"), ("POST", "/api/models"), ("POST", "/events")]
)
def test_large_body_is_refused_before_the_token_check(
    client: TestClient, method: str, path: str
) -> None:
    body = b"a" * (api.MAX_EVENT_BYTES + 1)
    assert client.request(method, path, content=body).status_code == 413
    # Sem Content-Length (chunked), o tamanho só apareceria depois de ler tudo.
    assert client.request(method, path, content=iter([b"{", b"}"])).status_code == 411


def test_small_requests_still_reach_the_token_check(client: TestClient) -> None:
    assert client.put("/api/settings", json={}).status_code == 401
    assert client.delete("/api/cooldowns").status_code == 401


def test_incident_list_limit_is_bounded(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []

    def fake(limit: int) -> list[Any]:
        asked.append(limit)
        return []

    monkeypatch.setattr(api.event_store, "list_recent_outcomes", fake)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    for limit in (-1, 999_999_999, 20):
        assert client.get(f"/incidents?limit={limit}", headers=headers).status_code == 200
    assert asked == [1, 200, 20]


def test_scope_error_is_saved_without_secrets(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_: Path) -> None:
        raise ValueError("sandbox.env: postgresql://app:senha-ficticia@db.example/x")

    monkeypatch.setattr(api, "load_scope_config", broken)
    api._dispatch(_event())
    [entry] = api.event_store.read_progress("evt1")
    assert "senha-ficticia" not in entry["message"]
    assert "db.example" in entry["message"]


# --- Token no caminho da URL ---


def test_token_in_the_request_path_is_redacted_by_sdk_and_daemon() -> None:
    middleware = ReproMendMiddleware(app=None)  # type: ignore[arg-type]
    scope = {"type": "http", "method": "GET", "path": f"/convite/{JWT}", "headers": []}
    sent = middleware._build_event(ValueError("x"), scope, b"")
    assert sent.request is not None
    assert sent.request.path == "/convite/[REDACTED]"

    raw = _event(request=RequestContext(method="GET", path=f"/convite/{JWT}").model_dump())
    saved = api.sanitize_incoming_event(raw)
    assert saved.request is not None
    assert saved.request.path == "/convite/[REDACTED]"
