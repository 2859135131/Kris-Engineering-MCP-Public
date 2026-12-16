"""Numerical checks against measured quantities with explicit signs, scales and units."""

import csv
import math

from pydantic import BaseModel, Field, FiniteFloat, ConfigDict


class Equation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    unit: str
    terms: dict[str, FiniteFloat] = Field(min_length=1)
    reference: FiniteFloat = 0
    atol: FiniteFloat = Field(ge=0)
    rtol: FiniteFloat = Field(default=0, ge=0)
    scale: FiniteFloat | None = Field(default=None, gt=0)


def measurements(stream, required):
    reader = csv.DictReader(stream)
    headers = reader.fieldnames or []
    if len(headers) != len(set(headers)) or not required.issubset(headers):
        raise ValueError("Expected unique CSV headers including: " + ", ".join(sorted(required)))
    for row in reader:
        if None in row or not all(row.get(key) for key in required):
            raise ValueError("Invalid measurement row")
        yield row


def equations(path, rules):
    if not rules:
        raise ValueError("Supply at least one check")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        data = {}
        for row in measurements(stream, {"metric", "unit", "value"}):
            if row["metric"] in data:
                raise ValueError("Duplicate metric")
            data[row["metric"]] = row
    checks = []
    for rule in rules:
        check = dict(name=rule.name, unit=rule.unit, passed=False)
        try:
            values = []
            for key, weight in rule.terms.items():
                row = data[key]
                if row["unit"] != rule.unit:
                    raise ValueError("Unit mismatch for " + key)
                value = float(row["value"])
                if not math.isfinite(value) or weight == 0:
                    raise ValueError("Nonfinite measurement or zero coefficient")
                term = weight * value
                if not math.isfinite(term):
                    raise ValueError("Nonfinite term")
                values.append(term)
            measured = math.fsum(values)
            scale = (
                rule.scale
                if rule.scale is not None
                else max(abs(rule.reference), max(map(abs, values)))
            )
            error = abs(measured - rule.reference)
            tolerance = rule.atol + rule.rtol * scale
            if not math.isfinite(error) or not math.isfinite(tolerance):
                raise ValueError("Nonfinite balance result")
            check.update(
                measured=measured,
                reference=rule.reference,
                error=error,
                tolerance=tolerance,
                passed=error <= tolerance,
            )
        except (ValueError, KeyError, OverflowError):
            check["reason"] = "Missing metric, invalid measurement, unit mismatch or invalid coefficient"
        checks.append(check)
    return {"ok": all(check["passed"] for check in checks), "checks": checks}


def refinement(path, quantity, unit, tolerance, atol=0):
    if not (0 <= tolerance and 0 <= atol and math.isfinite(tolerance + atol)):
        raise ValueError("Provide finite nonnegative tolerances")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [row for row in measurements(stream, {"metric", "unit", "value", "spacing"})
                if row["metric"] == quantity]
    if len(rows) < 3 or any(row["unit"] != unit for row in rows):
        raise ValueError("Supply >=3 refinements of one quantity in the requested unit")
    try:
        samples = sorted(
            ((float(row["spacing"]), float(row["value"])) for row in rows), reverse=True
        )
    except ValueError:
        raise ValueError("Expected numeric spacings and measurements") from None
    if any(
        spacing <= 0 or not math.isfinite(spacing) or not math.isfinite(value)
        for spacing, value in samples
    ) or len({sample[0] for sample in samples}) != len(samples):
        raise ValueError("Spacings must be distinct, finite, positive values")
    changes = [abs(curr[1] - prev[1]) for prev, curr in zip(samples, samples[1:])]
    bound = atol + tolerance * abs(samples[-1][1])
    if not math.isfinite(bound) or not all(map(math.isfinite, changes)):
        raise ValueError("Nonfinite refinement result")
    return {
        "ok": changes[-1] <= bound and changes[-1] <= changes[-2],
        "quantity": quantity,
        "unit": unit,
        "samples": samples,
        "changes": changes,
        "fine_pair_tolerance": bound,
    }
