# Health home

One page of current numbers pulled from every health and fitness source:
estimated 5k, FTP, VO2max, 1RMs, weight, resting HR, HRV, sleep, and the
latest labs. Live at [health.andyreagan.com](https://health.andyreagan.com) (GitHub Pages).

Nothing is stored here. `build.py` reads each number from the repo that owns
it and writes `index.html`.

Pages, linked from the sidebar (`shell.py`):

| Page | Built by | What |
|------|----------|------|
| `index.html` | `build.py` | Current numbers |
| `nutrition.html` | `nutrition.py` | Logged food by stretch, time of day, the effect of a high day on the following night's WHOOP readings (n-of-1 g-formula after Daza, arXiv:1901.03423 and 2208.00739, with a block bootstrap over logged stretches), food against blood draws. Also writes `nutrition.json`, which the index reads. |
| `correlations.html` | `generate_correlations.py` | Lab values against wearable, training, nutrition and life covariates |
| `models.html` | `generate_models.py` | Leave-one-out models of each lab value: age, then age plus the best other predictor. Each pick is checked with a permutation test of the selection step and with leave-one-out that re-picks the predictor in every fold; picks that chance explains are flagged and not used to predict. |
| `projections.html` | `projections.py` | Current numbers carried forward to age 100 |

Correlations and models moved here from the bloodwork repo on 2026-12-11, since
they draw on every source. They still import `fitness_sources.py` and
`ranges.py` from that repo. `nutrition_windows.py` gives them the average
logged intake in the 90 days before each draw, used only when at least 5
complete days were logged in that window (9 of 20 draws).

| Source | Repo | Read for |
|--------|------|----------|
| Strava | `03-strava-database` (`strava.db`, `streams.db`) | runs, rides, 20-minute power |
| WHOOP | `03-whoop-database` | resting HR, HRV, sleep, recovery |
| Garmin | `03-garmin-database` | weight, steps |
| Labs | `03-bloodwork` (`bloodwork_data.yaml`, range logic) | latest draw, key markers |
| Strength | `12-strength-database` (`strength.db`) | lifts, body weight |
| Nutrition | `12-nutrition-database` (`nutrition.db`, private repo) | logged food: days, stretches, entry times |
| Other | `12-health-other` (`other_data.yaml`) | VO2max tests, sweat test, body composition, FTP history, races |

## Build

```bash
make        # all five pages; uv supplies pyyaml and pandas
```

`streams.db` is local-only in the strava repo, so the page can only be built
on the laptop.

## Estimates

Each is documented in the docstring of the function that computes it, and
the page prints those docstrings under "How the estimates are made".

- **5k**: fastest Riegel-equivalent 5k from outdoor runs of 3-22 km in the
  last 90 days, or a 5k race time from that window if faster.
- **FTP** and **VO2max** are each one metric with several sources.
  `SOURCE_RANK` in `build.py` lists the sources of each metric in order of
  trust, and `SOURCES` says for how many days a source's observation counts
  as current. The value shown is from the first-ranked source with a current
  observation; the card lists what every source says.
  - FTP: 1. TrainerRoad (hand-entered in `other_data.yaml`, 90 days),
    2. 95% of best 20-minute power in the last 90 days (no e-bike rides).
  - VO2max: 1. lab test (365 days), 2. ACSM cycling equation on the best
    5-minute power in 90 days, 3. Daniels VDOT of the estimated 5k.

The references for each formula (Riegel 1981, Allen and Coggan 2010, the
ACSM guidelines, Daniels and Gilbert 1979, Epley 1985) are in the docstring
of the function that uses it and are printed on the page under "How the
estimates are made".
- **1RM**: best Epley estimate from a set of 10 reps or fewer in the last 90
  days.

## Projections

`projections.py` writes `projections.html`: VO2max, FTP, 5k and deadlift 1RM
carried forward to age 100 with typical rates of decline, with controls for
today's level, the rate of decline and a target to work back from. The rates
are in the docstring and are round numbers from the literature, not fits to
my data.

The Longevity cards on the home page come from `bioage.json` in the bloodwork
repo.

## Not done

- `ar.css` / `ar.js` are copies; the same two files sit in the garmin, whoop,
  strava, bloodwork and strength repos. The list of sites in the bar at the
  top is `SITES` in `ar.js` and has to be changed in all six.
- No nutrition source.

Rebuilt and pushed every night by `~/projects/maintain/update-health-data.sh`.

## Coach

`make coach` runs `coach.py`, which writes `coach_digest.json` (git-ignored): where the
goals stand (1,000 lb total, 4 W/kg), the next lifting session, WHOOP Healthspan
inputs against their targets, recovery, recent training, labs, the nutrition
findings, what the bike commute has taken by bike and direction, and the NWS
forecast at commute hours. It is facts only. The weekly plan is written from it
by the `weekly-coach` job in `~/brain/scheduled.org` (Sunday 17:30), which also
reads the calendars and `~/brain/coach.org` (goals, constraints, past plans),
appends the plan there and emails it. Nothing about the plan is published.
