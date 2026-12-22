"""Read-only access to the source tree that the support agents may learn from.

This is the only module that touches the filesystem for the code-support
pipeline. It exposes two operations, listing candidate files and reading one
of them. There is no write, delete, rename or chmod method, and every file is
opened in binary read mode.

Refusals, all enforced here and not left to callers:
  - anything outside the configured root, including via symlinks;
  - symlinks of any kind (they are not followed, so they cannot be used to
    reach files outside the root);
  - files that look like secret material (.env*, private keys, keystores,
    files whose name contains "secret");
  - files above a size cap, which keeps one generated file from dominating
    the index.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

__all__ = ["CodeAccessError", "ReadOnlyCodeRoot", "SourceFile",
           "DEFAULT_INCLUDE", "DEFAULT_SUFFIXES", "MAX_FILE_BYTES"]

# Code only. Markdown, the help-center corpus and every other doc is excluded
# on purpose: answers must come from the code itself, not from prose about it.
DEFAULT_INCLUDE: tuple[str, ...] = ("app",)
DEFAULT_SUFFIXES: tuple[str, ...] = (".py",)
MAX_FILE_BYTES = 400_000

_DENY_NAME = re.compile(
    r"^\.env"
    r"|\.(pem|key|p12|pfx|jks|keystore)$"
    r"|^id_(rsa|ed25519|ecdsa)"
    r"|(^|[_.-])secrets?\.",
    re.IGNORECASE,
)
_SKIP_DIRS = frozenset({"__pycache__", ".git", "node_modules", ".venv", "venv"})


class CodeAccessError(Exception):
    """A path was refused: outside the root, denied, symlinked, or too large."""


@dataclass(frozen=True)
class SourceFile:
    rel_path: str  # POSIX separators, relative to the root
    size: int


class ReadOnlyCodeRoot:
    """A read-only view of a source tree rooted at `root`."""

    def __init__(
        self,
        root: Path | str,
        include: tuple[str, ...] = DEFAULT_INCLUDE,
        suffixes: tuple[str, ...] = DEFAULT_SUFFIXES,
        max_bytes: int = MAX_FILE_BYTES,
    ) -> None:
        try:
            resolved = Path(root).resolve(strict=True)
        except OSError as exc:
            raise CodeAccessError(f"root does not exist: {root}") from exc
        if not resolved.is_dir():
            raise CodeAccessError(f"root is not a directory: {root}")
        self._root = resolved
        self._include = tuple(include)
        self._suffixes = tuple(suffixes)
        self._max_bytes = max_bytes

    @property
    def root(self) -> Path:
        return self._root

    def files(self) -> list[SourceFile]:
        """Every readable candidate file, sorted by path. Never follows symlinks."""
        found: list[SourceFile] = []
        for base in self._include:
            top = self._root / base
            if top.is_symlink() or not top.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
                for name in sorted(filenames):
                    candidate = self._candidate(Path(dirpath) / name)
                    if candidate is not None:
                        found.append(candidate)
        return sorted(found, key=lambda f: f.rel_path)

    def read_text(self, rel_path: str) -> str:
        """Return the UTF-8 text of one file, or raise CodeAccessError."""
        target = self._root / rel_path
        if target.is_symlink():
            raise CodeAccessError(f"symlinks are not read: {rel_path}")
        try:
            resolved = target.resolve(strict=True)
        except OSError as exc:
            raise CodeAccessError(f"not readable: {rel_path}") from exc
        self._assert_inside(resolved, rel_path)
        if _DENY_NAME.search(resolved.name):
            raise CodeAccessError(f"denied by name: {rel_path}")
        if resolved.stat().st_size > self._max_bytes:
            raise CodeAccessError(f"over size cap: {rel_path}")
        with resolved.open("rb") as handle:
            data = handle.read(self._max_bytes + 1)
        if len(data) > self._max_bytes:
            raise CodeAccessError(f"over size cap: {rel_path}")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CodeAccessError(f"not UTF-8 text: {rel_path}") from exc

    def _assert_inside(self, resolved: Path, label: str) -> None:
        if not resolved.is_relative_to(self._root):
            raise CodeAccessError(f"outside the root: {label}")

    def _candidate(self, path: Path) -> SourceFile | None:
        if path.is_symlink() or path.suffix not in self._suffixes:
            return None
        if _DENY_NAME.search(path.name):
            return None
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(self._root):
                return None
            size = resolved.stat().st_size
        except OSError:
            return None
        if size > self._max_bytes:
            return None
        return SourceFile(rel_path=path.relative_to(self._root).as_posix(), size=size)
