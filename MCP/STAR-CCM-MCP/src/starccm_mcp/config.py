"""Explicit local configuration and filesystem boundaries for STAR-CCM+ jobs."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


class ConfigurationError(ValueError):
    """The local STAR-CCM+ installation or workspace has not been configured."""


class PathPolicyError(ValueError):
    """A requested path falls outside the configured local workspace."""


# Windows batch expansion is deliberately disallowed even inside quoted paths.
# Quotes, percent expansion, delayed expansion and shell operators are not paths
# this bridge needs to accept. Spaces and non-ASCII filesystem names are allowed.
_SHELL_CHARACTERS = frozenset('%!&|<>^"\r\n\x00()')


def checked_path(value: str | os.PathLike[str], *, label: str) -> Path:
    raw = os.fspath(value)
    if not isinstance(raw, str) or not raw or any(c in raw for c in _SHELL_CHARACTERS):
        raise PathPolicyError(f"{label} contains unsupported shell/path characters")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise PathPolicyError(f"{label} must be an absolute path")
    # resolve() follows symlinks and Windows junctions, including existing parent
    # directories of a not-yet-created output file.
    return path.resolve()


def is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


@dataclass(frozen=True)
class Config:
    """No installation paths or private research directories are embedded here."""

    executable: Path | None = None
    allowed_roots: tuple[Path, ...] = ()
    output_root: Path | None = None
    timeout_seconds: int = 7200

    def __post_init__(self) -> None:
        if self.executable is not None:
            object.__setattr__(self, "executable", checked_path(self.executable, label="STARCCM_EXECUTABLE"))
        object.__setattr__(self, "allowed_roots", tuple(checked_path(p, label="allowed root") for p in self.allowed_roots))
        if self.output_root is not None:
            object.__setattr__(self, "output_root", checked_path(self.output_root, label="STARCCM_OUTPUT_ROOT"))
        if not isinstance(self.timeout_seconds, int) or not 1 <= self.timeout_seconds <= 86400:
            raise ConfigurationError("STARCCM_TIMEOUT_SECONDS must be an integer between 1 and 86400")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Config:
        env = os.environ if environ is None else environ
        executable = env.get("STARCCM_EXECUTABLE", "").strip()
        output = env.get("STARCCM_OUTPUT_ROOT", "").strip()
        raw_roots = env.get("STARCCM_ALLOWED_ROOTS", "[]")
        try:
            roots = json.loads(raw_roots)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ConfigurationError("STARCCM_ALLOWED_ROOTS must be a JSON array of absolute directory paths") from exc
        if not isinstance(roots, list) or any(not isinstance(p, str) for p in roots):
            raise ConfigurationError("STARCCM_ALLOWED_ROOTS must be a JSON array of absolute directory paths")
        try:
            timeout = int(env.get("STARCCM_TIMEOUT_SECONDS", "7200"))
        except (TypeError, ValueError) as exc:
            raise ConfigurationError("STARCCM_TIMEOUT_SECONDS must be an integer") from exc
        return cls(Path(executable) if executable else None, tuple(Path(p) for p in roots), Path(output) if output else None, timeout)

    def require_ready(self) -> None:
        if self.executable is None or not self.executable.is_file():
            raise ConfigurationError("Set STARCCM_EXECUTABLE to an existing local STAR-CCM+ .bat or .exe launcher")
        if os.name == "nt" and self.executable.suffix.lower() not in (".bat", ".exe", ".cmd"):
            raise ConfigurationError("STARCCM_EXECUTABLE must be a .bat, .cmd or .exe launcher on Windows")
        self.require_workspace()

    def require_workspace(self) -> None:
        """The recorded-section reader needs local paths, without a STAR installation."""
        if not self.allowed_roots:
            raise ConfigurationError("Set STARCCM_ALLOWED_ROOTS to a JSON array containing the permitted SIM directories")
        if any(not root.is_dir() for root in self.allowed_roots):
            raise ConfigurationError("Every STARCCM_ALLOWED_ROOTS entry must be an existing directory")
        if self.output_root is None:
            raise ConfigurationError("Set STARCCM_OUTPUT_ROOT to an absolute directory for local job results")
        if self.output_root.exists() and not self.output_root.is_dir():
            raise ConfigurationError("STARCCM_OUTPUT_ROOT points to a file")

    def validate_sim(self, value: str | os.PathLike[str]) -> Path:
        self.require_ready()
        path = checked_path(value, label="SIM input")
        if path.suffix.lower() != ".sim" or not path.is_file():
            raise PathPolicyError("SIM input must be an existing .sim file")
        if not any(is_within(path, root) for root in self.allowed_roots):
            raise PathPolicyError("SIM input is outside STARCCM_ALLOWED_ROOTS")
        return path

    def validate_history(self, value: str | os.PathLike[str], *, require_star: bool = True) -> Path:
        """History files have the same explicit filesystem boundary as SIM files."""
        if require_star:
            self.require_ready()
        else:
            self.require_workspace()
        path = checked_path(value, label="solution history input")
        if path.suffix.lower() != ".simh" or not path.is_file():
            raise PathPolicyError("Solution history input must be an existing .simh file")
        if not any(is_within(path, root) for root in self.allowed_roots):
            raise PathPolicyError("Solution history input is outside STARCCM_ALLOWED_ROOTS")
        return path

    def validate_monitor_csv(self, value: str) -> Path:
        path = checked_path(value, label="monitor CSV")
        if not any(is_within(path, root) and root.is_dir() for root in self.allowed_roots):
            raise PathPolicyError("Monitor CSV is outside STARCCM_ALLOWED_ROOTS")
        if path.suffix.lower() != ".csv" or not path.is_file():
            raise PathPolicyError("Monitor input must be an existing .csv file")
        return path

    def validate_output(self, value: str | os.PathLike[str]) -> Path:
        if self.output_root is None:
            raise ConfigurationError("STARCCM_OUTPUT_ROOT is not configured")
        path = checked_path(value, label="job output")
        if not is_within(path, self.output_root):
            raise PathPolicyError("Job output is outside STARCCM_OUTPUT_ROOT")
        return path

    def describe(self) -> dict[str, Any]:
        try:
            self.require_ready()
            ready, error = True, None
        except (ConfigurationError, PathPolicyError) as exc:
            ready, error = False, str(exc)
        try:
            self.require_workspace()
            sections_ready, sections_error = True, None
        except (ConfigurationError, PathPolicyError) as exc:
            sections_ready, sections_error = False, str(exc)
        return {
            "configured": ready,
            "executable": str(self.executable) if self.executable else None,
            "allowed_roots": [str(p) for p in self.allowed_roots],
            "output_root": str(self.output_root) if self.output_root else None,
            "timeout_seconds": self.timeout_seconds,
            "configuration_error": error,
            "recorded_sections_workspace_configured": sections_ready,
            "recorded_sections_configuration_error": sections_error,
            "recorded_sections_dependencies": "Install the optional sections extra in the MCP Python environment",
            "transport": "stdio",
            "one_job_at_a_time": True,
        }
