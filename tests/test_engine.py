"""Unit tests for the county simulator, the forecast, the queue simulation, the planner and the public redaction: no database."""
import numpy as np

from el import engine, world

W = world.build()


def test_county_is_deterministic_and_every_place_has_precincts():
    assert world.build()["places"] is W["places"] and len(W["places"]) == 25 and len(W["precincts"]) == 60
    assert all(world.registered_at(W, p["idx"]) > 0 for p in W["places"]) and all(p["checkin_devices"] >= 2 and p["booths"] >= 4 for p in W["places"])
    t = world.truth(W)
    assert t["devices"][W["demo_failure"]["place"]][3] == W["places"][W["demo_failure"]["place"]]["checkin_devices"] - 2 and t["devices"][W["demo_failure"]["place"]][2] == W["places"][W["demo_failure"]["place"]]["checkin_devices"]
    assert world.truth(W)["arrivals"] == t["arrivals"]


def test_queue_has_no_wait_with_spare_capacity_and_grows_when_devices_fail():
    calm = world.simulate_place([60] * 13, [6] * 13, 30, 3, seed=1)
    assert max(r["p90_wait_min"] for r in calm[:13]) < 6 and calm[-1]["queue_at_end"] <= 2
    full = world.simulate_place([250] * 13, [6] * 13, 30, 3, seed=1)
    cut = world.simulate_place([250] * 13, [6] * 3 + [4] * 10, 30, 3, seed=1)
    assert max(r["p90_wait_min"] for r in cut[:13]) > max(r["p90_wait_min"] for r in full[:13]) and cut[-1]["queue_at_end"] >= full[-1]["queue_at_end"]
    assert sum(r["arrivals"] for r in full[:13]) == 250 * 13


def test_forecast_is_close_to_the_day_and_peaks_where_the_profile_says():
    t = world.truth(W, failure=None)
    err, cover = [], []
    for p in W["places"]:
        fc = engine.forecast(W, p["idx"])
        a = t["arrivals"][p["idx"]]
        err.append(abs(fc["expected_voters"] - sum(a)) / max(1, sum(a)))
        cover.append(np.mean([h["p10"] <= x <= h["p90"] for h, x in zip(fc["hourly"], a)]))
        assert fc["voters_p10"] <= fc["expected_voters"] <= fc["voters_p90"]
    assert np.mean(err) < 0.12 and 0.5 <= np.mean(cover) <= 0.95
    fc = engine.forecast(W, 0)
    assert set(fc["basis"]["peak_hours"]) & {7, 17, 18}                                                # the morning or evening peak


def test_planner_respects_pools_and_never_takes_equipment_away():
    fcs = {p["idx"]: engine.forecast(W, p["idx"]) for p in W["places"]}
    p = engine.plan_resources(W, fcs, {"checkin": 5, "booth": 10, "tabulator": 0}, W["workers"])
    assert p["status"] in ("OPTIMAL", "FEASIBLE") and p["devices_moved"] <= 5 and p["booths_moved"] <= 10 and p["places_short_after"] <= p["places_short_as_is"]
    for it in p["items"]:
        assert it["devices"]["added"] >= 0 and it["devices"]["added"] <= max(0, it["devices"]["needed"] - it["devices"]["have"]) and it["staff_assigned"] == sum(it["staff"].values())
        if it["accessible"]:
            assert it["staff"]["accessibility"] == 1
    assert len({a["worker"] for a in p["assignments"]}) == len(p["assignments"])                        # nobody works two places


def test_public_view_carries_only_its_fields():
    rows = [{"name": "A", "accessible": True, "status": "open", "estimated_wait_min": 42.0, "last_updated": "x", "registered": 5000, "queue_len": 80, "incident": "secret"}]
    out = engine.public_view(rows)
    assert set(out[0]) == set(engine.PUBLIC_FIELDS) and out[0]["wait_bucket"] == "30 to 60 min"
    assert engine.public_view([{**rows[0], "estimated_wait_min": None}])[0]["wait_bucket"] == "unknown"
