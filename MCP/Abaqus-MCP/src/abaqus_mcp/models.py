"""Structured requests, with no user-supplied executable code."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Contour(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="contour", min_length=1, max_length=80)
    variable: str = Field(default="NT11", min_length=1, max_length=80)
    step: str | None = None
    frame: int = -1
    invariant: Literal["Mises", "Magnitude", "Max. Principal", "Min. Principal", "Mid. Principal", "Tresca", "Pressure", "Inv3"] | None = None
    component: str | None = Field(default=None, min_length=1, max_length=80)
    position: Literal["auto", "NODAL", "INTEGRATION_POINT", "ELEMENT_NODAL", "CENTROID"] = "auto"
    view: Literal["Iso", "IsoZ", "Front", "Back", "Top", "Bottom", "Left", "Right"] = "Iso"
    deformed: bool = False
    deformation_scale: float = Field(default=1.0, ge=0, le=1e6, allow_inf_nan=False)
    minimum: float | None = Field(default=None, allow_inf_nan=False)
    maximum: float | None = Field(default=None, allow_inf_nan=False)
    intervals: int = Field(default=12, ge=2, le=24)
    width: int = Field(default=1800, ge=200, le=8192)
    height: int = Field(default=1200, ge=200, le=8192)
    show_edges: bool = False
    mesh_edges: bool = False
    show_legend: bool = True
    show_triad: bool = True
    show_state: bool = True
    element_sets: list[str] = Field(default_factory=list, max_length=100)
    node_sets: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def constraints(self) -> "Contour":
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", self.name) or self.name in {".", ".."}:
            raise ValueError("Figure name must use letters, digits, period, underscore or hyphen")
        if self.name.endswith(".") or self.name.split(".")[0].upper() in {
            "CON", "PRN", "AUX", "NUL", *["COM%d" % i for i in range(1, 10)],
            *["LPT%d" % i for i in range(1, 10)],
        }:
            raise ValueError("Figure name is reserved on Windows")
        if self.invariant and self.component:
            raise ValueError("Specify either invariant or component")
        if (self.minimum is None) != (self.maximum is None):
            raise ValueError("Supply both minimum and maximum for a fixed color scale")
        if self.minimum is not None and self.minimum >= self.maximum:
            raise ValueError("minimum must be smaller than maximum")
        if self.element_sets and self.node_sets:
            raise ValueError("Select either element_sets or node_sets")
        if any(not name or len(name) > 256 for name in self.element_sets + self.node_sets):
            raise ValueError("Set names must be nonempty and at most 256 characters")
        return self
