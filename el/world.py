"""An invented county's election day: 25 polling places serving 60 precincts, three past elections of hourly arrival timing, a
pool of check-in devices, tabulators, booths and poll workers, ballots and supplies, and what really happens on the day: each
place's arrivals hour by hour, the queue that forms, and two check-in devices that fail mid-morning at one site. Everything is a
pure function of a seed. Nothing here is a real county, precinct or voter, and nothing anywhere in this code touches how anyone
votes: arrivals are counted, choices do not exist."""
import functools

import numpy as np

OPEN, CLOSE = 7, 20                                  # polling hours
HOURS = list(range(OPEN, CLOSE))
PROFILE = {"urban": [0.10, 0.08, 0.06, 0.06, 0.09, 0.08, 0.05, 0.05, 0.06, 0.09, 0.12, 0.10, 0.06], "suburban": [0.12, 0.09, 0.06, 0.05, 0.08, 0.08, 0.05, 0.05, 0.06, 0.09, 0.11, 0.10, 0.06], "rural": [0.11, 0.10, 0.08, 0.07, 0.08, 0.07, 0.06, 0.06, 0.07, 0.08, 0.09, 0.08, 0.05]}   # share of the day's arrivals per hour from 07:00; morning, lunch and evening peaks
CHECKIN_MIN, BOOTH_MIN, TABULATE_MIN = 1.6, 5.5, 0.4   # service times per voter (minutes), means
TARGET_WAIT_P90 = 30                                 # the planning standard: 90th-percentile wait under 30 minutes
NOW_HOUR = 10.5                                      # the demo's clock on election day: 10:30
SPARES = {"checkin": 8, "tabulator": 3, "booth": 20}
SUPPLIES = {"ballots": 1.0, "provisional_envelopes": 0.03, "secrecy_sleeves": 0.5, "pens": 0.1, "i_voted_stickers": 1.1}       # per expected voter; ballots one each


@functools.lru_cache(maxsize=8)
def build(seed=17):
    r = np.random.default_rng(seed)
    places, precincts = [], []
    for i in range(25):
        kind = str(r.choice(["urban", "suburban", "rural"], p=[0.36, 0.44, 0.2]))
        places.append({"idx": i, "name": f"{str(r.choice(['Riverbend', 'Oak', 'Mill', 'Lake', 'Hill', 'Cedar', 'Harbor', 'Pine', 'Maple', 'North', 'South', 'Elm']))} {str(r.choice(['Library', 'Elementary', 'Community Center', 'Fire Hall', 'Church Hall', 'Recreation Center', 'Town Hall']))} #{i + 1}", "kind": kind,
                       "at": (round(float(r.uniform(0.5, 19.5)), 2), round(float(r.uniform(0.5, 19.5)), 2)), "accessible": bool(r.random() < 0.84), "rooms": int(r.integers(1, 4)),
                       "checkin_devices": 0, "tabulators": 0, "booths": 0})
    for p in range(60):
        place = int(r.integers(0, 25)) if p >= 25 else p                                   # every place has at least one precinct
        precincts.append({"idx": p, "code": f"P-{seed % 100:02d}{p:03d}", "registered": int(r.integers(700, 3600)), "place": place})
    # equipment as the county allocated it last time: about enough for an average day at an even pace, some places generous, some short
    for pl in places:
        voters = sum(p["registered"] for p in precincts if p["place"] == pl["idx"]) * 0.56
        peak_hour = voters * max(PROFILE[pl["kind"]])
        pl["checkin_devices"] = max(2, int(np.ceil(peak_hour / (60 / CHECKIN_MIN) * float(r.uniform(0.85, 1.3)))))
        pl["booths"] = max(4, int(np.ceil(peak_hour / (60 / BOOTH_MIN) * float(r.uniform(0.9, 1.4)))))
        pl["tabulators"] = max(1, int(np.ceil(peak_hour / (60 / TABULATE_MIN) * 1.3)))
    # the demo's failure hits a mid-sized site where two devices are a real share of capacity
    mid = [pl for pl in places if 4 <= pl["checkin_devices"] <= 7] or places
    busiest = max(mid, key=lambda pl: sum(p["registered"] for p in precincts if p["place"] == pl["idx"]) / pl["checkin_devices"])
    # three past elections: each precinct's turnout rate and each place's hourly timing with noise
    history = []
    for e in range(3):
        rr = np.random.default_rng([seed, 100 + e])
        rates = {p["idx"]: float(np.clip(rr.normal(0.56 + 0.04 * (e - 1), 0.07), 0.3, 0.85)) for p in precincts}
        timing = {}
        for pl in places:
            base = np.array(PROFILE[pl["kind"]])
            noise = rr.dirichlet(base * 120)
            timing[pl["idx"]] = [round(float(x), 4) for x in noise]
        history.append({"election": f"general-{2020 + 2 * e}", "turnout": rates, "timing": timing})
    workers = []
    skills_pool = [["checkin"], ["checkin", "tabulator"], ["checkin", "accessibility"], ["tabulator"], ["checkin", "tabulator", "accessibility"], ["lead", "checkin"]]
    for k in range(430):
        workers.append({"idx": k, "token": f"PW-{seed:03d}-{k:04d}", "skills": list(skills_pool[int(r.integers(0, len(skills_pool)))]), "home": (round(float(r.uniform(0, 20)), 2), round(float(r.uniform(0, 20)), 2))})
    return {"seed": seed, "places": places, "precincts": precincts, "history": history, "workers": workers, "depot": (10.0, 10.0), "demo_failure": {"place": busiest["idx"], "at_hour": NOW_HOUR, "devices_down": 2}}


