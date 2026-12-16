"""Install bundled engineering MCP servers without cloning any repositories."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib


ROOT = Path(__file__).resolve().parent
LOCAL = ROOT / ".local"


def load_catalog():
    with (ROOT / "catalog.toml").open("rb") as source:
        catalog = tomllib.load(source)
    directory_owners = {}
    for key, spec in catalog.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]*", key):
            raise ValueError(f"Invalid server ID: {key}")
        if not re.fullmatch(r"MCP/[A-Za-z0-9_-]+", spec["path"]):
            raise ValueError(f"Invalid bundled directory: {key}")
        # Windows paths are normally case-insensitive, even when checked on another OS.
        directory = spec["path"].casefold()
        if directory in directory_owners:
            raise ValueError(
                f"{key} and {directory_owners[directory]} share {spec['path']}. "
                "Use a separate MCP directory for each application."
            )
        directory_owners[directory] = key
        if not re.fullmatch(r"[\w-]+/[\w-]+", spec["repo"], re.ASCII):
            raise ValueError(f"Invalid GitHub owner/repository: {key}")
        if not re.fullmatch(r"[0-9a-f]{40}", spec["revision"]):
            raise ValueError(f"Expected a full commit SHA: {key}")
        if "module" in spec and not all(part.isidentifier() for part in spec["module"].split(".")):
            raise ValueError(f"Invalid Python module: {key}")
        for name, value in spec.get("env", {}).items():
            if not re.fullmatch(r"[A-Z_][A-Z_0-9]*", name) or not isinstance(value, str):
                raise ValueError(f"Invalid environment entry: {key}.{name}")
    return catalog


def install(key, spec):
    print(f"{key}: {spec['path']} @ {spec['revision'][:12]}", flush=True)
    project = ROOT / spec["path"]
    if project.resolve().parent != ROOT / "MCP" or not (project / "pyproject.toml").is_file():
        raise ValueError(f"Missing or invalid source: {project}. Extract the complete hub ZIP.")
    venv = project / ".venv"
    environment = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(venv)}
    environment.pop("VIRTUAL_ENV", None)
    command = ["uv", "sync", "--python", "3.13", "--no-dev"]
    if (project / "uv.lock").is_file():
        command.append("--locked")
    subprocess.run(command, cwd=project, env=environment, check=True)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        raise FileNotFoundError(python)
    if "module" in spec:
        args = ["-m", spec["module"]]
    else:
        server = project / "server.py"
        if not server.is_file():
            raise FileNotFoundError(server)
        args = [str(server)]
    return {"command": str(python), "args": args, "env": spec.get("env", {})}


def write_examples(servers):
    LOCAL.mkdir(exist_ok=True)
    snippets = []
    for key, server in servers.items():
        snippets.extend([
            f"[mcp_servers.{key}]",
            "command = " + json.dumps(server["command"], ensure_ascii=False),
            "args = " + json.dumps(server["args"], ensure_ascii=False),
        ])
        if server["env"]:
            snippets.append(f"[mcp_servers.{key}.env]")
            for name, value in server["env"].items():
                snippets.append(f"{name} = " + json.dumps(value, ensure_ascii=False))
        snippets.append("")
    toml = "\n".join(snippets)
    if tomllib.loads(toml)["mcp_servers"].keys() != servers.keys():
        raise ValueError("Invalid client configuration")
    data = json.dumps({"mcpServers": servers}, ensure_ascii=False, indent=2)
    (LOCAL / "mcp.example.json").write_text(data + "\n", encoding="utf-8")
    (LOCAL / "codex.example.toml").write_text(toml, encoding="utf-8")
    print(f"Templates: {LOCAL} | Replace <...> in a copy before use. No client settings changed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("servers", nargs="*", help="Server IDs; omit to list the catalog")
    parser.add_argument("--all", action="store_true", help="Install every listed server")
    options = parser.parse_args()
    catalog = load_catalog()
    if options.all and options.servers:
        parser.error("Use either --all or server IDs.")
    selected = list(catalog) if options.all else list(dict.fromkeys(options.servers))
    if not selected:
        for key, spec in catalog.items():
            print(f"{key:12} {spec['name']:14} {spec['category']}  {spec['revision'][:12]}")
        return
    unknown = set(selected) - catalog.keys()
    if unknown:
        parser.error("Unknown server IDs: " + ", ".join(sorted(unknown)))
    if os.name != "nt":
        for key in ("aveva-e3d", "solidworks"):
            if key in selected:
                parser.error(f"{catalog[key]['name']} requires Windows. Select other server IDs explicitly.")
    if not shutil.which("uv"):
        parser.error("uv is required on PATH.")
    write_examples({key: install(key, catalog[key]) for key in selected})


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Setup failed: {error}")
