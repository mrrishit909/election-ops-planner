"""Arrival forecasts from past turnout timing, the queue simulation per place with bands, the resource planner (CP-SAT over spare
devices and skilled workers), supply buffers, and the public view's redaction. No voter preference, persuasion or ballot-choice
logic exists here or anywhere in this service."""
import numpy as np

from . import world

VERSION = "election-ops-1"
RUNS = 20


def forecast(w, place_idx, runs=200, seed=0):
    """Expected arrivals per hour at a place with an 80% band: turnout rate drawn from the past elections' spread for its precincts,
    timing drawn around the place's past hourly shares. -> dict"""
    r = np.random.default_rng([w["seed"], seed, place_idx])
    pl = w["places"][place_idx]
    precs = [p for p in w["precincts"] if p["place"] == place_idx]
    past_rates = np.array([[h["turnout"][p["idx"]] for h in w["history"]] for p in precs])          # precinct × election
    timing_hist = np.array([h["timing"][place_idx] for h in w["history"]])
    mean_timing = timing_hist.mean(axis=0)
    samples = np.zeros((runs, len(world.HOURS)))
    for k in range(runs):
        rates = np.clip(past_rates.mean(axis=1) + r.normal(0, past_rates.std(axis=1) + 0.03), 0.2, 0.95)
        voters = float(sum(p["registered"] * rt for p, rt in zip(precs, rates)))
        timing = r.dirichlet(mean_timing * 150)
        samples[k] = voters * timing
    exp = samples.mean(axis=0)
    return {"place": place_idx, "registered": sum(p["registered"] for p in precs), "expected_voters": round(float(samples.sum(axis=1).mean())), "voters_p10": round(float(np.quantile(samples.sum(axis=1), 0.1))), "voters_p90": round(float(np.quantile(samples.sum(axis=1), 0.9))),
            "hourly": [{"hour": h, "expected": round(float(exp[i]), 1), "p10": round(float(np.quantile(samples[:, i], 0.1)), 1), "p90": round(float(np.quantile(samples[:, i], 0.9)), 1)} for i, h in enumerate(world.HOURS)], "samples": samples,
            "basis": {"elections": [h["election"] for h in w["history"]], "turnout_rates_seen": [round(float(x), 3) for x in sorted(set(np.round(past_rates.flatten(), 3)))][:6], "peak_hours": [world.HOURS[i] for i in np.argsort(mean_timing)[-3:][::-1]]}}


def simulate(w, place_idx, devices_by_hour, booths, tabulators, fc=None, runs=RUNS, seed=0, observed=None, from_hour=None):
    """Monte Carlo of the place's day: arrivals drawn from the forecast samples (or fixed to what was observed before `from_hour`),
    the queue run minute by minute per draw. -> hourly P10/P50/P90 of the voter's wait and the queue, plus KPIs."""
    fc = fc or forecast(w, place_idx)
    r = np.random.default_rng([w["seed"], seed, place_idx, 7])
    rows_all = []
    for k in range(runs):
        arr = [int(x) for x in np.round(fc["samples"][r.integers(0, len(fc["samples"]))])]
        if observed is not None and from_hour is not None:
            for i, h in enumerate(world.HOURS):
                if h < from_hour and i < len(observed):
                    arr[i] = observed[i]
        rows_all.append(world.simulate_place(arr, devices_by_hour, booths, tabulators, seed=int(r.integers(0, 10 ** 9))))
    hourly = []
    for i, h in enumerate(world.HOURS):
        p90s = np.array([rows[i]["p90_wait_min"] for rows in rows_all])
        means = np.array([rows[i]["mean_wait_min"] for rows in rows_all])
        qs = np.array([rows[i]["queue_at_end"] for rows in rows_all])
        hourly.append({"hour": h, "devices": devices_by_hour[i], "wait_p90": {"p10": round(float(np.quantile(p90s, 0.1)), 1), "p50": round(float(np.median(p90s)), 1), "p90": round(float(np.quantile(p90s, 0.9)), 1)}, "wait_mean_p50": round(float(np.median(means)), 1), "queue_p50": round(float(np.median(qs))), "queue_p90": round(float(np.quantile(qs, 0.9)))})
    first = 0 if from_hour is None else next((i for i, h in enumerate(world.HOURS) if h + 1 > from_hour), len(world.HOURS) - 1)     # KPIs cover the rest of the day only
    worst = np.array([max(rows[i]["p90_wait_min"] for i in range(first, len(world.HOURS))) for rows in rows_all])
    close_q = np.array([rows[-1]["queue_at_end"] for rows in rows_all])
    return {"place": place_idx, "runs": runs, "hourly": hourly, "kpis": {"worst_hour_p90_wait": {"p50": round(float(np.median(worst)), 1), "p90": round(float(np.quantile(worst, 0.9)), 1)}, "in_line_at_close": {"p50": round(float(np.median(close_q))), "p90": round(float(np.quantile(close_q, 0.9)))}, "meets_standard": bool(np.median(worst) <= world.TARGET_WAIT_P90)}}


