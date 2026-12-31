"""Deterministic architecture and contract guard tests for Citeline."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import yaml

from citeline.produce.scriptwriter import VideoScript

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src" / "citeline"

# Matches machine-local/personal Windows absolute paths (e.g., C:\Users\..., D:\ai_models\..., D:\anaconda3\...).
# Excludes standard OS shared directories (C:\Windows\..., C:\Program Files...) and regex patterns like `I:\s`.
_WIN_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?!s\b)[^\s\"'`<>|*?]+")
_ALLOWED_OS_PREFIXES = (
    "c:/windows/",
    "c:/program files",
)


def _is_allowed_os_path(value: str, start_idx: int) -> bool:
    norm = value[start_idx:].replace("\\", "/").lower()
    return norm.startswith(_ALLOWED_OS_PREFIXES)


def _iter_non_docstring_string_literals(tree: ast.AST) -> list[tuple[int, str]]:
    """Collect string literal constants from AST, excluding module/class/function docstrings."""
    docstring_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                docstring_nodes.add(id(node.body[0].value))

    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_nodes:
            found.append((getattr(node, "lineno", 0), node.value))
    return found


def test_no_hardcoded_local_absolute_paths_in_src() -> None:
    """Fail if any module under src/citeline/ embeds a machine-local Windows absolute path literal."""
    violations: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for lineno, value in _iter_non_docstring_string_literals(tree):
            for match in _WIN_ABS_PATH_RE.finditer(value):
                matched = match.group(0)
                if not _is_allowed_os_path(value, match.start()):
                    rel = py_file.relative_to(REPO_ROOT).as_posix()
                    violations.append(f"{rel}:{lineno}: {matched!r}")

    assert not violations, (
        "Found hardcoded local Windows absolute paths in src/citeline/ "
        "(use env vars or config instead):\n" + "\n".join(violations)
    )


def test_script_example_contract_compatible() -> None:
    """Ensure docs/script_example.json remains valid against the current VideoScript schema."""
    example_path = REPO_ROOT / "docs" / "script_example.json"
    data = json.loads(example_path.read_text(encoding="utf-8"))
    script = VideoScript.model_validate(data)
    assert len(script.chapters) >= 1
    assert len(script.lines) >= 1


def test_pronunciation_dict_yaml_valid() -> None:
    """Ensure config/tts_pronunciation.yaml parses cleanly with non-empty replacements and watchwords."""
    dict_path = REPO_ROOT / "config" / "tts_pronunciation.yaml"
    data = yaml.safe_load(dict_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    replacements = data.get("replacements")
    watchwords = data.get("watchwords")
    assert isinstance(replacements, dict) and len(replacements) > 0
    assert all(isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip() for k, v in replacements.items())
    assert isinstance(watchwords, list) and len(watchwords) > 0
    assert all(isinstance(w, str) and w.strip() for w in watchwords)


def _is_pipe_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Name) and node.id == "PIPE":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "PIPE":
        return True
    return False


def test_no_unbuffered_ffmpeg_stderr_pipe_in_src() -> None:
    """Fail if any Popen call sets BOTH stdin=PIPE and stderr=PIPE (FFmpeg deadlock hazard)."""
    violations: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            is_popen = (isinstance(func, ast.Name) and func.id == "Popen") or (
                isinstance(func, ast.Attribute) and func.attr == "Popen"
            )
            if not is_popen:
                continue
            kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}
            stdin_val = kw_map.get("stdin")
            stderr_val = kw_map.get("stderr")
            if stdin_val is not None and stderr_val is not None and _is_pipe_expr(stdin_val) and _is_pipe_expr(stderr_val):
                rel = py_file.relative_to(REPO_ROOT).as_posix()
                violations.append(f"{rel}:{getattr(node, 'lineno', 0)}: Popen(stdin=PIPE, stderr=PIPE)")

    assert not violations, (
        "Found dangerous Popen(stdin=PIPE, stderr=PIPE) call(s) in src/citeline/ "
        "(redirect stderr to a file or DEVNULL when feeding stdin frames):\n" + "\n".join(violations)
    )
