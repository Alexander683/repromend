# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""Recusa o que um patch do modelo acrescenta de perigoso ou de enganoso.

O patch e o teste de regressão vão para um PR, e a CI do projeto pode rodá-los antes de alguém
ler. Uma mensagem de erro com instruções escondidas (prompt injection) poderia chegar até lá, e
um modelo com pressa pode "corrigir" desligando a checagem que reclamou.

Só conta o que é novo: código que já estava no arquivo não bloqueia. É uma camada a mais, não
uma fronteira de segurança: quem isola a execução é a sandbox, e quem aprova é uma pessoa.
"""

import ast
import io
import re
import tokenize
from collections import Counter

_DANGEROUS_BUILTINS = {"eval", "exec", "compile", "__import__", "__builtins__"}
_DANGEROUS_MODULES = {"subprocess", "ctypes", "pty", "marshal"}
_DANGEROUS_OS = re.compile(r"os\.(system|popen|exec\w+|spawn\w+|posix_spawn\w*|fork\w*)")
_DANGEROUS_CALLS = {
    "pickle.load",
    "pickle.loads",
    "importlib.import_module",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
}
_SKIPS = re.compile(
    r"(pytest\.)?(mark\.)?(skip|skipif|xfail|importorskip)|unittest\.(skip\w*|expectedFailure)"
)
_SILENCERS = re.compile(
    r"#\s*(noqa|type:\s*ignore|nosec|pragma:\s*no\s*cover|pylint:\s*disable|mypy:|ruff:\s*noqa)",
    re.IGNORECASE,
)
_AUTH_DEPENDENCIES = {"Depends", "Security"}


def _imports(tree: ast.AST) -> dict[str, str]:
    """Nome usado no arquivo -> nome completo (`from os import system as s` -> os.system)."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name if alias.asname else alias.name.split(".")[0]
                names[alias.asname or name] = name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _dotted(node: ast.AST, names: dict[str, str]) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    if node.id not in names and node.id in _DANGEROUS_MODULES:
        return ""  # variável com o nome de um módulo que o arquivo não importa
    return ".".join([names.get(node.id, node.id), *reversed(parts)])


def _is_dangerous(name: str) -> bool:
    return (
        name.removeprefix("builtins.") in _DANGEROUS_BUILTINS
        or name.split(".")[0] in _DANGEROUS_MODULES
        or name in _DANGEROUS_CALLS
        or _DANGEROUS_OS.fullmatch(name) is not None
    )


def _swallows(handler: ast.ExceptHandler, names: dict[str, str]) -> bool:
    """`except Exception: pass`: esconde o erro em vez de tratá-lo."""
    caught = "" if handler.type is None else _dotted(handler.type, names)
    if handler.type is not None and caught not in {"Exception", "BaseException"}:
        return False
    return all(
        isinstance(node, ast.Pass | ast.Continue)
        or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
        for node in handler.body
    )


def _comments(code: str) -> list[str]:
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))
    except (tokenize.TokenError, SyntaxError):
        return []
    return [token.string for token in tokens if token.type == tokenize.COMMENT]


def _findings(code: str) -> Counter[str]:
    """O que o arquivo tem de arriscado, com quantas vezes aparece."""
    found: Counter[str] = Counter()
    tree = ast.parse(code)
    names = _imports(tree)
    for full_name in names.values():
        # Também pega `from subprocess import run`, `from os import system` e afins.
        if _is_dangerous(full_name):
            found[f"importação perigosa: {full_name}"] += 1
        if _SKIPS.fullmatch(full_name):
            found[f"teste desligado: {full_name}"] += 1
    for node in ast.walk(tree):
        if isinstance(node, ast.Name | ast.Attribute):
            name = _dotted(node, names)
            # O nome, e não só a chamada: `f = eval` e `map(os.system, x)` também executam.
            if _is_dangerous(name):
                found[f"chamada perigosa: {name}"] += 1
            elif _SKIPS.fullmatch(name) and "." in name:
                found[f"teste desligado: {name}"] += 1
        elif isinstance(node, ast.ExceptHandler) and _swallows(node, names):
            found["exceção engolida: except genérico que só ignora o erro"] += 1
    for comment in _comments(code):
        match = _SILENCERS.search(comment)
        if match:
            found[f"checagem silenciada: {match.group(0)}"] += 1
    return found


def _functions(code: str) -> dict[str, tuple[Counter[str], int]]:
    """Função ou classe -> decoradores e quantas dependências (`Depends`, `Security`) ela pede."""
    result: dict[str, tuple[Counter[str], int]] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                visit(child, prefix)
                continue
            name = f"{prefix}{child.name}"
            decorators = Counter(
                _dotted(d.func if isinstance(d, ast.Call) else d, {}) for d in child.decorator_list
            )
            declared: list[ast.AST] = list(child.decorator_list)
            if not isinstance(child, ast.ClassDef):
                declared.append(child.args)
            dependencies = sum(
                isinstance(call, ast.Call)
                and _dotted(call.func, {}).split(".")[-1] in _AUTH_DEPENDENCIES
                for part in declared
                for call in ast.walk(part)
            )
            result[name] = (decorators, dependencies)
            visit(child, f"{name}.")

    visit(ast.parse(code), "")
    return result


def unsafe_test(code: str) -> str | None:
    """O que o teste de reprodução tem de perigoso ou que o desligaria, ou None.

    Um `# noqa` num teste não esconde bug: aqui só contam execução de comandos e testes pulados.
    """
    try:
        found = _findings(code)
    except (SyntaxError, ValueError, RecursionError):
        return None
    serious = [name for name in found if "perigosa" in name or name.startswith("teste desligado")]
    return min(serious, default=None)


def unsafe_change(before: str | None, after: str) -> str | None:
    """O primeiro problema que `after` acrescenta em relação a `before`, ou None.

    `before` é None num arquivo novo. Python que não compila passa: outra checagem o recusa.
    """
    try:
        new = _findings(after)
        new_functions = _functions(after)
    except (SyntaxError, ValueError, RecursionError):
        return None
    try:
        old = _findings(before or "")
        old_functions = _functions(before or "")
    except (SyntaxError, ValueError, RecursionError):
        old, old_functions = Counter(), {}

    added = new - old
    if added:
        return sorted(added)[0]
    for name, (decorators, dependencies) in old_functions.items():
        if name not in new_functions:
            continue
        kept, kept_dependencies = new_functions[name]
        removed = decorators - kept
        if removed:
            return f"decorador removido de {name}: @{sorted(removed)[0]}"
        if kept_dependencies < dependencies:
            return f"dependência (Depends/Security) removida de {name}"
    return None
