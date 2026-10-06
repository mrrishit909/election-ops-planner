"""Integration, end-to-end and security tests against a real Postgres."""
import uuid

import pytest

from core import db, jobs, scenario
from el import world

from .conftest import bearer

DIRECTOR, COORD, PUBLIC, OTHER = bearer("county", "election_director"), bearer("county", "coordinator"), bearer("county", "public"), bearer("other", "election_director")


def test_nothing_works_before_an_election_is_loaded(client):
    assert client.get("/v1/public/wait-times", headers=PUBLIC).json()["code"] == "no_election" and client.post("/v1/planning/resources", headers=COORD, json={}).json()["code"] == "no_election"


@pytest.fixture(scope="module")
def demo(client):
    results, _ = scenario.run(client, drain=jobs.drain)
    return results


def one(sql, params=(), tenant=None):
    with db.tx(tenant) as c:
        return c.execute(sql, params).fetchone()


def test_demo_journey(demo):
    load = demo["load"]["result"]
    w = world.build()
    assert load["polling_places"] == 25 == one("SELECT count(*) AS n FROM polling_places")["n"] and load["registered"] == one("SELECT sum(registered_count) AS n FROM precincts")["n"]
    assert one("SELECT count(*) AS n FROM queue_observations WHERE source = 'checkin count'")["n"] == 25 * 3
    p = demo["plan"]
    assert p["status"] == "OPTIMAL" and p["places_short_after"] < p["places_short_as_is"] and p["devices_moved"] == world.SPARES["checkin"] - 3 and p["reserve"]["checkin"] == 3
    assert one("SELECT count(*) AS n FROM equipment WHERE status = 'spare' AND equipment_type = 'checkin'")["n"] == 0                      # the reserve went out with the dispatch
    s0 = demo["sim0"]
    assert len(s0["places"]) == 25 and s0["summary"]["places_meeting_standard"] < 25
    f = w["demo_failure"]["place"]
    i = demo["incident"]
    assert len(i["devices_failed"]) == 2 and i["place_status"] == "disrupted"
    before = next(x for x in s0["places"] if x["name"] == w["places"][f]["name"])
    after, fixed = demo["sim1"]["places"][0], demo["sim2"]["places"][0]
    assert after["devices_now"] == before["devices_now"] - 2 and fixed["devices_now"] == after["devices_now"] + 3
    assert after["kpis"]["worst_hour_p90_wait"]["p50"] > before["kpis"]["worst_hour_p90_wait"]["p50"] > fixed["kpis"]["worst_hour_p90_wait"]["p50"]
    assert demo["status1"]["status"] == "disrupted" and demo["dispatch"]["place_status"] == "open" and one("SELECT status FROM incidents")["status"] == "resolved"
    assert demo["inv"]["shortages"] and demo["overdraw"]["code"] == "not_enough_spares"
    pub = demo["public"]
    assert len(pub["places"]) == 25 and all(set(x) == set(pub["fields"]) for x in pub["places"]) and demo["denied"]["status"] == 403
    assert demo["audit"]["chain_valid"] and {"election.loaded", "plan.created", "simulation.run", "incident.reported", "dispatch.sent", "inventory.updated"} <= {e["action"] for e in demo["audit"]["events"]}


def test_validation(client, demo):
    post = lambda path, body, h=COORD: client.post(path, headers=h, json=body)     # noqa: E731
    pid = str(uuid.uuid5(uuid.uuid5(uuid.NAMESPACE_DNS, "county.election-ops-planner.example"), "place-0"))
    assert post("/v1/incidents", {"place_id": str(uuid.uuid4()), "incident_type": "power", "severity": 2, "details": "lights out"}).json()["code"] == "place_not_found"
    assert post("/v1/incidents", {"place_id": pid, "incident_type": "device_failure", "severity": 2, "details": "too many", "devices_affected": 19}).json()["code"] == "not_that_many_devices"
    assert post("/v1/incidents", {"place_id": pid, "incident_type": "voter_choice", "severity": 2, "details": "x y z"}).status_code == 422
    assert post("/v1/inventory/update", {"place_id": pid, "counts": {"campaign_flyers": 10}}).json()["code"] == "unknown_item" and post("/v1/inventory/update", {"place_id": pid, "counts": {"ballots": -1}}).json()["code"] == "negative_count"
    assert post("/v1/dispatch", {"place_id": pid}).json()["code"] == "nothing_to_dispatch"
    assert post("/v1/simulations/queues", {"place_ids": [str(uuid.uuid4())]}).json()["code"] == "place_not_found"
    assert client.get(f"/v1/polling-places/{uuid.uuid4()}/status", headers=COORD).status_code == 404


def test_roles_and_the_public_boundary(client, demo):
    assert client.get("/v1/public/wait-times").status_code == 401 and client.get("/v1/public/wait-times", headers=PUBLIC).status_code == 200
    for path in ("/v1/planning/resources", "/v1/simulations/queues", "/v1/incidents", "/v1/inventory/update", "/v1/dispatch"):
        assert client.post(path, headers=PUBLIC, json={}).status_code == 403, path
    assert client.post("/v1/election:load", headers=COORD, json={}).status_code == 403 and client.get("/v1/audit", headers=COORD).status_code == 403 and client.get("/v1/audit", headers=DIRECTOR).status_code == 200
    body = client.get("/v1/public/wait-times", headers=PUBLIC).text
    for word in ("registered", "precinct", "queue_len", "incident", "worker", "serial"):
        assert word not in body, word


def test_another_county_sees_nothing(client, demo, seeded):
    assert client.get("/v1/public/wait-times", headers=OTHER).json()["code"] == "no_election"
    for table in ("elections", "polling_places", "precincts", "equipment", "poll_workers", "inventory", "incidents", "queue_observations", "dispatches", "plans"):
        assert one(f"SELECT count(*) AS n FROM {table}", tenant=seeded["other"])["n"] == 0 < one(f"SELECT count(*) AS n FROM {table}", tenant=seeded["county"])["n"], table
    with pytest.raises(Exception, match="row-level security"), db.tx(seeded["other"]) as c:
        c.execute("INSERT INTO elections (id, tenant_id, name, model_seed, election_date, clock_hour) VALUES (%s,%s,'x',1,'2026-11-03',7)", [uuid.uuid4(), seeded["county"]])


def test_idempotent_writes(client, demo):
    body = {"place_id": demo["incident"]["place_id"], "incident_type": "device_failure", "severity": 3, "details": "two check-in tablets will not boot; line forming at the door", "devices_affected": 2}
    again = client.post("/v1/incidents", headers={**COORD, "Idempotency-Key": "demo-1:incident"}, json=body)
    assert again.status_code == 201 and again.headers["Idempotent-Replay"] == "true" and again.json()["incident_id"] == demo["incident"]["incident_id"] and one("SELECT count(*) AS n FROM incidents")["n"] >= 1
    assert client.post("/v1/incidents", headers={**COORD, "Idempotency-Key": "demo-1:incident"}, json={**body, "severity": 1}).json()["code"] == "idempotency_key_reused"
    assert client.post("/v1/election:load", headers=DIRECTOR, json={"seed": 17}).json()["code"] == "election_exists"