def resources_needed(w, place_idx, fc, max_add=40, runs=8):
    """The fewest check-in devices and booths with which the place meets the standard: start from the expected peak hour at the
    service rates with 5% headroom, then add to whichever station is binding until the simulation says the worst hour's P90 wait
    (median across runs) is under 30 minutes. -> (devices, booths, simulation at that level)"""
    pl = w["places"][place_idx]
    peak = max(h["expected"] for h in fc["hourly"])
    dev = max(2, int(np.ceil(peak / (60 / world.CHECKIN_MIN) * 1.05)))
    booths = max(4, int(np.ceil(peak / (60 / world.BOOTH_MIN) * 1.05)))
    dev, booths = max(dev, min(pl["checkin_devices"], dev)), max(booths, min(pl["booths"], booths))
    s = None
    for _ in range(max_add):
        s = simulate(w, place_idx, [dev] * len(world.HOURS), booths, pl["tabulators"], fc=fc, runs=runs)
        if s["kpis"]["meets_standard"]:
            break
        # add to the binding station: booths if their service rate is the lower one
        if booths * 60 / world.BOOTH_MIN <= dev * 60 / world.CHECKIN_MIN:
            booths += 1
        else:
            dev += 1
    return dev, booths, s


def staff_needed(pl, devices):
    """One worker per check-in device, one per tabulator, a lead, and one with accessibility training where the place is accessible."""
    return {"checkin": devices, "tabulator": pl["tabulators"], "lead": 1, "accessibility": 1 if pl["accessible"] else 0}


