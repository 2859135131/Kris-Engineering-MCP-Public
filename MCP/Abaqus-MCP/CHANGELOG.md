# Changelog

## 0.2.0

- Added the read-only `abaqus_mesh_modal_summary` background tool with per-instance node/element counts and element-type totals.
- Added the optional Z-up isometric view and full mesh edges to native Viewer exports.
- Added explicit frequency extraction step selection, saved mode frequencies, near-zero screening and negative-frequency counts.
- Kept nonmodal procedures and missing procedure metadata excluded from modal results.
- Added synthetic adapter, request, MCP schema and boundary tests, plus result-schema documentation.
- Preserved the fixed Python 2.7/3 native adapter and postprocessing-only boundary.

## 0.1.0

- Provided read-only ODB inspection, field/history postprocessing, analysis-file evidence monitoring and native Viewer/report exports.
