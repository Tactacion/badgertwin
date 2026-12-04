"""Gap-filling unit tests for health labels/scores, map GeoJSON and leak status
serialization. Complements tests/test_badgertwin.py (which covers the end-to-end
behaviour); these pin down the small contracts those tests rely on."""
from __future__ import annotations

import math

import pytest

from badgertwin.data import load_dataset
from badgertwin.geo import _square, buildings_geojson, network_geojson
from badgertwin.health import ACT, WATCH, health_scores, risk_label
from badgertwin.leak import LeakStatus, Suspect


@pytest.fixture(scope="module")
def ds():
    return load_dataset()


# --- risk_label: thresholds are inclusive (>=) -------------------------------

@pytest.mark.parametrize("risk, label", [
    (0.0, "Normal"), (WATCH - 1e-9, "Normal"), (WATCH, "Watch"),
    (ACT - 1e-9, "Watch"), (ACT, "Act"), (1.0, "Act"),
])
def test_risk_label_boundaries(risk, label):
    """Exactly 0.25 is Watch and exactly 0.5 is Act; just below stays in the lower band."""
    assert risk_label(risk) == label


# --- health_scores output contract ---------------------------------------------

def test_health_scores_one_row_per_asset(ds):
    """Every pipe, chiller and pump appears exactly once."""
    df = health_scores(ds)
    assert len(df) == len(ds.pipes) + len(ds.chillers) + len(ds.pumps)
    assert df.asset_id.is_unique
    assert set(df.asset_type) == {"pipe", "chiller", "pump"}


def test_health_scores_risk_in_unit_interval_sorted_and_labelled(ds):
    """risk = 1 - exp(-lambda) is in [0, 1); rows sort by risk; labels follow risk_label."""
    df = health_scores(ds)
    assert df.risk.between(0, 1).all()
    assert df.risk.is_monotonic_decreasing
    assert (df.label == df.risk.map(risk_label)).all()
    assert "lam" not in df.columns


def test_every_asset_has_drivers_text(ds):
    """The UI explains each score, so every row must list at least its age."""
    df = health_scores(ds)
    assert df.drivers.str.contains("years old").all()


# --- geo -----------------------------------------------------------------------------

def test_square_is_closed_ring_of_requested_size():
    """Fallback footprint: a closed 5-point ring 2*half_m wide in metres at that latitude."""
    lat, lon = 43.07, -89.40
    ring = _square(lat, lon, half_m=22.0)
    assert len(ring) == 5 and ring[0] == ring[-1]
    width_m = (ring[1][0] - ring[0][0]) * 111_320 * math.cos(math.radians(lat))
    height_m = (ring[2][1] - ring[1][1]) * 111_320
    assert width_m == pytest.approx(44.0, rel=1e-9)
    assert height_m == pytest.approx(44.0, rel=1e-9)


def test_buildings_fall_back_to_approximate_squares_without_osm(ds, tmp_path):
    """With no OSM file in data_dir, every building still gets a closed polygon
    marked footprint='approximate' and height = levels * 4.2 m."""
    fc = buildings_geojson(ds, tmp_path)
    assert fc["type"] == "FeatureCollection"
    assert len(fc["features"]) == len(ds.buildings)
    for f, b in zip(fc["features"], ds.buildings.itertuples()):
        ring = f["geometry"]["coordinates"][0]
        assert ring[0] == ring[-1]
        assert f["properties"]["footprint"] == "approximate"
        assert f["properties"]["height"] == pytest.approx(round(float(b.levels) * 4.2, 1))


def test_network_geojson_links_pipes_to_their_nodes(ds):
    """Each pipe becomes a 2-point LineString whose ends are its from/to node coordinates."""
    net = network_geojson(ds)
    nodes = ds.nodes.set_index("node_id")
    assert len(net["pipes"]["features"]) == len(ds.pipes)
    for f, p in zip(net["pipes"]["features"], ds.pipes.itertuples()):
        a, b = f["geometry"]["coordinates"]
        assert a == [nodes.at[p.from_node, "lon"], nodes.at[p.from_node, "lat"]]
        assert b == [nodes.at[p.to_node, "lon"], nodes.at[p.to_node, "lat"]]
    assert len(net["plants"]["features"]) == len(ds.plants)
    assert len(net["hubs"]["features"]) == int((ds.nodes.node_type == "hub").sum())


# --- LeakStatus serialization ----------------------------------------------------

def test_leak_status_to_dict_nests_suspects():
    """to_dict() must turn nested Suspect dataclasses into plain dicts for the JSON API."""
    s = Suspect("P1", "N1", "N2", 0.9, None, 2.5, 0.3, "flow imbalance")
    st = LeakStatus("2026-01-01T00:00", True, "leak", 1.0, 0.5, 0.8, 0.5, None, 3, "low", "Leak", top3=[s])
    d = st.to_dict()
    assert d["top3"] == [dict(pipe_id="P1", from_node="N1", to_node="N2", score=0.9, flow_imbalance_gpm=None,
                              pressure_drop_z=2.5, prior_risk=0.3, reason="flow imbalance")]
    assert d["sensor_faults"] == [] and d["evidence"] == []


def test_leak_status_default_lists_are_not_shared():
    """default_factory: two statuses must not share the same evidence list."""
    a = LeakStatus("t", False, "normal", 0, 0, 0, 0, None, 0, "none", "ok")
    b = LeakStatus("t", False, "normal", 0, 0, 0, 0, None, 0, "none", "ok")
    a.evidence.append("x")
    assert b.evidence == []
