# Health home

One page of current numbers pulled from every health and fitness source:
estimated 5k, FTP, VO2max, 1RMs, weight, resting HR, HRV, sleep, and the
latest labs. Not deployed yet.

Nothing is stored here. `build.py` reads each number from the repo that owns
it and writes `index.html`.

| Source | Repo | Read for |
|--------|------|----------|
| Strava | `03-strava-database` (`strava.db`, `streams.db`) | runs, rides, 20-minute power |
| WHOOP | `03-whoop-database` | resting HR, HRV, sleep, recovery |
| Garmin | `03-garmin-database` | weight, steps |
| Labs | `03-bloodwork` (`bloodwork_data.yaml`, range logic) | latest draw, key markers |
| Strength | `12-strength-database` (`strength.db`) | lifts, body weight |
| Other | `12-health-other` (`other_data.yaml`) | VO2max tests, sweat test, body composition, FTP history, races |

## Build

```bash
make        # uv run --no-project --with pyyaml python3 build.py
```

`streams.db` is local-only in the strava repo, so the page can only be built
on the laptop.

## Estimates

Each is documented in the docstring of the function that computes it, and
the page prints those docstrings under "How the estimates are made".

- **5k**: fastest Riegel-equivalent 5k from outdoor runs of 3-22 km in the
  last 90 days, or a 5k race time from that window if faster.
- **FTP**: 95% of best 20-minute power in the last 90 days (no e-bike rides).
  The TrainerRoad FTP history is shown next to it.
- **1RM**: best Epley estimate from a set of 10 reps or fewer in the last 90
  days.
- **VO2max**: lab tests, plus Daniels VDOT of the estimated 5k.

## Not done

- Not deployed, and not in the nightly `~/projects/maintain/update-health-data.sh` run.
- `ar.css` / `ar.js` are copied from the bloodwork repo. The bar at the top
  does not list this page or Strength yet.
- No nutrition source.
