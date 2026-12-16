"""Configuration and input/output boundaries."""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path


def is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


@dataclass(frozen=True)
class Config:
    executable: Path | None
    allowed_roots: tuple[Path, ...]
    output_root: Path
    timeout_seconds: int = 900

    @classmethod
    def from_env(cls) -> "Config":
        executable = os.getenv("ABAQUS_EXECUTABLE") or shutil.which("abaqus")
        roots = json.loads(os.getenv("ABAQUS_ALLOWED_ROOTS", "[]"))
        if not isinstance(roots, list) or any(not isinstance(r, str) for r in roots):
            raise ValueError("ABAQUS_ALLOWED_ROOTS must be a JSON array of directory paths")
        timeout = int(os.getenv("ABAQUS_TIMEOUT_SECONDS", "900"))
        if not 10 <= timeout <= 86400:
            raise ValueError("ABAQUS_TIMEOUT_SECONDS must be between 10 and 86400")
        return cls(
            Path(executable).expanduser().resolve() if executable else None,
            tuple(Path(r).expanduser().resolve() for r in roots),
            Path(os.getenv("ABAQUS_OUTPUT_ROOT", "./outputs/abaqus-mcp")).expanduser().resolve(),
            timeout,
        )

    def input_odb(self, value: str) -> Path:
        path = Path(value).expanduser().resolve(strict=True)
        if not path.is_file() or path.suffix.lower() != ".odb":
            raise ValueError("Input must be an existing .odb file")
        if not self.allowed_roots or not any(is_within(path, root) for root in self.allowed_roots):
            raise ValueError("ODB is outside ABAQUS_ALLOWED_ROOTS")
        if is_within(path, self.output_root):
            raise ValueError("Source ODB must be outside the tool output directory")
        return path

    def require_executable(self) -> Path:
        if self.executable is None or not self.executable.is_file():
            raise ValueError("Set ABAQUS_EXECUTABLE to an installed Abaqus launcher")
        if self.executable.suffix.lower() not in {".bat", ".cmd", ".exe", ""}:
            raise ValueError("Abaqus launcher must be an installed executable or batch file")
        return self.executable
