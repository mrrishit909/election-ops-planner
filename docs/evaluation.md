# Evaluation

Everything here is measured on synthetic counties generated with seeds the demo does not use (`(101, 102, 103)`): forecasts made from three past
elections, scored against the day the generator then plays. Reproduce with `python -m el.evaluate` (under a minute). The queue model and
the generator share their service rates, which makes the simulation's numbers the floor a real one could reach; real polling places have
provisional ballots, language assistance and people who walk out of the line, none of which are here. Nothing in any of this involves how
anyone votes.

## 1. Arrival forecast

Error in each place's total voters, against registered × the last election's turnout rate; and hourly error, against an even pace
across the day told the true total (the assumption behind the county's original allocation).

| county (seed) | total error | last election's rate | hourly error (voters) | even pace, true total | hours inside the 80% band |
|---|---|---|---|---|---|
| 101 | 6.7% | 9.9% | 60.1 | 69.9 | 71% |
| 102 | 8.9% | 9.6% | 58.6 | 73.1 | 74% |
| 103 | 8.2% | 9.2% | 62.3 | 71.3 | 70% |

The total is a little better than last election's rate (7–9% off against 9–10%): turnout moves by a few points from election to election
and three past elections are all the forecast has. The hourly error is about a sixth lower than an even pace that was told the true total,
because the forecast knows where the peaks are; it is still sixty voters an hour at a typical place, which is why the plan is checked by
simulation rather than trusted. The band holds 70–74% of hours, a little narrow for an 80% band.

## 2. Does the simulation call the places that go over 30 minutes?

From opening, with the county's own equipment, twelve simulated days per place against the real day.

| county (seed) | places really over | called and over | called but fine | over but missed | fine and called fine |
|---|---|---|---|---|---|
| 101 | 12 | 9 | 5 | 3 | 8 |
| 102 | 12 | 8 | 6 | 4 | 7 |
| 103 | 14 | 11 | 5 | 3 | 6 |

The simulation flags about as many places as really go over, but not the same ones: about a quarter of the places that really go over
are missed, and about a third of those flagged turn out fine. The errors are the forecast's: a place whose real turnout came in above
its past rates looks fine beforehand. Planning on the forecast's high case instead of its middle would catch more and flag more.

## 3. The plan on the real day

The same real arrivals run through each place twice: with the county's allocation, and with the plan's moves from the depot (three devices
and four booths held back for failures).

| county (seed) | short of standard (plan's view, before) | after | really over 30 min, before | after | in line at 20:00, before | after | moved (devices + booths) |
|---|---|---|---|---|---|---|---|
| 101 | 18 | 10 | 12 | 11 | 989 | 877 | 5 + 16 |
| 102 | 19 | 10 | 13 | 12 | 2127 | 1788 | 5 + 16 |
| 103 | 19 | 10 | 13 | 12 | 1519 | 993 | 5 + 16 |

The plan's own view is far rosier than the real day. By the planner's simulation it brings eight or nine more places to standard;
on the real arrivals it brings one, and cuts the people still in line at close by 11–35%. Five devices and sixteen booths are not much
against a county that is short at most of its places, and the places the planner chose were the ones a device or two short in its
forecast, some of which the real day did not stress. The planner also maximises the number of places brought to standard, so a place
far short can get nothing while two places a device short get one each; the demo's worst place is that case, and then it is the one
that fails.

## 4. Two devices down at 10:30

At each county's demo site: the worst afternoon hour's 90th-percentile wait on the real day without the failure, with it, the
projection the simulation made at 10:30 (median, and its high case), and the real day with three devices dispatched at 10:30, one more than the place had before the failure.

| county (seed) | site | devices | no failure (min) | with failure (min) | projected at 10:30, median (high) | three dispatched |
|---|---|---|---|---|---|---|
| 101 | Oak Community Center #21 | 5 | 115 | 326 | 248 (326) | 71 |
| 102 | Cedar Library #22 | 7 | 57 | 103 | 108 (150) | 31 |
| 103 | South Elementary #24 | 5 | 39 | 156 | 98 (241) | 15 |

The projection sees the failure's size, which is what the dispatch decision needs. Its median was low in two of the three counties
(248 against 326 minutes; 98 against 156) and its high case covered the real outcome in all three. Three devices dispatched (one more than
the place had before the failure) bring the real worst hour below the no-failure day in every county.

## 5. What is not measured

- Travel times on a road network; the dispatch ETA is a stated number.
- Staffing beyond role counts, and supply consumption beyond ballots per voter.
- Anything about voters as people. The system has no voter records.
