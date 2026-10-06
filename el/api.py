"""Public API (modular monolith). Blueprint services map to: precincts and polling places (the load), resource-planner,
queue-simulation, inventory, dispatch, incidents, public-status (a redacted view) and audit. Not built: a road network, an EMS
adapter, voter rolls. Nothing in this service models, stores or infers how anyone votes; it counts people in a line.

    uvicorn el.api:app          python -m core.jobs el.api      # the worker
"""
import datetime
import functools
import uuid
from typing import Literal

import numpy as np
from fastapi import Depends, Header, Query
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from core import audit, db, jobs
from core.app import Ctx, Problem, create_app, run

from . import engine, world

PUBLIC = {"public:read"}
READ = PUBLIC | {"ops:read", "jobs:read"}
WORK = READ | {"planning:run", "incidents:write", "inventory:write", "dispatch:write"}
PERMISSIONS = {"public": PUBLIC, "coordinator": WORK, "election_director": WORK | {"election:load", "audit:read"}}
app = create_app("election-ops-planner", PERMISSIONS)
auth = app.state.auth
IdemKey = Header(None, alias="Idempotency-Key")
DAY = datetime.date(2026, 11, 3)


def ts(hour):
    h = int(hour)
    return datetime.datetime.combine(DAY, datetime.time(h, int(round((hour - h) * 60)) % 60), tzinfo=datetime.timezone.utc)


def hhmm(hour):
    hour = float(hour)
    return f"{int(hour):02d}:{int(round((hour - int(hour)) * 60)):02d}"


def worker_ctx(job):
    return Ctx(job["tenant_id"], uuid.UUID(job["payload"]["actor_id"]), "worker", "system")


def election(c):
    e = c.execute("SELECT * FROM elections").fetchone()
    if not e:
        raise Problem(409, "no_election", "load an election first: POST /v1/election:load")
    return e, world.build(e["model_seed"])


def plid(t, i):
    return uuid.uuid5(t, f"place-{i}")


@functools.lru_cache(maxsize=4)
def forecasts(seed):
    w = world.build(seed)
    return {pl["idx"]: engine.forecast(w, pl["idx"]) for pl in w["places"]}


@functools.lru_cache(maxsize=4)
def day_truth(seed):
    return world.truth(world.build(seed))


def devices_at(c, place_id):
    """Check-in devices in service at a place now, from the equipment table."""
    return c.execute("SELECT count(*) AS n FROM equipment WHERE location_id = %s AND equipment_type = 'checkin' AND status = 'in service'", [place_id]).fetchone()["n"]


def booths_at(c, place_id):
    return c.execute("SELECT count(*) AS n FROM equipment WHERE location_id = %s AND equipment_type = 'booth' AND status = 'in service'", [place_id]).fetchone()["n"]


def observed_arrivals(c, place_id, upto_hour):
    """Hourly arrivals the place has reported so far (check-in counts), by hour from opening."""
    rows = c.execute("SELECT ts, queue_len FROM queue_observations WHERE polling_place_id = %s AND source = 'checkin count' ORDER BY ts", [place_id]).fetchall()
    out = []
    for r in rows:
        h = r["ts"].hour
        if h < upto_hour:
            out.append(int(r["queue_len"]))
    return out


# ---------------------------------------------------------------- load

class LoadIn(BaseModel):
    seed: int = Field(17, ge=0, le=10 ** 6)


@app.post("/v1/election:load", status_code=202, tags=["election"], summary="(+) Load the invented county at 10:30 on election day: 25 polling places, 60 precincts, equipment, poll workers, supplies, three past elections of turnout timing, and the morning's queue reports")
def load_election(body: LoadIn, ctx: Ctx = Depends(auth("election:load")), idem: str | None = IdemKey):
    def work(c):
        if c.execute("SELECT 1 FROM elections LIMIT 1").fetchone():
            raise Problem(409, "election_exists")
        return 202, jobs.enqueue(c, ctx, "election.load", body.model_dump())
    return run(ctx, idem, body, work)


