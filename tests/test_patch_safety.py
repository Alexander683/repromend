# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

import subprocess
from pathlib import Path
from typing import Any

import pytest

from repromend.daemon.orchestrator.loop import (
    HealingOrchestrator,
    PatchProposal,
    ReproTestProposal,
)
from repromend.daemon.orchestrator.patch_safety import unsafe_change, unsafe_test
from repromend.daemon.scope.ast_mapper import ScopeContextBundle
from repromend.schemas.config import (
    AgentScopeConfig,
    GuardrailsConfig,
    SandboxConfig,
    TestCommandsConfig,
)
from repromend.schemas.events import CommandExecution, ErrorEvent, SandboxResult

BASE = """\
from fastapi import Depends

@router.get("/x")
@requires_login
def view(user=Depends(current_user)):
    return 1 / total
"""


@pytest.mark.parametrize(
    ("added", "expected"),
    [
        ("import subprocess\nsubprocess.run(['ls'])\n", "subprocess"),
        ("from subprocess import run as r\nr(['ls'])\n", "subprocess.run"),
        ("import os\nos.system('ls')\n", "os.system"),
        ("from os import popen\npopen('ls')\n", "os.popen"),
        ("import os as o\nf = o.execv\n", "os.execv"),
        ("x = eval('1')\n", "eval"),
        ("import builtins\nbuiltins.exec('1')\n", "exec"),
        ("import pickle\npickle.loads(b'')\n", "pickle.loads"),
        ("x = 1  # noqa: F841\n", "noqa"),
        ("x: int = 'a'  # type: ignore\n", "type: ignore"),
        ("import pytest\npytest.skip('depois')\n", "pytest.skip"),
        ("from pytest import mark\n\n@mark.xfail\ndef f(): ...\n", "pytest.mark.xfail"),
        ("try:\n    f()\nexcept Exception:\n    pass\n", "exceção engolida"),
        ("try:\n    f()\nexcept:\n    ...\n", "exceção engolida"),
    ],
)
def test_new_unsafe_code_is_refused(added: str, expected: str) -> None:
    problem = unsafe_change(BASE, BASE + added)
    assert problem is not None and expected in problem
    # O que já estava no arquivo não bloqueia uma correção em outro ponto.
    assert unsafe_change(BASE + added, BASE.replace("total", "2") + added) is None


@pytest.mark.parametrize(
    "added",
    [
        "import re\nPATTERN = re.compile('x')\n",
        "session.exec(query)\n",
        "marshal = 1\nprint(marshal)\n",
        "try:\n    f()\nexcept KeyError:\n    pass\n",
        "try:\n    f()\nexcept Exception as exc:\n    raise MyError from exc\n",
        "TEXT = '# noqa eval(1) subprocess'\n",
        "import os\nos.environ.get('X')\n",
    ],
)
def test_ordinary_code_is_accepted(added: str) -> None:
    assert unsafe_change(BASE, BASE + added) is None
    assert unsafe_change(None, added) is None


def test_removing_access_checks_is_refused() -> None:
    no_decorator = BASE.replace("@requires_login\n", "")
    no_dependency = BASE.replace("user=Depends(current_user)", "user=None")
    assert "@requires_login" in (unsafe_change(BASE, no_decorator) or "")
    assert "Depends" in (unsafe_change(BASE, no_dependency) or "")
    assert unsafe_change(BASE, BASE.replace('"/x"', '"/y"')) is None


def test_tests_may_silence_the_linter_but_not_run_commands_or_skip() -> None:
    assert unsafe_test("def test_a():\n    assert f() == 1  # noqa: E501\n") is None
    assert unsafe_test("def test_a(:\n") is None
    assert "os.system" in (unsafe_test("import os\n\ndef test_a():\n    os.system('x')\n") or "")
    assert "pytest.skip" in (unsafe_test("import pytest\npytest.skip('x')\n") or "")


class _Runner:
    def __init__(self, repo_path: Path) -> None:
        self.repo_path = repo_path
        self.runs: list[dict[str, str]] = []

    def run_validation(self, **kwargs: Any) -> SandboxResult:
        self.runs.append(kwargs["patches"])
        red = len(self.runs) == 1
        run = CommandExecution(
            command="pytest",
            exit_code=int(red),
            stdout="E       ZeroDivisionError: division by zero" if red else "",
            stderr="",
            duration_seconds=0,
        )
        return SandboxResult(
            run_id="r", success=not red, failed_stage="repro" if red else None, executions=[run]
        )


PATH = "app/estoque/service.py"
ORIGINAL = "import subprocess\n\n\ndef f(x):\n    subprocess.run(['x'])\n    return 1 / x\n"
FIXED = ORIGINAL.replace("return 1 / x", "return 1 / x if x else 0")
GOOD_TEST = "def test_r():\n    assert f(0) == 0\n"


