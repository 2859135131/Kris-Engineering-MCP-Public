# Abaqus MCP

Local MCP tools inspect an existing Abaqus output database, export history curves as CSV and render contour figures with Abaqus/Viewer. The server uses structured requests and opens ODB files with `readOnly=True`.

Python 3.11 or newer runs the MCP server. Abaqus runs its own fixed adapter with its bundled Python, compatible with Python 2.7 and Python 3. A local Abaqus installation and the appropriate Viewer license are needed for rendering.

## Install

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

Create a local MCP configuration based on [mcp.example.json](mcp.example.json). Configure the Abaqus launcher, the directories containing authorized ODBs, and a separate output directory. `ABAQUS_ALLOWED_ROOTS` is a JSON array. Without configured roots, ODB access is refused.

```powershell
$env:ABAQUS_EXECUTABLE = 'C:\SIMULIA\Commands\abaqus.bat'
$env:ABAQUS_ALLOWED_ROOTS = '["D:/simulation-results"]'
$env:ABAQUS_OUTPUT_ROOT = 'D:\figure-exports\abaqus'
abaqus-mcp
```

The process speaks MCP over standard input/output. Abaqus stdout and stderr go to the job log.

## Tools

| Tool | Result |
| --- | --- |
| `abaqus_doctor` | Launcher and input/output configuration |
| `abaqus_inspect_odb` | Background inspection of steps, saved frames, fields, components, invariants and sets |
| `abaqus_mesh_modal_summary` | Background per-instance mesh counts/types and saved natural-frequency extraction modes with an explicit near-zero screen |
| `abaqus_field_summary` | Background count and extrema for a real scalar field or an exact component, without averaging |
| `abaqus_monitor_analysis` | Offline analysis file evidence, distinct from the MCP postprocessing queue |
| `abaqus_list_history_outputs` | Page through saved history regions and variables for one step |
| `abaqus_export_history` | Export one saved curve to `history.csv` via Abaqus Python, without Viewer |
| `abaqus_export_contours` | Background job exporting 1–100 native PNG figures |
| `abaqus_export_plate_report` | Model-specific plate bundle report with eight Abaqus panels and optional four power panels |
| `abaqus_job_status` | Job state and bounded process log |
| `abaqus_read_job_result` | Metadata or verified PNG artifacts after completion |

Always inspect an ODB first. Wait for `completed` or `failed` before reading results. Job submission alone does not establish that a figure was generated.

**Mesh and modal summary.** Call `abaqus_mesh_modal_summary(odb_path, step=None)`, poll `abaqus_job_status`, then retrieve `abaqus_read_job_result`. The result counts nodes and each element type per saved instance. An omitted step selects the first real `*FREQUENCY` extraction step in ODB repository order. Existing nonmodal steps return an empty `modal.modes` list with a selection reason. Procedure metadata is required, so steady-state frequency sweeps and buckling steps remain excluded. Frequencies use the model's time unit. Near-zero flags include their numerical tolerances and carry no automatic rigid-body interpretation. See [the result schema and examples](docs/MESH_MODAL.md).

**Field statistics.** Use `abaqus_field_summary(odb_path, step="Sample", variable="U", component="U2", frame=-1)` on saved data. Poll with `abaqus_job_status` and retrieve the summary with `abaqus_read_job_result`. Specify an exact component for vectors and tensors. Mixed positions, complex fields, nonfinite and empty data are rejected. No extrapolation or unit conversion.

**Analysis monitor.** Pass an absolute path such as `demo.sta` under `ABAQUS_ALLOWED_ROOTS`. The monitor reads at most 256 KiB from the end of each same-stem .sta/.log/.msg/.dat, checks for a .lck and returns marker states and diagnostic counts, not raw logs. Optional `since` filters files by Unix modification time. A lock, conflicting markers or missing terminal evidence means unknown. Old files can be misleading: use a fresh directory for each run. This does not query, submit or stop a solver.

