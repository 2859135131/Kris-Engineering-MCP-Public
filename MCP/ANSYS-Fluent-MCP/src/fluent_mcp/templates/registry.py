"""Central registry of supported and reserved ANSYS Fluent workflow templates."""

from __future__ import annotations

from typing import Any, Dict, List

from fluent_mcp.schemas import ProblemType

TEMPLATE_REGISTRY: List[Dict[str, Any]] = [
    {
        "problem_type": ProblemType.EXTERNAL_AERO.value,
        "status": "implemented_verified_v252",
        "description": (
            "Steady external aerodynamics workflow (STEP -> SpaceClaim fluid domain & wake BOI -> "
            "Fluent Meshing Watertight Poly-Hexcore + prism BL -> SST k-omega solver -> forces, y+, CSV & plots)."
        ),
        "default_boundary_map": {
            "inlet": "velocity-inlet",
            "outlet": "pressure-outlet",
            "farfield": "symmetry",
            "symmetry": "symmetry",
            "airship_wall": "wall",
        },
        "default_monitors": ["cd_history.out", "drag_history.out", "lift_history.out"],
    },
    {
        "problem_type": ProblemType.INTERNAL_FLOW.value,
        "status": "implemented_ready",
        "description": (
            "Steady internal flow workflow (ducts, pipes, manifolds, valves): velocity/mass-flow/pressure inlet, "
            "pressure outlet, pressure drop and mass conservation flux monitors."
        ),
        "default_boundary_map": {
            "inlet": "velocity-inlet",
            "outlet": "pressure-outlet",
            "wall": "wall",
        },
        "default_monitors": ["pin_history.out", "pout_history.out", "mflow_history.out"],
    },
    {
        "problem_type": ProblemType.HEAT_TRANSFER_CHT.value,
        "status": "implemented_ready",
        "description": (
            "Steady conjugate heat transfer / forced & natural convection workflow: energy equation ON, "
            "fluid+solid materials, thermal wall BCs, volumetric heat sources, gravity buoyancy, thermal monitors."
        ),
        "default_boundary_map": {
            "inlet": "velocity-inlet",
            "outlet": "pressure-outlet",
            "wall_heated": "wall",
            "wall_outer": "wall",
        },
        "default_monitors": ["tmax_history.out", "tavg_history.out", "qwall_history.out"],
    },
    {
        "problem_type": ProblemType.TRANSIENT_ROTATING.value,
        "status": "reserved_roadmap",
        "description": "Reserved schema/extension hook for unsteady URANS vortex shedding and MRF/sliding-mesh propellers.",
    },
    {
        "problem_type": ProblemType.COMPRESSIBLE_HIGH_SPEED.value,
        "status": "reserved_roadmap",
        "description": "Reserved schema/extension hook for ideal-gas compressible high-Mach aerodynamic flows.",
    },
    {
        "problem_type": ProblemType.MULTIPHASE.value,
        "status": "reserved_roadmap",
        "description": "Reserved schema/extension hook for VOF free-surface and DPM particle multiphase flows.",
    },
]


def get_template_registry() -> List[Dict[str, Any]]:
    """Return metadata for all implemented and reserved CFD templates."""
    return TEMPLATE_REGISTRY
