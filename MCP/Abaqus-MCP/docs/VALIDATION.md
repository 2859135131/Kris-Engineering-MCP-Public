# Validation

The native adapter was exercised against an existing Abaqus 2023 thermal/mechanical ODB on Windows.

- Inspection completed through `abaqus python`. It returned mesh counts for the selected instance, saved frame times, fields, invariants and named sets.
- `abaqus viewer noGUI` completed native `NT11` and `S`/`Mises` exports at 1600 × 1000 pixels. The PNG output was visually inspected.
- The source ODB's byte count and nanosecond modification timestamp matched before and after each successful job.
- No analysis job was submitted by these tests.
- Unit tests cover rejected paths, request constraints, output name traversal, unsupported operations, background job success, and missing-result failure.

Native validation depends on the installation's ODB compatibility, Viewer license and graphics backend. Results on one installation do not establish compatibility with every Abaqus version.

The real stdio MCP protocol also completed a plate report job with eight Abaqus figures, four power figures, metadata and a temperature CSV. The job included native read-only extraction, source verification and report rendering. Repeat this check when the template or its user material definitions change.
