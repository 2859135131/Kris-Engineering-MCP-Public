# Validation

The native adapter was exercised against an existing Abaqus 2023 thermal/mechanical ODB on Windows.

- Inspection completed through `abaqus python`. It returned mesh counts for the selected instance, saved frame times, fields, invariants and named sets.
- `abaqus viewer noGUI` completed native `NT11` and `S`/`Mises` exports at 1600 × 1000 pixels. The PNG output was visually inspected.
- The source ODB's byte count and nanosecond modification timestamp matched before and after each successful job.
- No analysis job was submitted by these tests.
- Unit tests cover rejected paths, request constraints, output name traversal, unsupported operations, background job success, and missing-result failure.

Native validation depends on the installation's ODB compatibility, Viewer license and graphics backend. Results on one installation do not establish compatibility with every Abaqus version.

The real stdio MCP protocol also completed a plate report job with eight Abaqus figures, four power figures, metadata and a temperature CSV. The job included native read-only extraction, source verification and report rendering. Repeat this check when the template or its user material definitions change.

## Version 0.2.0 mesh and modal summary

Synthetic regression tests cover per-instance mesh counts, mixed element types, empty instances and explicit frequency extraction step selection. Static, steady-state, buckling, complex-frequency and missing-procedure fixtures produce no modal frequencies. Additional tests cover base-state skipping, repeated saved mode numbers, near-zero thresholds, negative/nonfinite frequencies, the public MCP schema, fixed launcher dispatch, read-only ODB opening and closure after both success and failure.

The complete local suite passed 75 tests on Python 3.13. A real stdio smoke check without an ODB discovered all 11 tools, including `abaqus_mesh_modal_summary`, and completed `abaqus_doctor` with input access disabled. Neither check started Abaqus.

A separate Windows run exercised the stdio queue against Abaqus 2023 ODBs with its bundled Python 2.7. The adapter counted each instance mesh, returned the extraction frequencies, flagged the six near-zero modes of a free model, and excluded static and steady-state steps in a mixed database. The native Viewer also rendered Z-up contours with and without mesh edges. Each source ODB had the same SHA-256 digest before and after inspection. Other installations should be tested locally. No model or result data ships with these tests.
