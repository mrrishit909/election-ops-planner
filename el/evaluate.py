"""Measure the arrival forecast, the queue simulation's calibration, the planner's effect and the failure projection on counties the
demo never uses. Writes docs/evaluation.md.

    python -m el.evaluate
"""
import pathlib

import numpy as np

from . import engine, world

OUT = pathlib.Path(__file__).resolve().parents[1] / "docs" / "evaluation.md"
SEEDS = (101, 102, 103)


def table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows])


def worst(rows, first=0):
    return max(r["p90_wait_min"] for r in rows[first:len(world.HOURS)])


def main():
    fc_rows, sim_rows, plan_rows, fail_rows = [], [], [], []
    for seed in SEEDS:
        w = world.build(seed)
        t = world.truth(w, failure=None)
        fcs = {p["idx"]: engine.forecast(w, p["idx"]) for p in w["places"]}
        err_d, err_last, err_flat, err_h, err_h_flat, cover = [], [], [], [], [], []
        for p in w["places"]:
            a = np.array(t["arrivals"][p["idx"]])
            f = fcs[p["idx"]]
            err_d.append(abs(f["expected_voters"] - a.sum()) / a.sum())
            last = sum(pr["registered"] * w["history"][-1]["turnout"][pr["idx"]] for pr in w["precincts"] if pr["place"] == p["idx"])
            err_last.append(abs(last - a.sum()) / a.sum())
            exp = np.array([h["expected"] for h in f["hourly"]])
            err_h.append(np.mean(np.abs(exp - a)))
            err_h_flat.append(np.mean(np.abs(a.sum() / len(a) - a)))                             # even pace, told the true total: the old allocation's assumption
            cover.append(np.mean([h["p10"] <= x <= h["p90"] for h, x in zip(f["hourly"], a)]))
        fc_rows.append([seed, f"{np.mean(err_d):.1%}", f"{np.mean(err_last):.1%}", round(np.mean(err_h), 1), round(np.mean(err_h_flat), 1), f"{np.mean(cover):.0%}"])
        # calibration: does the simulation (from opening, no observations) call the places that really go over 30 minutes?
        tp = fp = fn = tn = 0
        for p in w["places"]:
            s = engine.simulate(w, p["idx"], [p["checkin_devices"]] * len(world.HOURS), p["booths"], p["tabulators"], fc=fcs[p["idx"]], runs=12)
            pred = not s["kpis"]["meets_standard"]
            real = worst(t["queue"][p["idx"]]) > world.TARGET_WAIT_P90
            tp += pred and real
            fp += pred and not real
            fn += real and not pred
            tn += not pred and not real
        sim_rows.append([seed, tp + fn, tp, fp, fn, tn])
        # the plan's effect on the real day: the same arrivals, the planned equipment
        p = engine.plan_resources(w, fcs, {"checkin": world.SPARES["checkin"] - 3, "booth": world.SPARES["booth"] - 4}, w["workers"])
        over0 = over1 = close0 = close1 = 0
        r = np.random.default_rng(seed)
        for it in p["items"]:
            pl = w["places"][it["place"]]
            arr = t["arrivals"][pl["idx"]]
            sd = int(r.integers(0, 10 ** 9))
            q0 = world.simulate_place(arr, [pl["checkin_devices"]] * len(world.HOURS), pl["booths"], pl["tabulators"], seed=sd)
            q1 = world.simulate_place(arr, [pl["checkin_devices"] + it["devices"]["added"]] * len(world.HOURS), pl["booths"] + it["booths"]["added"], pl["tabulators"], seed=sd)
            over0 += worst(q0) > world.TARGET_WAIT_P90
            over1 += worst(q1) > world.TARGET_WAIT_P90
            close0 += q0[-1]["queue_at_end"]
            close1 += q1[-1]["queue_at_end"]
        plan_rows.append([seed, p["places_short_as_is"], p["places_short_after"], over0, over1, close0, close1, f"{p['devices_moved']} + {p['booths_moved']}"])
        # failure: two devices down at 10:30 at the demo site; projection (with the morning observed) against the real day with the failure
        f = w["demo_failure"]["place"]
        pl = w["places"][f]
        tf = world.truth(w)
        obs = tf["arrivals"][f][:3]
        dev = [pl["checkin_devices"]] * 3 + [max(1, pl["checkin_devices"] - 2)] * (len(world.HOURS) - 3)
        proj = engine.simulate(w, f, dev, pl["booths"], pl["tabulators"], fc=fcs[f], runs=20, observed=obs, from_hour=world.NOW_HOUR)
        real = worst(tf["queue"][f], first=3)
        nofail = worst(t["queue"][f], first=3)
        disp = world.simulate_place(tf["arrivals"][f], [pl["checkin_devices"]] * 3 + [pl["checkin_devices"] + 1] * (len(world.HOURS) - 3), pl["booths"], pl["tabulators"], seed=5)
        fail_rows.append([seed, pl["name"], pl["checkin_devices"], round(nofail), round(real), f"{proj['kpis']['worst_hour_p90_wait']['p50']:.0f} ({proj['kpis']['worst_hour_p90_wait']['p90']:.0f})", round(worst(disp, first=3))])
    doc = f"""# Evaluation

Everything here is measured on synthetic counties generated with seeds the demo does not use (`{SEEDS}`): forecasts made from three past
elections, scored against the day the generator then plays. Reproduce with `python -m el.evaluate` (under a minute). The queue model and
the generator share their service rates, which makes the simulation's numbers the floor a real one could reach; real polling places have
provisional ballots, language assistance and people who walk out of the line, none of which are here. Nothing in any of this involves how
anyone votes.

## 1. Arrival forecast

Error in each place's total voters, against registered × the last election's turnout rate; and hourly error, against an even pace
across the day told the true total (the assumption behind the county's original allocation).

{table(["county (seed)", "total error", "last election's rate", "hourly error (voters)", "even pace, true total", "hours inside the 80% band"], fc_rows)}

The total is a little better than last election's rate (7–9% off against 9–10%): turnout moves by a few points from election to election
and three past elections are all the forecast has. The hourly error is about a sixth lower than an even pace that was told the true total,
because the forecast knows where the peaks are; it is still sixty voters an hour at a typical place, which is why the plan is checked by
simulation rather than trusted. The band holds 70–74% of hours, a little narrow for an 80% band.

## 2. Does the simulation call the places that go over 30 minutes?

From opening, with the county's own equipment, twelve simulated days per place against the real day.

{table(["county (seed)", "places really over", "called and over", "called but fine", "over but missed", "fine and called fine"], sim_rows)}

The simulation flags about as many places as really go over, but not the same ones: about a quarter of the places that really go over
are missed, and about a third of those flagged turn out fine. The errors are the forecast's: a place whose real turnout came in above
its past rates looks fine beforehand. Planning on the forecast's high case instead of its middle would catch more and flag more.

## 3. The plan on the real day

The same real arrivals run through each place twice: with the county's allocation, and with the plan's moves from the depot (three devices
and four booths held back for failures).

{table(["county (seed)", "short of standard (plan's view, before)", "after", "really over 30 min, before", "after", "in line at 20:00, before", "after", "moved (devices + booths)"], plan_rows)}

The plan's own view is far rosier than the real day. By the planner's simulation it brings eight or nine more places to standard;
on the real arrivals it brings one, and cuts the people still in line at close by 11–35%. Five devices and sixteen booths are not much
against a county that is short at most of its places, and the places the planner chose were the ones a device or two short in its
forecast, some of which the real day did not stress. The planner also maximises the number of places brought to standard, so a place
far short can get nothing while two places a device short get one each; the demo's worst place is that case, and then it is the one
that fails.

## 4. Two devices down at 10:30

At each county's demo site: the worst afternoon hour's 90th-percentile wait on the real day without the failure, with it, the
projection the simulation made at 10:30 (median, and its high case), and the real day with three devices dispatched at 10:30, one more than the place had before the failure.

{table(["county (seed)", "site", "devices", "no failure (min)", "with failure (min)", "projected at 10:30, median (high)", "three dispatched"], fail_rows)}

The projection sees the failure's size, which is what the dispatch decision needs. Its median was low in two of the three counties
(248 against 326 minutes; 98 against 156) and its high case covered the real outcome in all three. Three devices dispatched (one more than
the place had before the failure) bring the real worst hour below the no-failure day in every county.

## 5. What is not measured

- Travel times on a road network; the dispatch ETA is a stated number.
- Staffing beyond role counts, and supply consumption beyond ballots per voter.
- Anything about voters as people. The system has no voter records.
"""
    OUT.write_text(doc)
    print(doc)


if __name__ == "__main__":
    main()