@jobs.handler("election.load")
def load_job(c, job):
    t, seed = job["tenant_id"], job["payload"]["seed"]
    w = world.build(seed)
    eid = uuid.uuid5(t, "election")
    c.execute("INSERT INTO elections (id, tenant_id, name, model_seed, election_date, clock_hour) VALUES (%s,%s,'General election, Riverbend County',%s,%s,%s)", [eid, t, seed, DAY, world.NOW_HOUR])
    db.load(c, "polling_places", ["id", "tenant_id", "name", "geom_x", "geom_y", "capacity", "accessible", "open_time", "close_time", "kind", "status", "sim_index"], [(plid(t, p["idx"]), t, p["name"], p["at"][0], p["at"][1], p["booths"], p["accessible"], datetime.time(world.OPEN), datetime.time(world.CLOSE), p["kind"], "open", p["idx"]) for p in w["places"]])
    db.load(c, "precincts", ["id", "tenant_id", "code", "registered_count", "polling_place_id"], [(uuid.uuid5(t, f"precinct-{p['idx']}"), t, p["code"], p["registered"], plid(t, p["place"])) for p in w["precincts"]])
    eq = []
    for p in w["places"]:
        for kind, n in (("checkin", p["checkin_devices"]), ("tabulator", p["tabulators"]), ("booth", p["booths"])):
            for k in range(n):
                eq.append((uuid.uuid5(t, f"eq-{kind}-{p['idx']}-{k}"), t, kind, f"{kind[:2].upper()}-{seed:03d}-{p['idx']:02d}{k:03d}", "in service", plid(t, p["idx"])))
    for kind, n in world.SPARES.items():
        for k in range(n):
            eq.append((uuid.uuid5(t, f"spare-{kind}-{k}"), t, kind, f"{kind[:2].upper()}-{seed:03d}-SP{k:03d}", "spare", None))
    db.load(c, "equipment", ["id", "tenant_id", "equipment_type", "serial_no", "status", "location_id"], eq)
    db.load(c, "poll_workers", ["id", "tenant_id", "worker_token", "skills", "shift_start", "shift_end"], [(uuid.uuid5(t, f"worker-{x['idx']}"), t, x["token"], x["skills"], ts(6), ts(21)) for x in w["workers"]])
    fcs = forecasts(seed)
    db.load(c, "inventory", ["polling_place_id", "item_type", "qty_planned", "qty_on_hand", "tenant_id"], [(plid(t, p["idx"]), item, int(np.ceil(fcs[p["idx"]]["expected_voters"] * per)), int(np.ceil(fcs[p["idx"]]["expected_voters"] * per)), t) for p in w["places"] for item, per in world.SUPPLIES.items()])
    # the morning so far: hourly check-in counts and queue reports from each place, from what really happened
    tr = day_truth(seed)
    obs = []
    for p in w["places"]:
        for i, h in enumerate(world.HOURS):
            if h + 1 <= world.NOW_HOUR:
                row = tr["queue"][p["idx"]][i]
                obs.append((plid(t, p["idx"]), ts(h + 1), tr["arrivals"][p["idx"]][i], None, t, "checkin count"))
                obs.append((plid(t, p["idx"]), ts(h + 0.5), row["queue_at_end"], row["mean_wait_min"], t, "poll worker"))
    db.load(c, "queue_observations", ["polling_place_id", "ts", "queue_len", "estimated_wait_min", "tenant_id", "source"], obs)
    out = {"election_id": eid, "date": str(DAY), "clock": "10:30", "polling_places": len(w["places"]), "precincts": len(w["precincts"]), "registered": sum(p["registered"] for p in w["precincts"]), "expected_voters": sum(f["expected_voters"] for f in fcs.values()), "expected_voters_p10_p90": [sum(f["voters_p10"] for f in fcs.values()), sum(f["voters_p90"] for f in fcs.values())],
           "equipment": {"checkin": sum(p["checkin_devices"] for p in w["places"]), "tabulators": sum(p["tabulators"] for p in w["places"]), "booths": sum(p["booths"] for p in w["places"]), "spares": world.SPARES}, "poll_workers": len(w["workers"]), "accessible_places": sum(p["accessible"] for p in w["places"]), "past_elections": [h["election"] for h in w["history"]],
           "peak_hours": {k: v["peak_hours"] for k, v in ((pl["kind"], fcs[pl["idx"]]["basis"]) for pl in w["places"])}, "morning_so_far": {"checked_in": sum(sum(tr["arrivals"][p["idx"]][:3]) for p in w["places"]), "places_over_30_min": sum(1 for p in w["places"] if any((x["p90_wait_min"] or 0) > 30 for x in tr["queue"][p["idx"]][:3]))},
           "scope": "operational counts only: arrivals, queues, equipment, staff and supplies; no voter identities, preferences or ballot choices exist in this system",
           "simulation_truth": {"what": "the day as it really unfolds if nothing is done, which the models never see", "turnout_voters": int(sum(sum(a) for a in tr["arrivals"].values())), "places_over_30_min_any_hour": sum(1 for p in w["places"] if max(x["p90_wait_min"] for x in tr["queue"][p["idx"]][:13]) > 30), "in_line_at_close": int(sum(tr["queue"][p["idx"]][-1]["queue_at_end"] for p in w["places"])), "device_failure": {**w["demo_failure"], "place_name": w["places"][w["demo_failure"]["place"]]["name"]}}}
    audit.record(c, worker_ctx(job), "election.loaded", "election", eid, {"places": len(w["places"]), "clock": world.NOW_HOUR})
    return out


