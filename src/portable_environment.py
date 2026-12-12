"""Load local API keys for the Windows portable entry points."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .runtime_context import portable_root


def is_embedded_python(executable: str) -> bool:
    root = portable_root()
    return root is not None and Path(executable).resolve() == root / ".runtime/python/python.exe"


def load_portable_keys(*, desktop: bool = False) -> set[str]:
    root = os.environ.get("THINKFLOW_PORTABLE_ROOT")
    if not root:
        return set()
    try:
        lines = (Path(root) / ".env").read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return set()
    names = set()
    for line in lines:
        name, sep, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not sep or not re.fullmatch(r"(?:[A-Z][A-Z0-9_]*_)?API_KEY", name):
            continue
        if desktop and name in {"THINKFLOW_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            os.environ[name] = value
            names.add(name)
    return {os.environ[name] for name in names}
