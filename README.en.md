# XJTU Engineering MCP

The code and documentation are available under the [MIT License](LICENSE). Third-party dependencies and commercial engineering software remain subject to their own licenses.

**Mechanical design, simulation and piping tools for MCP clients** · [简体中文](README.md) · [Browse source](MCP/) · [Download ZIP](https://github.com/2859135131/XJTU-Engineering-MCP-Public/archive/refs/heads/main.zip) · [Setup](docs/setup.md#english)

Each integration runs locally over stdio. The source trees, examples and tests are regular files. Personal report templates and sign-in credentials are not distributed.

> **8 services · 147 tools.** Download all eight integrations in one ZIP. The installer does not supply engineering software, license files or access to project data. COMSOL and Ansys default to offline checks only.

## Choose a server

| Discipline | Server and source | What it does | Install ID |
| :--- | :--- | :--- | :--- |
| Finite elements | [Abaqus](MCP/Abaqus-MCP) | Check job logs, mesh counts and modal frequencies, summarize ODB fields, export histories and contours | `abaqus` |
| Multiphysics | [COMSOL Multiphysics](MCP/COMSOL-MCP) | Summarize tables, inspect MPH models, parameters and solution axes, optionally run one study | `comsol` |
| Engineering simulation | [Ansys Workbench](MCP/ANSYS-MCP) | Inspect project systems and parameters; check balances and mesh refinement | `ansys` |
| Computational fluid dynamics | [Ansys Fluent](MCP/ANSYS-Fluent-MCP) | Headless SpaceClaim domain prep, Watertight meshing, Fluent solving, parametric sweeps, plotting and diagnostics | `ansys-fluent` |
| Computational fluid dynamics | [STAR-CCM+](MCP/STAR-CCM-MCP) | Analyze monitor CSVs, inspect SIM reports, export frames and sections, repair bindings | `starccm` |
| Pipe stress | [CAESAR II](MCP/CAESAR-MCP) | Check inputs and load cases, prepare analyses and read existing results | `caesar-ii` |
| 3D piping design | [AVEVA E3D](MCP/E3D-MCP) | Preview piping, export bundles and count explicit components offline | `aveva-e3d` |
| Mechanical design | [SOLIDWORKS](MCP/SOLIDWORKS-MCP) | Extract STEP geometry, compute mass properties, check interference, build native parts and assemblies, and export model views and AP242 assemblies | `solidworks` |

## Quick start

Use Windows, Python 3.11+ and [uv](https://docs.astral.sh/uv/getting-started/installation/). [Download and extract the ZIP](https://github.com/2859135131/XJTU-Engineering-MCP-Public/archive/refs/heads/main.zip) or clone this repository. Open PowerShell in the folder containing `install.py`.

```powershell
python install.py
```

The last command only lists the catalog. Review the pinned [revisions](catalog.toml), then pick one command:

| Goal | Command |
| :--- | :--- |
| ODB postprocessing | `python install.py abaqus` |
| COMSOL, Ansys and Abaqus | `python install.py comsol ansys abaqus` |
| Piping design and stress preparation | `python install.py aveva-e3d caesar-ii` |
| STEP geometry checks and native SOLIDWORKS modeling | `python install.py solidworks` |
| All seven servers | `python install.py --all` |

The installer reads the bundled source, creates isolated environments and generates client templates. Python and package downloads may require network access. [Copy the relevant entries and replace path placeholders](docs/setup.md#english). It does not edit your client settings, launch a solver or open a project.

## First session

Start with a copy of a sample case. For example, ask: “Using the Abaqus server, list the steps, last frame and field outputs in this ODB. Do not run a new analysis or export files.”

Review writes and repairs separately. CAESAR II analysis preparation is not a completed solve. Validate engineering results independently.

[Contribute](CONTRIBUTING.md#english) · [Update source snapshots](docs/sync.md) · [Propose an integration](https://github.com/2859135131/XJTU-Engineering-MCP-Public/issues/new?template=server.md) · [Release checklist and licensing](docs/release.md) · [Security](SECURITY.md)
