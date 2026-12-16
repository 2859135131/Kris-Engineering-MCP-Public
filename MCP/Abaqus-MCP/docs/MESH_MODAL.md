# Saved mesh and modal summary

Version 0.2.0 adds `abaqus_mesh_modal_summary(odb_path: str, step: str | None = None)` to the existing background postprocessing queue. The fixed adapter uses `abaqus python` and `openOdb(readOnly=True)`. It does not start Viewer or submit an analysis.

## Workflow

1. Configure authorized input roots and an output directory as described in the main README.
2. Inspect the existing ODB and obtain exact step names.
3. Call the tool with an authorized ODB path. Omit `step` to select the first frequency extraction step.
4. Poll `abaqus_job_status` until the job completes or fails.
5. Read `abaqus_read_job_result`. The summary appears under its `result` key, together with `success`.

An example request uses generic sample names.

```json
{
  "odb_path": "D:/simulation-results/demo/job.odb",
  "step": "Frequency-1"
}
```

The initial response is a queued job record. Successful submission alone provides no evidence about the ODB mesh or modal results.

## Result structure

| Key | Meaning |
| --- | --- |
| `schema_version` | Result schema version, currently 1 |
| `read_only` | Always true on a successful summary |
| `instances` | One row per saved instance, including empty instances |
| `instances[].name` | Exact saved instance name |
| `instances[].nodes` | Number of saved instance nodes |
| `instances[].elements` | Number of saved instance elements |
| `instances[].element_types` | Mapping from exact element type to element count |
| `mesh_totals` | Instance count, summed nodes/elements and summed element types |
| `mesh_totals.scope` | Explains that assembly-only entities are excluded |
| `modal.requested_step` | Caller-supplied name or null |
| `modal.selected_step` | Selected existing step name or null |
| `modal.selection` | Selection reason, listed below |
| `modal.procedure`, `modal.domain` | Selected step metadata, or null when no step was selected |
| `modal.eligible_steps` | Frequency extraction step names in saved repository order |
| `modal.steps` | Names, procedures, domains, eligibility and saved frame counts for all steps |
| `modal.modes` | Saved positive-mode frames, retaining repeated mode numbers |
| `modal.modes[].frame_index` | Zero-based saved frame index |
| `modal.modes[].mode` | Saved positive eigenmode number |
| `modal.modes[].frequency` | Saved `frame.frequency` value |
| `modal.modes[].near_zero` | Absolute saved frequency is within the reported threshold |
| `modal.modes[].negative` | Saved frequency is negative |
| `modal.skipped_base_frames` | Frame indices whose saved mode number is zero |
| `modal.saved_mode_frames` | Number of returned mode-frame rows |
| `modal.distinct_mode_numbers` | Number of distinct saved positive mode numbers |
| `modal.frequency_range` | Minimum/maximum returned frequency, or null |
| `modal.frequency_units` | Cycles per model time unit |
| `modal.near_zero` | Threshold, scale, counts and flagged mode numbers |
| `limitations` | Scope and interpretation notes |

The mesh totals are sums over instance meshes. Shared coordinates across separate instances remain separately counted. The tool does not inspect Jacobians, element distortion, mesh convergence, connectivity, material assignments or constraints.

## Selecting a modal step

The adapter requires an explicit frequency extraction procedure keyword and a `MODAL` or `FREQUENCY` domain. It accepts the documented `*FREQUENCY` form, its unstarred spelling, and an optional comma-separated parameter suffix. Whitespace and case are normalized. Missing procedure metadata is excluded. The procedure and domain have distinct meanings in the [Abaqus OdbStep API](https://docs.software.vt.edu/abaqusv2026/English/SIMACAEKERRefMap/simaker-c-odbsteppyc.htm).

The tool reads the saved frequency member for positive mode numbers. Mode zero is treated as the base state. `frameValue` is not substituted for frequency. The [Abaqus OdbFrame API](https://docs.software.vt.edu/abaqusv2026/English/SIMACAEKERRefMap/simaker-c-odbframepyc.htm) describes the mode, frequency and frame-value members.

| `modal.selection` | Behavior |
| --- | --- |
| `first_frequency_extraction_step` | Omitted step selected the first eligible saved step |
| `requested_step` | The exact requested step is eligible |
| `no_frequency_extraction_step` | No eligible step exists, so selected step is null and modes are empty |
| `requested_step_not_frequency_extraction` | The requested existing step is excluded and modes are empty |

An unknown or blank step name is an error. An explicitly selected nonmodal step never falls back to another step. A first eligible step containing no saved modes returns an empty list. Static, steady-state dynamic, buckling, complex-frequency and modal-dynamic procedures remain excluded, even when their names or domains resemble natural-frequency extraction.

Repeated mode numbers can occur in saved data. All corresponding rows retain their frame index. The tool makes no inference about cyclic multiplicity or the number of physical independent modes. Invalid mode numbers and missing or nonfinite modal frequencies fail the job.

## Near-zero screen

Both tolerances are fixed at `1e-6` in this version. The absolute tolerance uses the saved frequency unit. The relative tolerance is dimensionless. The scale is the largest absolute frequency among the returned rows, or zero for an empty list.

```text
threshold = max(absolute_tolerance, relative_tolerance * scale)
near_zero = abs(saved_frequency) <= threshold
```

The result reports the threshold, scale, flagged frame count, distinct flagged mode numbers, exact-zero frame count and negative-frequency frame count. Negative values are preserved.

This is a numerical screen. The threshold depends on the saved frequency range and the model's time unit. Rigid-body motion, mechanisms, stability and the expected number of unconstrained modes require review of the analysis setup. The tool performs no unit conversion. Frequency values are in Hz when the model's time unit is seconds.

## Native compatibility and validation

The MCP server requires Python 3.11 or newer. The new fixed adapter branch uses Python 2.7-compatible syntax and standard-library operations, preserving the adapter's existing Python 2/3 string conversion and final ODB close.

Synthetic tests cover mixed element types, empty meshes, step selection, nonmodal exclusion, zero/negative/nonfinite frequencies, repeated modes, fixed dispatch, read-only opening, closure on failure, serialized requests and public MCP schema. An AST guard rejects Python 3-only syntax in the native adapter. The independent [native validation](VALIDATION.md) used Abaqus 2023 on Windows. Check ODB compatibility on each target installation.