def plan_resources(w, forecasts, spares, workers, time_limit_s=5):
    """CP-SAT: move spare check-in devices and booths to the places that need them (a place never loses equipment; the pools are the
    limit), minimising the shortfall weighted by expected voters; then assign skilled workers nearest-first and report unfilled roles."""
    from ortools.sat.python import cp_model
    needs = {}
    for pl in w["places"]:
        d, b, s = resources_needed(w, pl["idx"], forecasts[pl["idx"]])
        needs[pl["idx"]] = {"have_dev": pl["checkin_devices"], "need_dev": d, "have_booth": pl["booths"], "need_booth": b, "sim": s}
    mdl = cp_model.CpModel()
    add_d = {i: mdl.NewIntVar(0, spares["checkin"], f"ad{i}") for i in needs}
    add_b = {i: mdl.NewIntVar(0, spares["booth"], f"ab{i}") for i in needs}
    short_d = {i: mdl.NewIntVar(0, 100, f"sd{i}") for i in needs}
    short_b = {i: mdl.NewIntVar(0, 100, f"sb{i}") for i in needs}
    mdl.Add(sum(add_d.values()) <= spares["checkin"])
    mdl.Add(sum(add_b.values()) <= spares["booth"])
    for i, nd in needs.items():
        mdl.Add(nd["have_dev"] + add_d[i] + short_d[i] >= nd["need_dev"])
        mdl.Add(add_d[i] <= max(0, nd["need_dev"] - nd["have_dev"]))
        mdl.Add(nd["have_booth"] + add_b[i] + short_b[i] >= nd["need_booth"])
        mdl.Add(add_b[i] <= max(0, nd["need_booth"] - nd["have_booth"]))
    weights = {i: max(1, forecasts[i]["expected_voters"] // 100) for i in needs}
    flag = {i: mdl.NewBoolVar(f"f{i}") for i in needs}
    for i in needs:
        mdl.Add(short_d[i] + short_b[i] <= 200 * flag[i])                                             # the place is still short of the standard
    mdl.Minimize(10_000 * sum(flag.values()) + sum(weights[i] * (3 * short_d[i] + short_b[i]) for i in needs))      # first bring as many places as possible to standard, then the weighted shortfall; a device is worth about three booths
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_s
    st = solver.Solve(mdl)
    pool = {k: dict(x) for k, x in enumerate(workers)}
    assignments, unfilled = [], []
    for pl in sorted(w["places"], key=lambda pl: -forecasts[pl["idx"]]["expected_voters"]):
        devs = needs[pl["idx"]]["have_dev"] + solver.Value(add_d[pl["idx"]])
        req = staff_needed(pl, devs)
        for skill in ("lead", "accessibility", "tabulator", "checkin"):
            for _ in range(req[skill]):
                cands = [k for k, x in pool.items() if skill in x["skills"]]
                if not cands:
                    unfilled.append({"place": pl["idx"], "skill": skill})
                    continue
                k = min(cands, key=lambda k_: abs(pool[k_]["home"][0] - pl["at"][0]) + abs(pool[k_]["home"][1] - pl["at"][1]))
                x = pool.pop(k)
                assignments.append({"place": pl["idx"], "worker": x["idx"], "token": x["token"], "role": skill, "travel_km": round(abs(x["home"][0] - pl["at"][0]) + abs(x["home"][1] - pl["at"][1]), 1)})
    items = []
    for pl in w["places"]:
        nd = needs[pl["idx"]]
        ad, ab = solver.Value(add_d[pl["idx"]]), solver.Value(add_b[pl["idx"]])
        fc = forecasts[pl["idx"]]
        items.append({"place": pl["idx"], "name": pl["name"], "kind": pl["kind"], "accessible": pl["accessible"], "registered": fc["registered"], "expected_voters": fc["expected_voters"], "voters_p90": fc["voters_p90"],
                      "devices": {"have": nd["have_dev"], "needed": nd["need_dev"], "added": ad, "short": solver.Value(short_d[pl["idx"]])}, "booths": {"have": nd["have_booth"], "needed": nd["need_booth"], "added": ab, "short": solver.Value(short_b[pl["idx"]])}, "tabulators": pl["tabulators"],
                      "staff": staff_needed(pl, nd["have_dev"] + ad), "staff_assigned": sum(1 for x in assignments if x["place"] == pl["idx"]), "supplies": {k: int(np.ceil(fc["voters_p90"] * v)) for k, v in world.SUPPLIES.items()},
                      "meets_standard_as_is": nd["have_dev"] >= nd["need_dev"] and nd["have_booth"] >= nd["need_booth"], "meets_standard_after": solver.Value(short_d[pl["idx"]]) == 0 and solver.Value(short_b[pl["idx"]]) == 0})
    return {"status": solver.StatusName(st), "items": items, "devices_moved": int(sum(solver.Value(v) for v in add_d.values())), "booths_moved": int(sum(solver.Value(v) for v in add_b.values())), "spares_left": {"checkin": spares["checkin"] - int(sum(solver.Value(v) for v in add_d.values())), "booth": spares["booth"] - int(sum(solver.Value(v) for v in add_b.values()))},
            "places_short_as_is": sum(1 for it in items if not it["meets_standard_as_is"]), "places_short_after": sum(1 for it in items if not it["meets_standard_after"]), "assignments": assignments, "unfilled_roles": unfilled, "workers_unassigned": len(pool)}


PUBLIC_FIELDS = ("name", "accessible", "status", "open", "close", "wait_bucket", "last_updated")


def public_view(rows):
    """The public status: name, hours, accessibility, an operational status and a wait bucket. Nothing about registration, turnout,
    arrivals, precincts, staff, equipment counts or incidents' details leaves this function."""
    out = []
    for r in rows:
        wait = r.get("estimated_wait_min")
        bucket = "unknown" if wait is None else "under 15 min" if wait < 15 else "15 to 30 min" if wait < 30 else "30 to 60 min" if wait < 60 else "over an hour"
        out.append({"name": r["name"], "accessible": bool(r["accessible"]), "status": r["status"], "open": f"{world.OPEN:02d}:00", "close": f"{world.CLOSE:02d}:00", "wait_bucket": bucket, "last_updated": r.get("last_updated")})
    return out