# ---------------------------------------------------------------- planning and simulation

class PlanIn(BaseModel):
    apply: bool = Field(True, description="move the spare equipment and assign the workers as the plan says")
    reserve_checkin: int = Field(3, ge=0, le=20, description="check-in devices kept at the depot for failures")
    reserve_booth: int = Field(4, ge=0, le=50, description="booths kept at the depot")
    reserve_workers: int = Field(6, ge=0, le=50, description="check-in-skilled workers kept unassigned for dispatch")


@app.post("/v1/planning/resources", status_code=201, tags=["planning"], summary="For every polling place: expected voters with a band, devices and booths needed to meet the 30-minute standard, spare equipment moved where it closes the most gaps (CP-SAT), poll workers assigned by skill, and supplies with buffers")
def plan(body: PlanIn, ctx: Ctx = Depends(auth("planning:run")), idem: str | None = IdemKey):
    def work(c):
        e, w = election(c)
        spares = {k: c.execute("SELECT count(*) AS n FROM equipment WHERE equipment_type = %s AND status = 'spare'", [k]).fetchone()["n"] for k in world.SPARES}
        reserve = {"checkin": body.reserve_checkin, "booth": body.reserve_booth}
        spares = {k: max(0, v - reserve.get(k, 0)) for k, v in spares.items()}                       # redundancy: the reserve never goes into the plan
        held = [x["idx"] for x in w["workers"] if "checkin" in x["skills"]][-body.reserve_workers:] if body.reserve_workers else []
        workers = [{"idx": x["idx"], "token": x["token"], "skills": x["skills"], "home": x["home"]} for x in w["workers"] if x["idx"] not in held]
        p = engine.plan_resources(w, forecasts(e["model_seed"]), spares, workers)
        pid = uuid.uuid7()
        if body.apply:
            for it in p["items"]:
                for kind, n in (("checkin", it["devices"]["added"]), ("booth", it["booths"]["added"])):
                    for _ in range(n):
                        c.execute("UPDATE equipment SET status = 'in service', location_id = %s WHERE id = (SELECT id FROM equipment WHERE equipment_type = %s AND status = 'spare' LIMIT 1)", [plid(ctx.tenant_id, it["place"]), kind])
                for item, qty in it["supplies"].items():
                    c.execute("UPDATE inventory SET qty_planned = %s, updated_at = now() WHERE polling_place_id = %s AND item_type = %s", [qty, plid(ctx.tenant_id, it["place"]), item])
            c.execute("UPDATE poll_workers SET assigned_place = NULL, role = NULL")
            for a in p["assignments"]:
                c.execute("UPDATE poll_workers SET assigned_place = %s, role = %s WHERE id = %s", [plid(ctx.tenant_id, a["place"]), a["role"], uuid.uuid5(ctx.tenant_id, f"worker-{a['worker']}")])
        summary = {k: v for k, v in p.items() if k not in ("items", "assignments")}
        c.execute("INSERT INTO plans (id, tenant_id, created_by, summary, items) VALUES (%s,%s,%s,%s,%s)", [pid, ctx.tenant_id, ctx.actor_id, Jsonb(jsonable_encoder(summary)), Jsonb(jsonable_encoder(p["items"]))])
        audit.record(c, ctx, "plan.created", "plan", pid, {"applied": body.apply, "devices_moved": p["devices_moved"], "booths_moved": p["booths_moved"], "places_short_after": p["places_short_after"]})
        return 201, {"plan_id": pid, "applied": body.apply, "reserve": {**reserve, "workers": len(held)}, **summary, "items": p["items"], "assignments_count": len(p["assignments"]), "standard": f"90th-percentile wait under {world.TARGET_WAIT_P90} minutes in the worst hour, median over simulated days",
                     "how": "expected arrivals per hour from three past elections' turnout rates and timing for each place's precincts; the fewest devices and booths that meet the standard found by simulation; CP-SAT moves the spare pools to close the most places' gaps first, then the largest weighted shortfall; workers assigned nearest-first by skill, a lead and an accessibility-trained worker where the place is accessible"}
    return run(ctx, idem, body, work)