def registered_at(w, place_idx):
    return sum(p["registered"] for p in w["precincts"] if p["place"] == place_idx)


def truth(w, seed=1, failure="demo"):
    """Election day as it really happens: each place's arrivals per hour, the devices in service per hour, and the queue the
    arrivals and devices produce, simulated minute by minute. -> dict"""
    r = np.random.default_rng([w["seed"], seed])
    failure = w["demo_failure"] if failure == "demo" else failure
    rate = {p["idx"]: float(np.clip(r.normal(0.58, 0.07), 0.3, 0.85)) for p in w["precincts"]}
    out = {"turnout": rate, "arrivals": {}, "devices": {}, "queue": {}}
    for pl in w["places"]:
        voters = sum(p["registered"] * rate[p["idx"]] for p in w["precincts"] if p["place"] == pl["idx"])
        timing = r.dirichlet(np.array(PROFILE[pl["kind"]]) * 150)
        arr = [int(r.poisson(voters * s)) for s in timing]
        out["arrivals"][pl["idx"]] = arr
        dev = [pl["checkin_devices"]] * len(HOURS)
        if failure and failure["place"] == pl["idx"]:
            for h in HOURS:
                if h + 1 > failure["at_hour"]:
                    dev[h - OPEN] = max(1, pl["checkin_devices"] - failure["devices_down"])
        out["devices"][pl["idx"]] = dev
        out["queue"][pl["idx"]] = simulate_place(arr, dev, pl["booths"], pl["tabulators"], seed=int(r.integers(0, 10 ** 9)))
    return out


def simulate_place(arrivals_by_hour, devices_by_hour, booths, tabulators, seed=0, checkin_min=CHECKIN_MIN, booth_min=BOOTH_MIN):
    """A polling place as three stations in series (check-in, booth, tabulator), minute by minute. The wait reported is what a
    voter feels: from arriving to entering a booth. -> hourly rows by the hour the voter arrived."""
    r = np.random.default_rng(seed)
    waiting, checkin_busy, booth_wait, booth_busy, tab_q, tab_busy = [], [], [], [], [], []
    rows = []
    joined_wait = {h: [] for h in range(len(arrivals_by_hour))}
    for hi, n in enumerate(arrivals_by_hour):
        minutes = np.sort(r.uniform(0, 60, n))
        k = 0
        for m in range(60):
            t = hi * 60 + m
            while k < n and minutes[k] <= m:
                waiting.append((t, hi))
                k += 1
            checkin_busy = [x for x in checkin_busy if x > t]
            while waiting and len(checkin_busy) < devices_by_hour[hi]:
                t0, h0 = waiting.pop(0)
                done = t + max(0.3, r.exponential(checkin_min))
                checkin_busy.append(done)
                booth_wait.append((done, t0, h0))
            booth_busy = [x for x in booth_busy if x > t]
            booth_wait.sort()
            while booth_wait and booth_wait[0][0] <= t and len(booth_busy) < booths:
                _, t0, h0 = booth_wait.pop(0)
                joined_wait[h0].append(t - t0)
                booth_busy.append(t + max(1.0, r.exponential(booth_min)))
                tab_q.append(booth_busy[-1])
            tab_busy = [x for x in tab_busy if x > t]
            tab_q.sort()
            while tab_q and tab_q[0] <= t and len(tab_busy) < tabulators:
                tab_q.pop(0)
                tab_busy.append(t + max(0.2, r.exponential(TABULATE_MIN)))
        rows.append({"hour": OPEN + hi, "arrivals": int(n), "queue_at_end": len(waiting) + len(booth_wait), "devices": devices_by_hour[hi]})
    # whoever is still in line at close is served after close: their wait so far counts against the hour they arrived
    end = len(arrivals_by_hour) * 60
    for t0, h0 in waiting:
        joined_wait[h0].append(end - t0)
    for _, t0, h0 in booth_wait:
        joined_wait[h0].append(end - t0)
    for hi, row in enumerate(rows):
        w = joined_wait[hi]
        row.update({"mean_wait_min": round(float(np.mean(w)), 1) if w else 0.0, "p90_wait_min": round(float(np.quantile(w, 0.9)), 1) if w else 0.0, "max_wait_min": round(float(max(w)), 1) if w else 0.0})
    rows.append({"hour": CLOSE, "arrivals": 0, "queue_at_end": len(waiting) + len(booth_wait), "mean_wait_min": None, "p90_wait_min": None, "max_wait_min": None, "devices": devices_by_hour[-1]})
    return rows