These two tools adapt the file monitoring and field summary logic of [Whfkl/Abaqus-Control-MCP @ 53d3243448](https://github.com/Whfkl/Abaqus-Control-MCP/tree/53d32434481abca1d42d32653f32acf0d02559f5) (`abaqus_mcp_bridge/server.py`), under the [upstream MIT license](UPSTREAM_LICENSE.txt). The GUI plugin, network listener and arbitrary code execution are not included.

**History workflow.** Submit `abaqus_list_history_outputs(odb_path, step="Sample", limit=50)`. Omit `step` to select the last step. Poll `abaqus_job_status` and read `abaqus_read_job_result`. Use `next_offset` for the next page (up to 200 items). Pass the returned step and exact region and variable names to `abaqus_export_history`, e.g. `step="Sample", region="Node DEMO-1.1", variable="RF1"`. Poll this new job too.

The result includes `csv_path`, `samples`, `domain` and `axis`. The first CSV column is the saved frame value (step time, frequency or mode), not necessarily global time. There is one value column for real data or separate real and imaginary columns. No interpolation, unit conversion or truncation: empty curves, mismatched axes, non-finite values and curves over 1,000,000 points are rejected.

For a temperature contour, use `variable="NT11"`. For von Mises stress, use `variable="S", invariant="Mises"`. Supply the actual field names returned by inspection. A scalar SDV field can be rendered by its existing ODB name. The tool does not infer physical meanings of user state variables.

```json
{
  "odb_path": "D:/simulation-results/case/job.odb",
  "figures": [
    {
      "name": "temperature_final",
      "variable": "NT11",
      "step": "Step-1",
      "frame": -1,
      "view": "Front",
      "width": 1800,
      "height": 1200,
      "minimum": 300,
      "maximum": 500,
      "show_edges": false
    },
    {
      "name": "mises_final",
      "variable": "S",
      "invariant": "Mises",
      "frame": -1,
      "view": "Iso"
    }
  ]
}
```

`frame` is a zero-based saved frame index and supports negative indices. An omitted `step` selects the final step. `frame_value` in the result is relative to that step, while `step_total_time` gives its start time. Interpret time using the step's domain and analysis setup.

For a Z-up isometric view choose `IsoZ`. Set `mesh_edges=true` to show all element edges. It takes precedence over the feature-edge setting. Other views are `Iso`, `Front`, `Back`, `Top`, `Bottom`, `Left` and `Right`. Fixed minimum/maximum values make color scales comparable. The default is an undeformed, shaded contour with a white background and hidden element edges. Deformed plots use the explicit `deformation_scale`, defaulting to 1.

Use `element_sets` or `node_sets` for a display group. Assembly sets use their exact names. Instance sets use `INSTANCE.SETNAME`. Each figure resets the display group before applying its own selection.

## Plate bundle report template

Install the optional plotting dependencies with `python -m pip install -e ".[plate]"`. Call `abaqus_export_plate_report(odb_path, include_power=True)` to run the fixed native extraction and report renderer in an isolated job directory. This tool produces eight figures under `figures/Abaqus`, optional four figures under `figures/Power`, `figures/meta.json`, and `figures/Abaqus/temperature_peaks.csv`.

The template is specific to a single-instance C3D8RT plate bundle with `MEAT` and `CLAD` materials. Its meanings for SDV8, SDV11, SDV14 and SDV2–SDV5 depend on the associated user material definitions. They cannot be transferred to another model without checking those definitions. Use the native contour tool for a different material model or geometry. The report metadata records the selected times and numerical values used by the renderer.

The native extractor uses Abaqus Python. The report renderer uses the MCP interpreter with NumPy, Numba, Pillow and Matplotlib. Intermediate extraction data stays in the job directory. It is unnecessary for a code release and is excluded from the repository.

## Boundaries and limitations

- The server exposes no analysis submission, source-save, user-code or arbitrary-script tool.
- Input paths are resolved before authorization, including symbolic links. Output is placed in fresh UUID job directories. Figure names cannot escape them.
- The ODB's size and modification time are compared before and after each job. This is a change check, not a cryptographic checksum.
- ODB format compatibility and graphics/license availability are controlled by the installed Abaqus version. The tool reports errors without upgrading or altering the source ODB.
- Viewer rendering can fail on a headless machine without a supported graphics backend. Inspection uses `abaqus python` and does not start Viewer.
- Abaqus stores no unit system. The model's consistent units determine the meaning of legend values.
- `position="auto"` uses the field's first saved output position. Set a position explicitly if the intended representation requires it. Native Viewer controls extrapolation and nodal averaging.
- Windows batch launcher/output paths containing shell metacharacters are rejected. ODB paths travel as JSON data and are never interpolated into a command.

## Development

```powershell
python -m pip install pytest
python -m pytest
```

Tests validate path boundaries, request validation, command construction and background-job failure/success handling without an Abaqus license. Native validation should additionally inspect a small ODB and verify a real PNG on the target installation.

To add report-specific automation, compose `Contour` requests against the public export tool. The existing plate pipeline is under `src/abaqus_mcp/plate`. For another native operation, add an explicit request schema, a fixed adapter branch and a corresponding job operation. Keep any scientific interpretation of state variables in documented, model-specific presets.