class Failure(BaseModel):
    place_id: uuid.UUID
    devices_down: int = Field(ge=1, le=20)
    from_hour: float = Field(ge=world.OPEN, le=world.CLOSE)


class SimIn(BaseModel):
    place_ids: list[uuid.UUID] | None = Field(None, description="default: every place")
    failures: list[Failure] = Field(default_factory=list, max_length=5)
    runs: int = Field(20, ge=5, le=100)


@app.post("/v1/simulations/queues", status_code=201, tags=["simulation"], summary="The rest of the day at each place from what has been observed so far: arrivals from the forecast, the queue minute by minute, waits with bands; optional device failures from an hour")
def simulate(body: SimIn, ctx: Ctx = Depends(auth("ops:read")), idem: str | None = IdemKey):
    def work(c):
        e, w = election(c)
        fcs = forecasts(e["model_seed"])
        places = c.execute("SELECT * FROM polling_places" + (" WHERE id = ANY(%s)" if body.place_ids else ""), [body.place_ids] if body.place_ids else []).fetchall()
        if not places:
            raise Problem(404, "place_not_found")
        fails = {f.place_id: f for f in body.failures}
        out, worst = [], []
        for p in places:
            dev_now, booths = devices_at(c, p["id"]), booths_at(c, p["id"])
            dev = [dev_now] * len(world.HOURS)
            f = fails.get(p["id"])
            if f:
                for i, h in enumerate(world.HOURS):
                    if h + 1 > f.from_hour:
                        dev[i] = max(1, dev_now - f.devices_down)
            obs = observed_arrivals(c, p["id"], e["clock_hour"])
            s = engine.simulate(w, p["sim_index"], dev, booths, w["places"][p["sim_index"]]["tabulators"], fc=fcs[p["sim_index"]], runs=body.runs, observed=obs, from_hour=e["clock_hour"])
            out.append({"place_id": p["id"], "name": p["name"], "devices_now": dev_now, "booths": booths, "failure": f and f.model_dump(), "hourly": s["hourly"], "kpis": s["kpis"]})
            worst.append(s["kpis"]["worst_hour_p90_wait"]["p50"])
        audit.record(c, ctx, "simulation.run", "election", e["id"], {"places": len(places), "failures": len(body.failures), "runs": body.runs})
        return 201, {"clock": hhmm(e["clock_hour"]), "places": out, "summary": {"places_meeting_standard": sum(1 for x in out if x["kpis"]["meets_standard"]), "places": len(out), "worst_place": max(out, key=lambda x: x["kpis"]["worst_hour_p90_wait"]["p50"])["name"], "worst_hour_p90_wait_max": max(worst)},
                     "how": f"{body.runs} simulated rests of the day per place: hours already reported keep their counts, later hours draw from the forecast; check-in, booth and tabulator as three stations minute by minute; the wait is from arriving to entering a booth"}
    return run(ctx, idem, body, work)


# ---------------------------------------------------------------- status, incidents, inventory, dispatch