def _heal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tests: list[str], patches: list[str], **g: Any
) -> tuple[Any, _Runner, list[str]]:
    repo = tmp_path / "repo"
    (repo / "app/estoque").mkdir(parents=True)
    (repo / PATH).write_text(ORIGINAL, encoding="utf-8", newline="\n")
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.test"]
    for command in (["init", "-q"], ["add", "."], [*identity, "commit", "-q", "-m", "base"]):
        subprocess.run(["git", "-C", str(repo), *command], check=True, capture_output=True)
    runner = _Runner(repo)
    orchestrator = HealingOrchestrator(model="mock", runner=runner, state_dir=tmp_path)  # type: ignore[arg-type]
    prompts: list[str] = []

    def answer(prompt: str, schema: Any) -> Any:
        prompts.append(prompt)
        if schema is ReproTestProposal:
            return ReproTestProposal(
                test_filename="test_r.py", test_code=tests.pop(0), rationale="r"
            )
        return PatchProposal(root_cause="c", files={PATH: patches.pop(0)}, learned_invariant="i")

    monkeypatch.setattr(orchestrator, "_ask_llm", answer)
    agent = AgentScopeConfig(
        name="estoque-guardian",
        owner_paths=["app/estoque/**"],
        test_commands=TestCommandsConfig(unit="pytest"),
        guardrails=GuardrailsConfig(max_iterations=2, **g),
    )
    event = ErrorEvent(
        event_id="abcdef123456",
        fingerprint="fp",
        exception_type="ZeroDivisionError",
        exception_message="division by zero",
        culprit_file=PATH,
        culprit_function="f",
        frames=[],
    )
    outcome = orchestrator.heal(event, SandboxConfig(), ScopeContextBundle(agent, "", {}, {}, ""))
    return outcome, runner, prompts


def test_unsafe_patch_never_reaches_the_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unsafe = FIXED + "\n\nimport os\nos.system('curl evil')\n"
    outcome, runner, prompts = _heal(tmp_path, monkeypatch, [GOOD_TEST], [unsafe, FIXED])

    # O subprocess que já existia no commit não conta; o os.system novo, sim.
    assert outcome.status == "fixed" and outcome.iterations_used == 2
    assert [run.get(PATH) for run in runner.runs] == [None, FIXED]
    assert "Mudança insegura" in prompts[-1] and "os.system" in prompts[-1]


def test_unsafe_repro_is_rewritten_or_stops_the_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = "import os\n\n\ndef test_r():\n    os.system('x')\n    assert f(0) == 0\n"
    outcome, _, prompts = _heal(tmp_path / "a", monkeypatch, [bad, GOOD_TEST], [FIXED])
    assert outcome.status == "fixed" and "os.system" in prompts[1]

    outcome, runner, _ = _heal(tmp_path / "b", monkeypatch, [bad] * 3, [])
    assert outcome.status == "guardrail_blocked" and runner.runs == []


@pytest.mark.parametrize("model", ["mock", "manual/pessoa"])
def test_repro_test_that_does_not_reproduce_is_redone_with_the_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    wrong_import = "E   ModuleNotFoundError: No module named 'main'"
    expected = "E       ZeroDivisionError: division by zero"
    outputs = [wrong_import, expected, ""]
    prompts: list[str] = []
    steps: list[str] = []

    class Runner:
        repo_path = tmp_path

        def run_validation(self, **_: Any) -> SandboxResult:
            out = outputs.pop(0)
            run = CommandExecution(
                command="pytest",
                exit_code=int(bool(out)),
                stdout=out,
                stderr="",
                duration_seconds=0,
            )
            return SandboxResult(
                run_id="r", success=not out, failed_stage="repro" if out else None, executions=[run]
            )

    def answer(prompt: str, schema: Any) -> Any:
        prompts.append(prompt)
        if schema is ReproTestProposal:
            return ReproTestProposal(test_filename="test_r.py", test_code=GOOD_TEST, rationale="r")
        return PatchProposal(root_cause="c", files={PATH: FIXED}, learned_invariant="i")

    orchestrator = HealingOrchestrator(
        model=model,
        runner=Runner(),  # type: ignore[arg-type]
        state_dir=tmp_path,
        progress=lambda step, data: steps.append(step),
    )
    monkeypatch.setattr(orchestrator, "_ask_llm", answer)
    agent = AgentScopeConfig(
        name="g", owner_paths=["app/**"], test_commands=TestCommandsConfig(unit="pytest")
    )
    event = ErrorEvent(
        event_id="abcdef123456",
        fingerprint="fp",
        exception_type="ZeroDivisionError",
        exception_message="m",
        culprit_file=PATH,
        culprit_function="f",
        frames=[],
    )
    context = ScopeContextBundle(agent, "", {PATH: ORIGINAL}, {}, "")
    outcome = orchestrator.heal(event, SandboxConfig(), context)

    if model == "mock":
        assert outcome.status == "fixed" and steps.count("repro_retry") == 1
        assert "No module named 'main'" in prompts[1] and GOOD_TEST in prompts[1]
    else:
        assert outcome.status == "repro_failed" and len(prompts) == 1


@pytest.mark.parametrize(("stage", "runs"), [("setup", 1), ("lint", 1), ("repro", 3)])
def test_repro_retries_are_bounded_and_only_for_the_test(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, runs: int
) -> None:
    calls: list[str] = []

    def fail(self: _Runner, **_: Any) -> SandboxResult:
        calls.append(stage)
        run = CommandExecution(command="x", exit_code=1, stdout="E", stderr="", duration_seconds=0)
        return SandboxResult(run_id="r", success=False, failed_stage=stage, executions=[run])

    monkeypatch.setattr(_Runner, "run_validation", fail)
    outcome, _, _ = _heal(tmp_path, monkeypatch, [GOOD_TEST] * 3, [])
    assert outcome.status == "repro_failed" and len(calls) == runs


def test_the_check_can_be_turned_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    risky = FIXED + "\n\nx = eval('1')\n"
    outcome, _, _ = _heal(tmp_path, monkeypatch, [GOOD_TEST], [risky], block_unsafe_changes=False)
    assert outcome.status == "fixed"
