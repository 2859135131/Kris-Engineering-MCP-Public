"""Schemas and Pydantic data models for ansys-fluent-mcp."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class ProblemType(str, Enum):
    """Supported and reserved CFD problem types."""

    EXTERNAL_AERO = "external_aero"
    INTERNAL_FLOW = "internal_flow"
    HEAT_TRANSFER_CHT = "heat_transfer_cht"
    # Reserved roadmap extensions
    TRANSIENT_ROTATING = "transient_rotating"
    COMPRESSIBLE_HIGH_SPEED = "compressible_high_speed"
    MULTIPHASE = "multiphase"


class AnsysEnvironment(BaseModel):
    """Detected ANSYS installation and host runtime metadata."""

    ansys_root: Optional[str] = None
    version: Optional[str] = None
    fluent_exe: Optional[str] = None
    spaceclaim_exe: Optional[str] = None
    fluent_available: bool = False
    spaceclaim_available: bool = False
    cpu_count: int = 1
    default_cores: int = 8
    runs_dir: str
    env_var_used: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)


class MaterialSpec(BaseModel):
    """Fluid or solid material specification."""

    name: str = "titan-n2-1km"
    kind: Literal["fluid", "solid"] = "fluid"
    density: float = Field(5.1453, gt=0.0, description="Density in kg/m^3")
    viscosity: Optional[float] = Field(6.14e-6, gt=0.0, description="Dynamic viscosity in Pa*s (fluid only)")
    specific_heat: float = Field(1040.0, gt=0.0, description="Cp in J/(kg*K)")
    thermal_conductivity: float = Field(0.0092, gt=0.0, description="k in W/(m*K)")
    operating_pressure: Optional[float] = Field(None, description="Recommended operating pressure in Pa")
    reference_temperature: Optional[float] = Field(None, description="Reference temperature in K")


class ExplicitBox(BaseModel):
    """Axis-aligned 3D bounding box coordinates in meters."""

    xmin: float
    ymin: float
    zmin: float
    xmax: float
    ymax: float
    zmax: float


class BboxMultipliers(BaseModel):
    """Multipliers relative to model bounding box dimensions (Lx, Ly_full, Lz_full)."""

    upstream_L: float = Field(3.0, gt=0.0, description="Upstream padding in multiples of Lx")
    downstream_L: float = Field(6.0, gt=0.0, description="Downstream padding in multiples of Lx")
    lateral_D: float = Field(12.0, gt=0.0, description="Lateral half-width (+Y) in multiples of max(Ly, Lz)")
    vertical_D: float = Field(6.0, gt=0.0, description="Top/bottom (+Z/-Z) padding in multiples of max(Ly, Lz)")
    wake_upstream_L: float = Field(0.28, ge=0.0, description="BOI upstream extension in multiples of Lx")
    wake_downstream_L: float = Field(1.9, gt=0.0, description="BOI downstream extension in multiples of Lx")
    wake_lateral_D: float = Field(1.4, gt=0.0, description="BOI lateral (+Y) extent in multiples of max(Ly, Lz)")
    wake_vertical_D: float = Field(0.7, gt=0.0, description="BOI vertical extent in multiples of max(Ly, Lz)")


class DomainConfig(BaseModel):
    """SpaceClaim fluid domain and BOI preparation configuration."""

    problem_type: ProblemType = ProblemType.EXTERNAL_AERO
    mode: Literal["auto_bbox", "explicit", "inspect_only"] = "auto_bbox"
    half_model: bool = True
    bbox_multipliers: BboxMultipliers = Field(default_factory=BboxMultipliers)
    explicit_domain_box: Optional[ExplicitBox] = None
    explicit_boi_box: Optional[ExplicitBox] = None
    wall_name: str = "airship_wall"
    fluid_body_name: str = "fluid_domain"
    boi_name: str = "boi_wake"
    symmetry_plane_tol: float = 0.05
    share_topology: bool = False
    output_format: Literal["scdocx", "scdoc"] = "scdocx"


class BoiControl(BaseModel):
    """Body of Influence local sizing control."""

    name: str = "boi_wake_size"
    target_pattern: str = "boi_wake"
    size_m: float = Field(0.55, gt=0.0)


class FaceSizeControl(BaseModel):
    """Surface face sizing control."""

    name: str = "airship_face_size"
    target_pattern: str = "airship_wall"
    size_m: float = Field(0.16, gt=0.0)


class BoundaryLayerConfig(BaseModel):
    """Prism boundary layer mesh parameters."""

    enabled: bool = True
    name: str = "bl_airship"
    offset_method: Literal["uniform", "aspect-ratio", "smooth-transition"] = "uniform"
    first_height_m: float = Field(0.0006, gt=0.0)
    num_layers: int = Field(12, ge=1, le=60)
    growth_rate: float = Field(1.2, gt=1.0, le=2.0)
    continuous_mode: str = "Stair Step"


class MeshConfig(BaseModel):
    """Fluent Meshing Watertight Geometry workflow parameters."""

    problem_type: ProblemType = ProblemType.EXTERNAL_AERO
    geometry_file: Optional[str] = None
    length_unit: str = "m"
    surface_min_size_m: float = Field(0.04, gt=0.0)
    surface_max_size_m: float = Field(8.0, gt=0.0)
    surface_growth_rate: float = Field(1.2, gt=1.0, le=2.0)
    curvature_normal_angle_deg: float = Field(15.0, gt=0.0, le=90.0)
    boi_controls: List[BoiControl] = Field(default_factory=lambda: [BoiControl()])
    face_size_controls: List[FaceSizeControl] = Field(default_factory=lambda: [FaceSizeControl()])
    setup_type: Optional[str] = None
    share_topology: bool = False
    boundary_type_map: Dict[str, str] = Field(
        default_factory=lambda: {
            "inlet": "velocity-inlet",
            "outlet": "pressure-outlet",
            "farfield": "symmetry",
            "symmetry": "symmetry",
            "airship_wall": "wall",
        }
    )
    region_type_map: Dict[str, str] = Field(
        default_factory=lambda: {
            "boi_wake": "dead",
            "fluid": "fluid",
            "solid": "solid",
        }
    )
    boundary_layer: BoundaryLayerConfig = Field(default_factory=BoundaryLayerConfig)
    volume_fill: Literal["poly-hexcore", "polyhedra", "tet", "hexcore"] = "poly-hexcore"
    hex_max_cell_length_m: float = Field(8.0, gt=0.0)
    output_mesh_name: str = "mesh.msh.h5"
    cores: int = Field(8, ge=1, le=128)


class InletBC(BaseModel):
    """Inlet boundary condition configuration."""

    zone_name: str = "inlet"
    bc_type: Literal["velocity-inlet", "mass-flow-inlet", "pressure-inlet"] = "velocity-inlet"
    velocity_ms: float = Field(6.0, ge=0.0)
    aoa_deg: float = Field(0.0, ge=-90.0, le=90.0, description="Pitch angle of attack in X-Z plane")
    sideslip_deg: float = Field(0.0, ge=-90.0, le=90.0, description="Sideslip angle in X-Y plane")
    mass_flow_kgs: Optional[float] = Field(None, gt=0.0)
    gauge_total_pressure_pa: float = 0.0
    temperature_k: float = Field(93.65, gt=0.0)
    turbulent_intensity: float = Field(0.01, gt=0.0, le=1.0)
    turbulent_viscosity_ratio: float = Field(5.0, gt=0.0)


class OutletBC(BaseModel):
    """Outlet boundary condition configuration."""

    zone_name: str = "outlet"
    gauge_pressure_pa: float = 0.0
    backflow_temperature_k: float = Field(93.65, gt=0.0)
    backflow_turbulent_intensity: float = Field(0.01, gt=0.0, le=1.0)
    backflow_turbulent_viscosity_ratio: float = Field(5.0, gt=0.0)


class ThermalWallBC(BaseModel):
    """Thermal wall boundary condition for CHT / heat transfer."""

    zone_name: str
    thermal_type: Literal["temperature", "heat-flux", "convection", "coupled", "adiabatic"] = "heat-flux"
    temperature_k: Optional[float] = None
    heat_flux_w_m2: Optional[float] = None
    heat_transfer_coeff_w_m2k: Optional[float] = None
    free_stream_temp_k: Optional[float] = None


class VolumetricHeatSource(BaseModel):
    """Volumetric heat source applied to a fluid or solid cell zone."""

    zone_name: str
    power_density_w_m3: float


class GravityConfig(BaseModel):
    """Gravity vector configuration for buoyancy / natural convection."""

    enabled: bool = False
    vector_m_s2: List[float] = Field(default_factory=lambda: [0.0, 0.0, 9.81])


class ReferenceValuesConfig(BaseModel):
    """Aerodynamic reference values for force coefficient normalization."""

    area_m2: Optional[float] = None
    length_m: Optional[float] = None
    density_kg_m3: Optional[float] = None
    velocity_ms: Optional[float] = None
    viscosity_pa_s: Optional[float] = None
    pressure_pa: float = 0.0
    temperature_k: Optional[float] = None
    nominal_volume_m3: float = 750.0


class SolverConfig(BaseModel):
    """Fluent Solver setup and calculation parameters."""

    problem_type: ProblemType = ProblemType.EXTERNAL_AERO
    mesh_file: Optional[str] = None
    half_model: bool = True
    wall_zones: List[str] = Field(default_factory=lambda: ["airship_wall"])
    fluid_preset: Optional[str] = "titan_n2_1km"
    fluid_material: Optional[MaterialSpec] = None
    solid_preset: Optional[str] = None
    solid_material: Optional[MaterialSpec] = None
    solid_zone_names: List[str] = Field(default_factory=list)
    operating_pressure_pa: Optional[float] = None
    energy_enabled: bool = False
    turbulence_model: Literal["sst_k_omega", "realizable_k_epsilon", "spalart_allmaras", "laminar"] = "sst_k_omega"
    curvature_correction: bool = True
    inlet: InletBC = Field(default_factory=InletBC)
    outlet: OutletBC = Field(default_factory=OutletBC)
    farfield_zones: List[str] = Field(default_factory=lambda: ["farfield"])
    thermal_walls: List[ThermalWallBC] = Field(default_factory=list)
    heat_sources: List[VolumetricHeatSource] = Field(default_factory=list)
    gravity: GravityConfig = Field(default_factory=GravityConfig)
    reference_values: ReferenceValuesConfig = Field(default_factory=ReferenceValuesConfig)
    pv_coupling: Literal["Coupled", "SIMPLE", "SIMPLEC"] = "Coupled"
    pseudo_time_method: Literal["global-time-step", "off"] = "global-time-step"
    residual_criteria: float = Field(1e-5, gt=0.0)
    iterations: int = Field(400, ge=1, le=50000)
    drag_direction: List[float] = Field(default_factory=lambda: [1.0, 0.0, 0.0])
    lift_direction: List[float] = Field(default_factory=lambda: [0.0, 0.0, -1.0])
    case_data_prefix: str = "solution"
    run_export_after_solve: bool = True
    cores: int = Field(8, ge=1, le=128)


class AsciiExportSpec(BaseModel):
    """Specification for one Fluent ASCII nodal surface export."""

    file_name: str
    surface_names: List[str]
    fields: List[str]
    location: Literal["node", "cell-center"] = "node"


class ExportConfig(BaseModel):
    """Fluent post-solve report and CSV export parameters."""

    problem_type: ProblemType = ProblemType.EXTERNAL_AERO
    case_data_file: Optional[str] = None
    wall_zones: List[str] = Field(default_factory=lambda: ["airship_wall"])
    inlet_zones: List[str] = Field(default_factory=lambda: ["inlet"])
    outlet_zones: List[str] = Field(default_factory=lambda: ["outlet"])
    symmetry_zones: List[str] = Field(default_factory=lambda: ["symmetry"])
    drag_direction: List[float] = Field(default_factory=lambda: [1.0, 0.0, 0.0])
    lift_direction: List[float] = Field(default_factory=lambda: [0.0, 0.0, -1.0])
    drag_report_file: str = "forces_drag.txt"
    lift_report_file: str = "forces_lift.txt"
    yplus_report_file: str = "yplus_stats.txt"
    flux_report_file: str = "flux_report.txt"
    thermal_report_file: str = "thermal_stats.txt"
    ascii_exports: Optional[List[AsciiExportSpec]] = None
    cores: int = Field(8, ge=1, le=128)


class PostProcessConfig(BaseModel):
    """Python post-processing and plotting parameters."""

    problem_type: ProblemType = ProblemType.EXTERNAL_AERO
    half_model: bool = True
    flip_z_up: bool = True
    z_up_sign: float = -1.0
    nominal_volume_m3: float = 750.0
    propulsion_efficiency: float = Field(0.65, gt=0.0, le=1.0)
    tail_window: int = Field(200, ge=10)
    target_yplus_regime: Literal["wall_function", "wall_resolved", "custom"] = "wall_function"
    custom_yplus_range: Optional[List[float]] = None
    analytic_cd_baseline: Optional[float] = None
    generate_plots: bool = True


class DiagnosticCheck(BaseModel):
    """Individual diagnostic check item."""

    name: str
    category: Literal["mesh", "residuals", "stability", "yplus", "conservation"]
    status: Literal["pass", "warn", "fail", "skipped"]
    measured: Any = None
    target: str
    message: str


class DiagnosticRecommendation(BaseModel):
    """Actionable parameter adjustment recommendation."""

    stage: Literal["domain", "mesh", "solver", "postprocess"]
    parameter: str
    current_value: Any = None
    suggested_value: Any = None
    reason: str


class DiagnosticsReport(BaseModel):
    """Structured CFD quality diagnostics report."""

    overall_status: Literal["pass", "warn", "fail"]
    checks: List[DiagnosticCheck] = Field(default_factory=list)
    recommendations: List[DiagnosticRecommendation] = Field(default_factory=list)
    summary_lines: List[str] = Field(default_factory=list)


class SweepPoint(BaseModel):
    """Single operating point in a parametric sweep."""

    label: str
    velocity_ms: Optional[float] = None
    aoa_deg: Optional[float] = None
    sideslip_deg: Optional[float] = None
    mass_flow_kgs: Optional[float] = None
    inlet_temperature_k: Optional[float] = None
    fluid_preset: Optional[str] = None
    iterations: Optional[int] = None
    heat_flux_overrides: Dict[str, float] = Field(default_factory=dict)


class SweepConfig(BaseModel):
    """Batch parametric sweep reusing an existing mesh."""

    sweep_name: str = "velocity_sweep"
    mesh_file: Optional[str] = None
    base_solver_config: SolverConfig = Field(default_factory=SolverConfig)
    postprocess_config: PostProcessConfig = Field(default_factory=PostProcessConfig)
    points: List[SweepPoint] = Field(min_length=1)


class CaseManifest(BaseModel):
    """Persistent manifest stored in runs/<case_id>/manifest.json."""

    case_id: str
    created_at: str
    updated_at: str
    problem_type: ProblemType = ProblemType.EXTERNAL_AERO
    description: str = ""
    input_step_file: Optional[str] = None
    geometry_file: Optional[str] = None
    mesh_file: Optional[str] = None
    case_data_file: Optional[str] = None
    domain_config: Optional[DomainConfig] = None
    mesh_config: Optional[MeshConfig] = None
    solver_config: Optional[SolverConfig] = None
    export_config: Optional[ExportConfig] = None
    postprocess_config: Optional[PostProcessConfig] = None
    latest_summary: Optional[Dict[str, Any]] = None
    latest_diagnostics: Optional[DiagnosticsReport] = None
    stage_status: Dict[str, str] = Field(default_factory=dict)