@app.get("/v1/polling-places/{place_id}/status", tags=["status"], summary="One place: precincts, equipment in service, staff by role, supplies against plan, the queue reports so far, open incidents and dispatches on the way")
def place_status(place_id: uuid.UUID, ctx: Ctx = Depends(auth("ops:read"))):
    with db.tx(ctx.tenant_id) as c:
        e, w = election(c)
        p = c.execute("SELECT * FROM polling_places WHERE id = %s", [place_id]).fetchone()
        if not p:
            raise Problem(404, "place_not_found")
        precincts = c.execute("SELECT code, registered_count FROM precincts WHERE polling_place_id = %s ORDER BY code", [place_id]).fetchall()
        equipment = c.execute("SELECT equipment_type, status, count(*) AS n FROM equipment WHERE location_id = %s GROUP BY 1, 2 ORDER BY 1, 2", [place_id]).fetchall()
        staff = c.execute("SELECT role, count(*) AS n FROM poll_workers WHERE assigned_place = %s GROUP BY 1", [place_id]).fetchall()
        inv = c.execute("SELECT item_type, qty_planned, qty_on_hand, updated_at FROM inventory WHERE polling_place_id = %s ORDER BY item_type", [place_id]).fetchall()
        obs = c.execute("SELECT ts, queue_len, estimated_wait_min, source FROM queue_observations WHERE polling_place_id = %s ORDER BY ts", [place_id]).fetchall()
        incidents = c.execute("SELECT id, reported_at, incident_type, severity, status, details FROM incidents WHERE polling_place_id = %s ORDER BY reported_at", [place_id]).fetchall()
        dispatches = c.execute("SELECT id, requested_at, eta, status, cardinality(equipment_ids) AS equipment, cardinality(worker_ids) AS workers FROM dispatches WHERE polling_place_id = %s ORDER BY requested_at", [place_id]).fetchall()
    fc = forecasts(e["model_seed"])[p["sim_index"]]
    checked = sum(int(o["queue_len"]) for o in obs if o["source"] == "checkin count")
    last = next((o for o in reversed(obs) if o["source"] == "poll worker"), None)
    return jsonable_encoder({"place_id": place_id, "name": p["name"], "kind": p["kind"], "accessible": p["accessible"], "status": p["status"], "hours": [str(p["open_time"]), str(p["close_time"])], "clock": hhmm(e["clock_hour"]), "precincts": precincts, "registered": sum(x["registered_count"] for x in precincts),
                             "forecast": {"expected_voters": fc["expected_voters"], "p10": fc["voters_p10"], "p90": fc["voters_p90"], "hourly": fc["hourly"], "basis": fc["basis"]}, "checked_in_so_far": checked, "share_of_expected_so_far": round(checked / max(1, fc["expected_voters"]), 3),
                             "equipment": equipment, "staff": staff, "inventory": [{**dict(i), "short": i["qty_on_hand"] < i["qty_planned"]} for i in inv], "queue_reports": obs, "last_queue_report": last, "incidents": incidents, "dispatches": dispatches})


class IncidentIn(BaseModel):
    place_id: uuid.UUID
    incident_type: Literal["device_failure", "power", "long_line", "accessibility_blocked", "ballot_shortage", "staffing", "other"]
    severity: int = Field(ge=1, le=5)
    details: str = Field(min_length=3, max_length=500)
    reported_at: datetime.datetime | None = None
    devices_affected: int | None = Field(None, ge=0, le=20)


