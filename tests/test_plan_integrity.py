"""Regression tests for the simulated planner's patient-care invariant."""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from badgertwin import planner
from badgertwin.store import ApprovalError, Store

# Allow the same tests to run against the original source before the new exception exists.
Unavailable = getattr(planner, "PlanUnavailable", type("PlanUnavailable", (RuntimeError,), {}))


@pytest.fixture
def tiny_twin():
    return SimpleNamespace(
        weather=pd.DataFrame({"timestamp": pd.date_range(planner.ISOLATED_TIME, periods=72, freq="h"),
                              "outdoor_temp_f": np.full(72, 85.0)}),
        buildings=pd.DataFrame([dict(building_id="TEST-CARE", name="Test care", use="test",
                                     affected_2026=True, patient_care=True, design_cooling_tons=1000.0,
                                     max_indoor_temp_f=80.0, criticality_weight=10, lat=0.0, lon=0.0)]),
        sites=pd.DataFrame([dict(site_id="TEST-SITE", near_building="test", max_units=1,
                                 lat=0.0, lon=0.0)]),
    )


@pytest.mark.parametrize("solver", ["greedy", "auto", "milp"])
def test_impossible_scenario_is_not_a_success(tiny_twin, solver):
    with pytest.raises(Unavailable, match="(?i)simulat"):
        planner.plan_emergency(tiny_twin, planner.PlanInputs(
            plant_capacity_tons=0, budget_usd_per_day=0, solver=solver))


@pytest.mark.parametrize("solver", ["greedy", "auto", "milp"])
def test_feasible_scenario_remains_usable(tiny_twin, solver):
    result = planner.plan_emergency(tiny_twin, planner.PlanInputs(
        plant_capacity_tons=2000, budget_usd_per_day=0, solver=solver))
    assert result.buildings[0]["status"] == "open"
    assert result.buildings[0]["served_pct"] == 100
    assert result.to_dict()["patient_care_checked"] is True


@pytest.mark.parametrize("allocation", [0.0, float("nan")])
def test_bad_solver_candidate_rejected_even_if_marked_open(tiny_twin, monkeypatch, allocation):
    def invalid(*args):
        return np.array([allocation]), np.array([0.0]), np.zeros((1, 3), dtype=int), np.array([True]), {0: []}, "milp (HiGHS)"
    monkeypatch.setattr(planner, "_solve_milp", invalid)
    with pytest.raises(Unavailable, match="patient-care"):
        planner.plan_emergency(tiny_twin, planner.PlanInputs(plant_capacity_tons=2000, solver="milp"))


@pytest.mark.parametrize("flag", [None, False, "true", 1])
def test_unchecked_plan_cannot_collect_signatures(tmp_path, flag):
    s = Store(tmp_path / "store.json")
    candidate = {"cost_usd_per_day": 0, "buildings": [], "solve_status": "ok"}
    if flag is not None:
        candidate["patient_care_checked"] = flag
    p = s.save_plan(None, candidate)
    before = s.snapshot()
    with pytest.raises(ApprovalError, match="patient-care"):
        s.approve_plan(p["id"], {"FP&M director": "A B", "VC for Finance": "C D"})
    assert s.snapshot() == before


def test_checked_plan_keeps_two_person_approval(tiny_twin, tmp_path):
    s = Store(tmp_path / "store.json")
    result = planner.plan_emergency(tiny_twin, planner.PlanInputs(plant_capacity_tons=2000, solver="greedy"))
    p = s.save_plan(None, result.to_dict())
    assert s.approve_plan(p["id"], {"FP&M director": "A B"})["missing"] == ["VC for Finance"]
    assert s.approve_plan(p["id"], {"VC for Finance": "C D"})["plan"]["status"] == "approved"


@pytest.mark.integration
def test_unusable_simulation_api_rejects_preview_and_save(tiny_twin, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from badgertwin import server

    s = Store(tmp_path / "api-store.json")
    monkeypatch.setattr(server, "ds", lambda: tiny_twin)
    monkeypatch.setattr(server, "store", lambda: s)
    c = TestClient(server.app)
    for save in (False, True):
        response = c.post("/api/plan", json={"extra_outage_tons": 50_000,
                                           "budget_usd_per_day": 0,
                                           "solver": "greedy", "save": save})
        assert response.status_code == 422
        assert "patient-care" in response.json()["detail"]
    assert s.snapshot()["plans"] == []
    assert s.snapshot()["audit"] == []