@app.post("/v1/incidents", status_code=201, tags=["incidents"], summary="Report an incident at a place; a device failure takes the devices out of service, and the place's status reflects the worst open incident")
def post_incident(body: IncidentIn, ctx: Ctx = Depends(auth("incidents:write")), idem: str | None = IdemKey):
    def work(c):
        e, w = election(c)
        p = c.execute("SELECT * FROM polling_places WHERE id = %s", [body.place_id]).fetchone()
        if not p:
            raise Problem(404, "place_not_found")
        at = body.reported_at or ts(e["clock_hour"])
        if at.tzinfo is None:
            raise Problem(422, "timezone_required")
        iid = uuid.uuid7()
        c.execute("INSERT INTO incidents (id, tenant_id, polling_place_id, reported_at, incident_type, severity, details, reported_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [iid, ctx.tenant_id, body.place_id, at, body.incident_type, body.severity, body.details, ctx.actor_id])
        failed = []
        if body.incident_type == "device_failure" and body.devices_affected:
            rows = c.execute("SELECT id, serial_no FROM equipment WHERE location_id = %s AND equipment_type = 'checkin' AND status = 'in service' ORDER BY serial_no LIMIT %s", [body.place_id, body.devices_affected]).fetchall()
            if len(rows) < body.devices_affected:
                raise Problem(422, "not_that_many_devices", f"{len(rows)} check-in devices in service at this place")
            for r in rows:
                c.execute("UPDATE equipment SET status = 'failed' WHERE id = %s", [r["id"]])
                failed.append(r["serial_no"])
        status = "disrupted" if body.severity >= 3 else "open"
        c.execute("UPDATE polling_places SET status = %s WHERE id = %s", [status, body.place_id])
        audit.record(c, ctx, "incident.reported", "incident", iid, {"place": p["name"], "type": body.incident_type, "severity": body.severity})
        return 201, {"incident_id": iid, "place_id": body.place_id, "place": p["name"], "status": "open", "place_status": status, "devices_failed": failed, "devices_in_service_now": devices_at(c, body.place_id)}
    return run(ctx, idem, body, work)


class InventoryIn(BaseModel):
    place_id: uuid.UUID
    counts: dict[str, int] = Field(min_length=1)


@app.post("/v1/inventory/update", status_code=201, tags=["inventory"], summary="A poll worker's count of supplies on hand; items below the plan, or below what the forecast's P90 still needs, are flagged")
def inventory_update(body: InventoryIn, ctx: Ctx = Depends(auth("inventory:write")), idem: str | None = IdemKey):
    def work(c):
        e, w = election(c)
        p = c.execute("SELECT * FROM polling_places WHERE id = %s", [body.place_id]).fetchone()
        if not p:
            raise Problem(404, "place_not_found")
        fc = forecasts(e["model_seed"])[p["sim_index"]]
        checked = sum(int(o["queue_len"]) for o in c.execute("SELECT queue_len FROM queue_observations WHERE polling_place_id = %s AND source = 'checkin count'", [body.place_id]))
        remaining_p90 = max(0, fc["voters_p90"] - checked)
        flags = []
        for item, qty in body.counts.items():
            if item not in world.SUPPLIES:
                raise Problem(422, "unknown_item", f"items: {list(world.SUPPLIES)}")
            if qty < 0:
                raise Problem(422, "negative_count")
            row = c.execute("UPDATE inventory SET qty_on_hand = %s, updated_at = now() WHERE polling_place_id = %s AND item_type = %s RETURNING qty_planned", [qty, body.place_id, item]).fetchone()
            need = int(np.ceil(remaining_p90 * world.SUPPLIES[item]))
            if qty < need:
                flags.append({"item": item, "on_hand": qty, "still_needed_p90": need, "short_by": need - qty})
        audit.record(c, ctx, "inventory.updated", "polling_place", body.place_id, {"items": len(body.counts), "shortages": len(flags)})
        return 201, {"place_id": body.place_id, "place": p["name"], "checked_in_so_far": checked, "voters_still_expected_p90": remaining_p90, "updated": len(body.counts), "shortages": flags}
    return run(ctx, idem, body, work)


class DispatchIn(BaseModel):
    place_id: uuid.UUID
    equipment: dict[Literal["checkin", "booth", "tabulator"], int] = Field(default_factory=dict)
    workers: int = Field(0, ge=0, le=10, description="unassigned check-in-skilled workers to send")
    incident_id: uuid.UUID | None = None
    travel_min: int = Field(35, ge=5, le=180)


@app.post("/v1/dispatch", status_code=201, tags=["dispatch"], summary="Send spare equipment and unassigned workers to a place; the equipment is in service on arrival, the incident is marked resolved")
def dispatch(body: DispatchIn, ctx: Ctx = Depends(auth("dispatch:write")), idem: str | None = IdemKey):
    def work(c):
        e, w = election(c)
        p = c.execute("SELECT * FROM polling_places WHERE id = %s", [body.place_id]).fetchone()
        if not p:
            raise Problem(404, "place_not_found")
        eq_ids, wk_ids = [], []
        for kind, n in body.equipment.items():
            rows = c.execute("SELECT id FROM equipment WHERE equipment_type = %s AND status = 'spare' LIMIT %s", [kind, n]).fetchall()
            if len(rows) < n:
                raise Problem(409, "not_enough_spares", f"{len(rows)} spare {kind} left")
            for r in rows:
                c.execute("UPDATE equipment SET status = 'in service', location_id = %s WHERE id = %s", [body.place_id, r["id"]])
                eq_ids.append(r["id"])
        if body.workers:
            rows = c.execute("SELECT id FROM poll_workers WHERE assigned_place IS NULL AND 'checkin' = ANY(skills) LIMIT %s", [body.workers]).fetchall()
            if len(rows) < body.workers:
                raise Problem(409, "not_enough_workers", f"{len(rows)} unassigned check-in workers")
            for r in rows:
                c.execute("UPDATE poll_workers SET assigned_place = %s, role = 'checkin' WHERE id = %s", [body.place_id, r["id"]])
                wk_ids.append(r["id"])
        if not eq_ids and not wk_ids:
            raise Problem(422, "nothing_to_dispatch")
        did = uuid.uuid7()
        eta = ts(e["clock_hour"]) + datetime.timedelta(minutes=body.travel_min)
        c.execute("INSERT INTO dispatches (id, tenant_id, polling_place_id, equipment_ids, worker_ids, eta, incident_id, requested_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", [did, ctx.tenant_id, body.place_id, eq_ids, wk_ids, eta, body.incident_id, ctx.actor_id])
        if body.incident_id:
            c.execute("UPDATE incidents SET status = 'resolved', resolved_at = now() WHERE id = %s AND polling_place_id = %s", [body.incident_id, body.place_id])
            if not c.execute("SELECT 1 FROM incidents WHERE polling_place_id = %s AND status = 'open'", [body.place_id]).fetchone():
                c.execute("UPDATE polling_places SET status = 'open' WHERE id = %s", [body.place_id])
        audit.record(c, ctx, "dispatch.sent", "dispatch", did, {"place": p["name"], "equipment": len(eq_ids), "workers": len(wk_ids), "eta": eta.strftime("%H:%M")})
        return 201, {"dispatch_id": did, "place": p["name"], "equipment_sent": body.equipment, "workers_sent": len(wk_ids), "eta": eta.strftime("%H:%M"), "devices_in_service_on_arrival": devices_at(c, body.place_id), "spares_left": {k: c.execute("SELECT count(*) AS n FROM equipment WHERE equipment_type = %s AND status = 'spare'", [k]).fetchone()["n"] for k in world.SPARES}, "place_status": c.execute("SELECT status FROM polling_places WHERE id = %s", [body.place_id]).fetchone()["status"]}
    return run(ctx, idem, body, work)


@app.get("/v1/public/wait-times", tags=["public"], summary="The public view: each place's name, hours, accessibility, operational status and a wait bucket. No counts, no precincts, no incident details")
def public_wait_times(ctx: Ctx = Depends(auth("public:read"))):
    with db.tx(ctx.tenant_id) as c:
        e, w = election(c)
        rows = c.execute("SELECT p.name, p.accessible, p.status, (SELECT estimated_wait_min FROM queue_observations q WHERE q.polling_place_id = p.id AND q.source = 'poll worker' ORDER BY ts DESC LIMIT 1) AS estimated_wait_min, (SELECT ts FROM queue_observations q WHERE q.polling_place_id = p.id AND q.source = 'poll worker' ORDER BY ts DESC LIMIT 1) AS last_updated FROM polling_places p ORDER BY p.name").fetchall()
    out = engine.public_view([dict(r) for r in rows])
    return jsonable_encoder({"date": str(DAY), "as_of": hhmm(e["clock_hour"]), "places": out, "fields": list(engine.PUBLIC_FIELDS), "note": "operational information only; nothing here identifies a voter or describes a vote"})
