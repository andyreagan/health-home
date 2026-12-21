#!/usr/bin/env python3
"""Build index.html: one page of current numbers pulled from every health and
fitness source.  Nothing is stored here; each number is read from the repo
that owns it.

    make            # or: uv run --no-project --with pyyaml python3 build.py

Sources (all under ~/projects/2026):
    03-strava-database/strava.db, streams.db   runs, rides, power streams
    03-whoop-database/whoop.db                 resting HR, HRV, sleep, recovery
    03-garmin-database/garmin.db               weight, steps
    03-bloodwork/bloodwork_data.yaml           lab draws + reference ranges
    12-strength-database/strength.db           lifting sessions
    12-health-other/other_data.yaml            VO2max tests, sweat test, body
                                               composition, FTP history, races

How each estimate is made is written next to the function that makes it, and
repeated on the page under "How the estimates are made".
"""
import bisect
import json
import math
import sqlite3
import sys
import zlib
from datetime import date, timedelta
from html import escape
from pathlib import Path

import yaml

import shell

P = Path.home() / "projects/2026"
STRAVA_DB = P / "03-strava-database/strava.db"
STREAMS_DB = P / "03-strava-database/streams.db"
WHOOP_DB = P / "03-whoop-database/whoop.db"
GARMIN_DB = P / "03-garmin-database/garmin.db"
BLOODWORK = P / "03-bloodwork"
STRENGTH_DB = P / "12-strength-database/strength.db"
OTHER_FILE = P / "12-health-other/other_data.yaml"
HERE = Path(__file__).parent

sys.path.insert(0, str(BLOODWORK))
from generate import get_status  # noqa: E402  (bloodwork's range logic)
from ranges import resolve_active  # noqa: E402

TODAY = date.today()
LB_PER_KG = 2.20462

CURRENT_DAYS = 90          # "current" = best effort in this many days
RIDE_TYPES = ("Ride", "VirtualRide", "GravelRide", "MountainBikeRide")
ALL_RIDE_TYPES = RIDE_TYPES + ("EBikeRide", "EMountainBikeRide")
KEY_MARKERS = ["Apolipoprotein B", "LDL", "HbA1c", "Glucose", "hsCRP",
               "Vitamin D", "Testosterone", "Ferritin"]
LIFTS = ["Deadlift", "Squat", "Bench Press", "Overhead Press"]


def ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def mmss(seconds: float) -> str:
    s = round(seconds)
    return f"{s // 60}:{s % 60:02d}"


def nice_date(iso: str) -> str:
    d = date.fromisoformat(iso[:10])
    return f"{d.strftime('%b')} {d.day}, {d.year}"


# ── Running ────────────────────────────────────────────────────────────────
def riegel_5k(distance_m: float, seconds: float) -> float:
    """Riegel: T2 = T1 * (D2 / D1) ** 1.06."""
    return seconds * (5000 / distance_m) ** 1.06


def vdot(distance_m: float, seconds: float) -> float:
    """Daniels & Gilbert VO2max estimate from a race performance (Oxygen
    Power, 1979)."""
    t = seconds / 60
    v = distance_m / t
    vo2 = -4.60 + 0.182258 * v + 0.000104 * v * v
    pct = 0.8 + 0.1894393 * math.exp(-0.012778 * t) + 0.2989558 * math.exp(-0.1932605 * t)
    return vo2 / pct


def running(strava) -> dict:
    """Estimated 5k: every outdoor run of 3-22 km is converted to an
    equivalent 5k with Riegel (moving time; elapsed time if Strava has it
    tagged as a race).  The estimate is the fastest equivalent in the last
    90 days, or a 5k race time from those 90 days if that is faster.  Most
    runs are not all-out, so this is a floor on fitness, and a net-downhill
    run flatters it.  Formula: Riegel PS. Athletic records and human
    endurance. American Scientist 1981;69(3):285-290."""
    runs = []
    for aid, d, name, dist, moving, elapsed, wtype in strava.execute(
        "SELECT id, date(start_date_local), name, distance_m, moving_time_s, "
        "elapsed_time_s, workout_type FROM activities WHERE sport_type = 'Run' "
        "AND coalesce(trainer, 0) = 0 AND distance_m BETWEEN 3000 AND 22000 "
        "AND moving_time_s > 0 ORDER BY 2"
    ):
        t = elapsed if wtype == 1 else moving
        if dist / t > 6.2:      # faster than 2:41/km is a GPS glitch
            continue
        runs.append({"id": aid, "date": d, "name": name, "km": dist / 1000,
                     "eq5k": riegel_5k(dist, t)})
    recent = [r for r in runs if r["date"] >= ago(CURRENT_DAYS)]
    best = min(recent, key=lambda r: r["eq5k"]) if recent else None
    monthly: dict[str, float] = {}
    for r in runs:
        if r["date"] >= ago(365 * 6):
            m = r["date"][:7]
            monthly[m] = min(monthly.get(m, 1e9), r["eq5k"])
    return {"best": best, "monthly": monthly,
            "all_time": min(runs, key=lambda r: r["eq5k"])}


def weekly(strava, sport_types: tuple, expr: str, weeks: int = 52) -> list[tuple[str, float]]:
    """[(monday, total)] for the last `weeks` complete weeks."""
    this_monday = TODAY - timedelta(days=TODAY.weekday())
    start = this_monday - timedelta(weeks=weeks)
    marks = ",".join("?" * len(sport_types))
    totals = {(start + timedelta(weeks=i)).isoformat(): 0.0 for i in range(weeks)}
    for d, v in strava.execute(
        f"SELECT date(start_date_local), {expr} FROM activities WHERE sport_type IN ({marks}) "
        f"AND date(start_date_local) >= ? AND date(start_date_local) < ?",
        (*sport_types, start.isoformat(), this_monday.isoformat()),
    ):
        day = date.fromisoformat(d)
        totals[(day - timedelta(days=day.weekday())).isoformat()] += v or 0
    return sorted(totals.items())


# ── Cycling power ──────────────────────────────────────────────────────────
def best_avg_power(time_s: list, watts: list, window: int = 1200) -> float | None:
    """Best mean power over `window` seconds of elapsed time.  Seconds with
    no sample (paused, coasting with the meter asleep) count as zero."""
    if not time_s or time_s[-1] < window:
        return None
    per_sec = [0.0] * (time_s[-1] + 1)
    for t, w in zip(time_s, watts):
        per_sec[t] = w or 0
    run = sum(per_sec[:window])
    best = run
    for i in range(window, len(per_sec)):
        run += per_sec[i] - per_sec[i - window]
        best = max(best, run)
    return best / window


def power_bests(strava, streams) -> list[dict]:
    """Best 5- and 20-minute power of every ride recorded with a power meter
    in the last three years (e-bike rides are left out)."""
    marks = ",".join("?" * len(RIDE_TYPES))
    rides = {aid: (d, name) for aid, d, name in strava.execute(
        f"SELECT id, date(start_date_local), name FROM activities WHERE sport_type IN ({marks}) "
        f"AND device_watts = 1 AND date(start_date_local) >= ?", (*RIDE_TYPES, ago(365 * 3)))}
    efforts = []
    for aid, blob in streams.execute(
        "SELECT activity_id, data FROM streams WHERE data IS NOT NULL AND keys LIKE '%watts%'"
    ):
        if aid not in rides:
            continue
        s = json.loads(zlib.decompress(blob))
        p5, p20 = best_avg_power(s["time"], s["watts"], 300), best_avg_power(s["time"], s["watts"])
        if p5:
            efforts.append({"id": aid, "date": rides[aid][0], "name": rides[aid][1], "p5": p5, "p20": p20})
    return efforts


# ── Metrics with more than one source ──────────────────────────────────────
# FTP is one metric and VO2max is one metric, whatever produced the number.
# Each has several sources, and SOURCE_RANK says which one wins: the value
# shown is from the first source in the list that has a current observation.
# SOURCES gives each source's label and for how many days one of its
# observations counts as current.  A source that is not ranked for its
# metric is an error, not a silent extra.
SOURCE_RANK = {
    "ftp": ["trainerroad", "power_20min"],
    "vo2max": ["lab", "bike_5min", "run_5k"],
}
SOURCES = {
    "trainerroad": ("TrainerRoad", 90),
    "power_20min": ("20-minute power", CURRENT_DAYS),
    "lab": ("Lab test", 365),
    "bike_5min": ("5-minute bike power", CURRENT_DAYS),
    "run_5k": ("5k time", CURRENT_DAYS),
}


def pick(metric: str, by_source: dict) -> dict:
    """Rank a metric's sources.  `by_source` maps source -> {"obs": the
    newest or best observation as {"date", "value", "detail"} or None,
    "series": [(date, value)]}.  Returns the winning observation plus every
    source in rank order, each marked current or not."""
    rank = SOURCE_RANK[metric]
    if set(by_source) != set(rank):
        raise ValueError(f"{metric}: sources {sorted(by_source)} do not match SOURCE_RANK {rank}")
    ranked = []
    for i, src in enumerate(rank, 1):
        label, days = SOURCES[src]
        obs = by_source[src]["obs"]
        ranked.append({"rank": i, "source": src, "label": label, "valid_days": days,
                       "current": bool(obs) and obs["date"] >= ago(days),
                       "series": by_source[src]["series"], **(obs or {"date": None, "value": None, "detail": ""})})
    win = next((x for x in ranked if x["current"]), None)
    return {"metric": metric, "win": win, "ranked": ranked}


def _monthly_max(pairs) -> list[tuple[str, float]]:
    m: dict[str, float] = {}
    for d, v in pairs:
        m[d[:7]] = max(m.get(d[:7], 0), v)
    return monthly_series(m)


def ftp_metric(other: dict, efforts: list[dict]) -> dict:
    """FTP: TrainerRoad's number (AI FTP Detection or a ramp test, entered by
    hand in other_data.yaml) when one was set in the last 90 days.  Otherwise
    95% of the best 20-minute power in the last 90 days from rides with a power
    meter, which is a floor: few rides hold a 20-minute maximal effort.  The
    95% rule: Allen H, Coggan A. Training and Racing with a Power Meter, 2nd
    ed. VeloPress, 2010."""
    tr = sorted(other["ftp_watts"], key=lambda e: e["date"])
    p20 = [dict(e, ftp=0.95 * e["p20"]) for e in efforts if e["p20"]]
    recent = [e for e in p20 if e["date"] >= ago(CURRENT_DAYS)]
    best = max(recent, key=lambda e: e["ftp"]) if recent else None
    return pick("ftp", {
        "trainerroad": {
            "obs": {"date": tr[-1]["date"], "value": tr[-1]["value"],
                    "detail": tr[-1]["source"].replace("TrainerRoad - ", "")},
            "series": [(e["date"], e["value"]) for e in tr]},
        "power_20min": {
            "obs": best and {"date": best["date"], "value": best["ftp"], "id": best["id"],
                             "detail": f'95% of {best["p20"]:.0f} W for 20 min'},
            "series": _monthly_max((e["date"], e["ftp"]) for e in p20)},
    })


def vo2_from_power(watts: float, kg: float) -> float:
    """ACSM cycling equation: VO2 (ml/kg/min) = 10.8 * W/kg + 7 (1.8 x work
    rate in kg m/min / body mass + 7, with 1 W = 6.12 kg m/min, rounded as
    the guidelines do)."""
    return 10.8 * watts / kg + 7


def vo2max_metric(other: dict, efforts: list[dict], five_k: dict, run_monthly: dict, kg_on) -> dict:
    """VO2max: a lab test when there is one from the last 365 days.  Otherwise
    the ACSM cycling equation (10.8 x W/kg + 7) applied to the best 5-minute
    power in the last 90 days at the body weight of that day, and after that
    Daniels and Gilbert's VDOT of the estimated 5k.  Lab values are the
    15-second average where the test reports one.  A 5-minute best includes
    some anaerobic work, so the cycling estimate can read high.  Cycling
    equation: American College of Sports Medicine. ACSM's Guidelines for
    Exercise Testing and Prescription, 11th ed. Wolters Kluwer, 2021
    (metabolic equations, leg cycling: VO2 = 1.8 x work rate in kg m/min /
    body mass + 7).  VDOT: Daniels J, Gilbert J. Oxygen Power: Performance
    Tables for Distance Runners. Tempe, AZ, 1979."""
    lab = sorted(other["vo2max"], key=lambda e: e["date"])
    bike = [dict(e, vo2=vo2_from_power(e["p5"], kg_on(e["date"]))) for e in efforts]
    recent = [e for e in bike if e["date"] >= ago(CURRENT_DAYS)]
    best = max(recent, key=lambda e: e["vo2"]) if recent else None
    return pick("vo2max", {
        "lab": {
            "obs": {"date": lab[-1]["date"], "value": lab[-1].get("value_15s", lab[-1]["value"]),
                    "detail": lab[-1]["source"] + (", 15-second average" if "value_15s" in lab[-1] else "")},
            "series": [(e["date"], e.get("value_15s", e["value"])) for e in lab]},
        "bike_5min": {
            "obs": best and {"date": best["date"], "value": best["vo2"], "id": best["id"],
                             "detail": f'{best["p5"]:.0f} W for 5 min at {kg_on(best["date"]):.1f} kg'},
            "series": _monthly_max((e["date"], e["vo2"]) for e in bike)},
        "run_5k": {
            "obs": five_k and {"date": five_k["date"], "value": vdot(5000, five_k["seconds"]),
                               "detail": f'VDOT of a {mmss(five_k["seconds"])} 5k'},
            "series": [(f"{m}-01", vdot(5000, t)) for m, t in sorted(run_monthly.items())]},
    })


def best_5k(run: dict, other: dict) -> dict | None:
    """The current 5k: a 5k race in the last 90 days if it is at least as fast
    as the best Riegel equivalent, else that equivalent.  A race is a measured
    5k and beats an estimate from the same day's GPS track, which usually
    comes up short of 5.00 km.  Race times are also folded into
    run["monthly"]."""
    races = [r for r in other["races"] if r["sport"] == "run" and r["category"] == "5k"]
    for r in races:
        m = r["date"][:7]
        if m in run["monthly"]:
            run["monthly"][m] = min(run["monthly"][m], r["time_seconds"])
    recent = [r for r in races if r["date"] >= ago(CURRENT_DAYS)]
    race = min(recent, key=lambda r: r["time_seconds"]) if recent else None
    b = run["best"]
    if race and (not b or race["time_seconds"] <= b["eq5k"]):
        return {"seconds": race["time_seconds"], "date": race["date"], "race": race}
    if b:
        return {"seconds": b["eq5k"], "date": b["date"], "run": b}
    return None


# ── Strength ───────────────────────────────────────────────────────────────
def strength(con) -> dict:
    """Current 1RM: best Epley estimate (weight * (1 + reps / 30); the weight
    itself for a single) from any set of 10 reps or fewer in the last 90
    days.  Formula: Epley B. Poundage Chart. Boyd Epley Workout. Lincoln, NE:
    Body Enterprises, 1985."""
    out = {}
    for lift in LIFTS:
        rows = con.execute(
            "SELECT w.date, l.e1rm_lb, l.top_reps, l.top_weight_lb, w.source FROM lifts l "
            "JOIN workouts w ON w.id = l.workout_id WHERE l.exercise = ? "
            "AND l.e1rm_lb IS NOT NULL ORDER BY w.date", (lift,)).fetchall()
        if not rows:
            continue
        recent = [r for r in rows if r[0] >= ago(CURRENT_DAYS)]
        monthly: dict[str, float] = {}
        for d, e, *_ in rows:
            monthly[d[:7]] = max(monthly.get(d[:7], 0), e)
        out[lift] = {"current": max(recent, key=lambda r: r[1]) if recent else None,
                     "best": max(rows, key=lambda r: r[1]), "last": rows[-1], "monthly": monthly}
    out["sessions"] = con.execute(
        "SELECT count(DISTINCT date) FROM workouts WHERE date >= ?", (ago(84),)).fetchone()[0]
    out["bodyweight"] = con.execute(
        "SELECT date, bodyweight_lb FROM workouts WHERE bodyweight_lb IS NOT NULL ORDER BY date"
    ).fetchall()
    return out


# ── Recovery, body ─────────────────────────────────────────────────────────
def rolling(rows: list[tuple[str, float]], days: int = 7, keep: int = 365) -> list[tuple[str, float]]:
    """Trailing `days`-day mean of a daily series, for the last `keep` days."""
    out = []
    vals = [(date.fromisoformat(d), v) for d, v in rows if v is not None]
    for i, (d, _) in enumerate(vals):
        if d < TODAY - timedelta(days=keep):
            continue
        w = [v for dd, v in vals[max(0, i - days * 2):i + 1] if (d - dd).days < days]
        out.append((d.isoformat(), sum(w) / len(w)))
    return out


def whoop_metric(con, expr: str) -> dict:
    rows = con.execute(f"SELECT date, {expr} FROM daily WHERE {expr} IS NOT NULL ORDER BY date").fetchall()
    last30 = [v for d, v in rows if d >= ago(30)]
    prev = [v for d, v in rows if ago(395) <= d < ago(365)]
    return {"avg30": sum(last30) / len(last30) if last30 else None,
            "year_ago": sum(prev) / len(prev) if prev else None,
            "last": rows[-1][0], "series": rolling(rows)}


def weight(garmin, lifts_bw: list) -> dict:
    """Garmin Connect weigh-ins plus the body weight entered in StrongLifts."""
    pts = {d: (kg * LB_PER_KG, "Garmin") for d, kg in garmin.execute(
        "SELECT date, weight_kg FROM daily WHERE weight_kg IS NOT NULL")}
    for d, lb in lifts_bw:
        pts.setdefault(d, (lb, "StrongLifts"))
    series = sorted((d, v, src) for d, (v, src) in pts.items())
    return {"last": series[-1], "all": [(d, v) for d, v, _ in series],
            "series": [(d, v) for d, v, _ in series if d >= ago(365 * 4)]}


def kg_lookup(wt: dict):
    """Body weight in kg on a date: the last weigh-in on or before it (the
    first one on record for dates before that)."""
    days = [d for d, _ in wt["all"]]

    def kg_on(day: str) -> float:
        i = bisect.bisect_right(days, day)
        return wt["all"][max(i - 1, 0)][1] / LB_PER_KG
    return kg_on


# ── Labs ───────────────────────────────────────────────────────────────────
def labs() -> dict:
    bw = yaml.safe_load((BLOODWORK / "bloodwork_data.yaml").read_text())
    ranges = resolve_active(bw["reference_ranges"])
    draws = sorted(bw["draws"], key=lambda d: d["date"])
    latest = draws[-1]
    flagged = [(name, m["value"], m["unit"]) for name, m in latest["measurements"].items()
               if isinstance(m["value"], (int, float)) and get_status(m["value"], ranges.get(name)) == "out_of_range"]
    markers = {}
    for name in KEY_MARKERS:
        pts = [(d["date"], d["measurements"][name]["value"]) for d in draws if name in d["measurements"]]
        ref = ranges.get(name) or {}
        markers[name] = {"series": pts, "unit": ref.get("unit", ""), "ref": ref,
                         "status": get_status(pts[-1][1], ref)}
    return {"n_draws": len(draws), "latest": latest, "flagged": flagged, "markers": markers}


# ── Page ───────────────────────────────────────────────────────────────────
CHARTS: list[dict] = []


def card(title: str, value: str, unit: str = "", sub: str = "", series=None, *,
         fmt: str = "num", band: dict | None = None, badge: tuple | None = None,
         dots: bool = False) -> str:
    chart = ""
    if series and len(series) > 1:
        cid = f"c{len(CHARTS)}"
        CHARTS.append({"id": cid, "x": [d for d, _ in series], "y": [round(v, 2) for _, v in series],
                       "fmt": fmt, "band": band, "dots": dots or len(series) < 40})
        chart = f'<div class="chart-area" id="{cid}"></div>'
    b = f' <span class="badge {badge[0]}">{escape(badge[1])}</span>' if badge else ""
    return (f'<div class="metric-card"><div class="metric-card-header">'
            f'<div class="metric-card-title">{escape(title)}</div></div>'
            f'<div class="metric-card-val">{escape(value)}<span class="unit"> {escape(unit)}</span>{b}</div>'
            f'<div class="metric-card-sub">{sub}</div>{chart}</div>')


def kpi(label: str, value: str, sub: str) -> str:
    return (f'<div class="kpi-card"><div class="kpi-label">{escape(label)}</div>'
            f'<div class="kpi-value">{escape(value)}</div><div class="kpi-sub">{escape(sub)}</div></div>')


def section(title: str, more: str, body: str) -> str:
    return f'<h2 class="section-heading">{escape(title)} <span class="more">{more}</span></h2>\n{body}\n'


def grid(cards: list[str], cls: str = "four") -> str:
    return f'<div class="metric-grid {cls}">' + "\n".join(cards) + "</div>"


def link(href: str, text: str) -> str:
    return f'<a href="{href}">{escape(text)}</a>'


def activity_link(activity_id: int, text: str) -> str:
    return link(f"https://strava.andyreagan.com/viewer.html?id={activity_id}", text)


def nutrition_section() -> str:
    """Latest logged stretch of food, from nutrition.json (written by nutrition.py)."""
    f = HERE / "nutrition.json"
    if not f.exists():
        return ""
    n = json.loads(f.read_text())
    when = f'{nice_date(n["start"])} to {nice_date(n["end"])}, {n["days_logged"]} days logged'
    cards = [
        card("Energy intake", f'{n["kcal"]:,}', "kcal/day", f"Mean of the latest logged stretch: {when}.",
             [(p["start"], p["kcal"]) for p in n["periods"]], dots=True),
        card("Protein", f'{n["protein_g"]}', "g/day", f'{n["protein_g_per_kg"]:.1f} g per kg of body weight.',
             [(p["start"], p["protein_g"]) for p in n["periods"]], dots=True),
        card("Carbs and fat", f'{n["carbs_g"]} / {n["fat_g"]}', "g/day",
             f'{n["carbs_g"] * 4 / n["kcal"]:.0%} and {n["fat_g"] * 9 / n["kcal"]:.0%} of energy.'),
        card("Alcohol", f'{n["alcohol_g"]:.0f}', "g/day", "A drink is about 14 g."),
    ]
    more = (link("nutrition.html", "Nutrition") + f' · {n["complete_days"]} complete logged days since 2021, in bursts')
    return section("Nutrition", more, grid(cards))


def monthly_series(m: dict) -> list[tuple[str, float]]:
    return [(f"{k}-01", v) for k, v in sorted(m.items())]


def metric_card(title: str, unit: str, m: dict, nd: int = 0, extra: str = "") -> tuple[str, str, str]:
    """One card for a ranked metric: the winning value, where it came from,
    and what every source in the ranking says.  Returns (card, value, label)."""
    def obs(x):
        if x["value"] is None:
            return f'{x["rank"]}. {escape(x["label"])}: none'
        when = nice_date(x["date"])
        when = activity_link(x["id"], when) if x.get("id") else when
        old = "" if x["current"] else f', older than {x["valid_days"]} days'
        return f'{x["rank"]}. {escape(x["label"])}: {x["value"]:.{nd}f} ({when}{old})'
    ranking = "Sources by rank: " + "; ".join(obs(x) for x in m["ranked"]) + "."
    w = m["win"]
    if not w:
        return card(title, "–", unit, f"No source has a current value. {ranking}"), "–", "no current source"
    val = f'{w["value"]:.{nd}f}'
    sub = f'{escape(w["label"])}, {nice_date(w["date"])}: {escape(w["detail"])}. {extra}{ranking}'
    return card(title, val, unit, sub, w["series"], dots=len(w["series"]) < 80), val, w["label"]


STATUS_BADGE = {"optimal": ("good", "optimal"), "normal": ("warn", "in range"),
                "out_of_range": ("bad", "out of range"), "unknown": ("", "")}


def build() -> str:
    strava, streams, whoop, garmin, lifts_db = (ro(p) for p in (STRAVA_DB, STREAMS_DB, WHOOP_DB, GARMIN_DB, STRENGTH_DB))
    other = yaml.safe_load(OTHER_FILE.read_text())

    run = running(strava)
    efforts = power_bests(strava, streams)
    lifts = strength(lifts_db)
    wt = weight(garmin, lifts["bodyweight"])
    lab = labs()
    rhr = whoop_metric(whoop, "resting_hr")
    hrv = whoop_metric(whoop, "hrv_rmssd_ms")
    sleep = whoop_metric(whoop, "(sleep_total_in_bed_ms - sleep_awake_ms) / 3600000.0")
    recovery = whoop_metric(whoop, "recovery_score")
    steps = garmin.execute("SELECT avg(total_steps), max(date) FROM daily WHERE total_steps > 0 AND date >= ?",
                           (ago(30),)).fetchone()

    weight_lb, weight_date, weight_src = wt["last"][1], wt["last"][0], wt["last"][2]
    weight_kg = weight_lb / LB_PER_KG
    kpis, endurance, strength_cards, body, rec, lab_cards = [], [], [], [], [], []

    # Endurance ────────────────────────────────────────────────────────────
    all_races = sorted(other["races"], key=lambda r: r["date"])
    races = [dict(r, race=r["name"]) for r in all_races if r["sport"] == "run" and r["category"] == "5k"]
    last_race = races[-1]
    race_txt = f'Last 5k race: {mmss(last_race["time_seconds"])}, {nice_date(last_race["date"])} ({escape(last_race["race"])}).'
    best = best_5k(run, other)
    if best and "race" in best:
        race_best = dict(best["race"], race=best["race"]["name"])
        endurance.append(card(
            "Estimated 5k", mmss(best["seconds"]), "",
            f'Raced: {escape(race_best["race"])}, {nice_date(race_best["date"])}. '
            f'No run in the last {CURRENT_DAYS} days projects faster.',
            monthly_series(run["monthly"]), fmt="time"))
        kpis.append(kpi("Est. 5k", mmss(best["seconds"]), f'raced {nice_date(race_best["date"])}'))
    elif best:
        b = best["run"]
        endurance.append(card(
            "Estimated 5k", mmss(best["seconds"]), "",
            f'From {activity_link(b["id"], "%.1f km on %s" % (b["km"], nice_date(b["date"])))}, '
            f'best Riegel equivalent in {CURRENT_DAYS} days. {race_txt}',
            monthly_series(run["monthly"]), fmt="time"))
        kpis.append(kpi("Est. 5k", mmss(best["seconds"]), f'{CURRENT_DAYS}-day best equivalent'))
    else:
        endurance.append(card("Estimated 5k", "–", "", f"No outdoor runs in {CURRENT_DAYS} days. {race_txt}",
                              monthly_series(run["monthly"]), fmt="time"))

    ftp = ftp_metric(other, efforts)
    wkg = f'{ftp["win"]["value"] / weight_kg:.2f} W/kg' if ftp["win"] else ""
    c, val, label = metric_card("FTP", "W", ftp, extra=f"{wkg}. " if wkg else "")
    endurance.append(c)
    kpis.append(kpi("FTP", f"{val} W", f"{wkg}, {label}" if wkg else label))

    vo2 = vo2max_metric(other, efforts, best, run["monthly"], kg_lookup(wt))
    c, val, label = metric_card("VO₂max", "ml/kg/min", vo2, nd=1)
    endurance.append(c)
    kpis.append(kpi("VO₂max", val, label))

    run_wk = weekly(strava, ("Run", "VirtualRun"), "distance_m / 1609.344")
    ride_wk = weekly(strava, ALL_RIDE_TYPES, "moving_time_s / 3600.0")
    ebike_wk = weekly(strava, ("EBikeRide", "EMountainBikeRide"), "moving_time_s / 3600.0")
    avg4 = lambda wk: sum(v for _, v in wk[-4:]) / 4  # noqa: E731
    endurance.append(card("Running", f"{avg4(run_wk):.0f}", "mi/week",
                          f"Last 4 full weeks. 52-week average {sum(v for _, v in run_wk) / 52:.0f} mi/week.", run_wk))
    endurance.append(card("Cycling", f"{avg4(ride_wk):.1f}", "h/week",
                          f"Last 4 full weeks, of which e-bike {avg4(ebike_wk):.1f} h. "
                          f"52-week average {sum(v for _, v in ride_wk) / 52:.1f} h/week.", ride_wk))

    # Strength ─────────────────────────────────────────────────────────────
    total = 0
    for lift in LIFTS:
        if lift not in lifts:
            continue
        L = lifts[lift]
        cur, best = L["current"], L["best"]
        if cur:
            d, e1rm, reps, w, src = cur
            how = f"{w:g} lb single" if reps == 1 else f"{reps}×{w:g} lb"
            sub = f"From {how} on {nice_date(d)}. "
            val = f"{e1rm:.0f}"
            if lift in LIFTS[:3]:
                total += e1rm
                kpis.append(kpi(f"{lift.split()[0]} 1RM", f"{e1rm:.0f} lb", f"{e1rm / weight_lb:.2f}× body weight"))
        else:
            val, sub = "–", f"Not lifted in {CURRENT_DAYS} days (last {nice_date(L['last'][0])}). "
        sub += f"Best {best[1]:.0f} lb, {nice_date(best[0])[:3]} {best[0][:4]}."
        strength_cards.append(card(f"{lift}, est. 1RM", val, "lb", sub, monthly_series(L["monthly"])))
    if total:
        strength_cards.append(card(
            "Squat + bench + deadlift", f"{total:.0f}", "lb",
            f'{total / weight_lb:.2f}× body weight. {lifts["sessions"]} lifting days in the last 12 weeks.'))

    # Body ─────────────────────────────────────────────────────────────────
    body.append(card("Weight", f"{weight_lb:.1f}", "lb",
                     f"{weight_kg:.1f} kg, {nice_date(weight_date)} ({weight_src}).", wt["series"]))
    kpis.append(kpi("Weight", f"{weight_lb:.0f} lb", nice_date(weight_date)))
    bc = sorted(other["body_composition"], key=lambda e: e["date"])[-1]
    body.append(card("Lean body mass", f'{bc["lean_body_mass_lb"]}', "lb",
                     f'{escape(bc["source"])}, {nice_date(bc["date"])}. Skeletal muscle {bc["skeletal_muscle_mass_lb"]} lb, '
                     f'body fat reported as {bc["body_fat_pct"]}% (impedance; too low to take literally).'))
    sw = sorted(other["sweat_tests"], key=lambda e: e["date"])[-1]
    body.append(card("Sweat rate", f'{sw["sweat_rate_l_per_h"]}', "L/h",
                     f'Chamber test, {nice_date(sw["date"])}, 91°F. Sweat sodium {sw["sweat_sodium_mmol_per_l"]} mmol/L, '
                     f'about {sw["sodium_loss_mg_per_h"]} mg sodium/h. '
                     f'{link("https://andyreagan.github.io/sweat-salt/", "Calculator")}.'))
    body.append(card("Steps", f"{steps[0]:,.0f}", "/day", f"Garmin, 30-day average to {nice_date(steps[1])}."))

    # Recovery ─────────────────────────────────────────────────────────────
    def rec_card(title, m, unit, nd=0):
        ya = f" A year ago: {m['year_ago']:.{nd}f}." if m["year_ago"] else ""
        return card(title, f"{m['avg30']:.{nd}f}", unit, f"WHOOP, 30-day average to {nice_date(m['last'])}.{ya}", m["series"])
    rec += [rec_card("Resting heart rate", rhr, "bpm"), rec_card("HRV (rMSSD)", hrv, "ms"),
            rec_card("Sleep", sleep, "h/night", 1), rec_card("Recovery", recovery, "%")]
    kpis.append(kpi("Resting HR", f"{rhr['avg30']:.0f} bpm", "30-day average"))
    kpis.append(kpi("HRV", f"{hrv['avg30']:.0f} ms", "30-day average"))

    # Labs ─────────────────────────────────────────────────────────────────
    latest = lab["latest"]
    for name, m in lab["markers"].items():
        d, val = m["series"][-1]
        ref = m["ref"]
        band = {"lo": ref.get("optimal_low"), "hi": ref.get("optimal_high")} if ref else None
        lab_cards.append(card(name, f"{val:g}", m["unit"], f"{nice_date(d)}. {len(m['series'])} draws.",
                              m["series"], band=band, badge=STATUS_BADGE[m["status"]], dots=True))
    flagged = ", ".join(f"{escape(n)} {v:g}" for n, v, _ in lab["flagged"]) or "none"
    lab_note = (f'<div class="note">Latest draw: {nice_date(latest["date"])} ({escape(latest["source"])}), '
                f'{len(latest["measurements"])} markers. Out of range: {flagged}. {lab["n_draws"]} draws since 2013.</div>')
    kpis.append(kpi("Labs", f'{len(lab["flagged"])} flagged', f'of {len(latest["measurements"])}, {nice_date(latest["date"])}'))

    # Longevity ──────────────────────────────────────────────────────────
    bio = json.loads((BLOODWORK / "bioage.json").read_text())
    bio_cards = []
    for key, label in (("gam", "GAM Cox"), ("phenoage", "PhenoAge")):
        m = bio["models"][key]
        ci = m.get("ci")
        rng = f' (95% interval {ci["bio_age"][0]:.1f} to {ci["bio_age"][1]:.1f})' if ci else ""
        bio_cards.append(card(
            f"Biological age, {label}", f'{m["bio_age"]:.1f}', "years",
            f'Age {bio["age"]:.1f} at the {nice_date(bio["date"])} draw{rng}.',
            [(h["date"], h[key]) for h in bio["history"] if key in h], dots=True))
    g = bio["models"]["gam"]
    bio_cards.append(card(
        "Expected age at death", f'{g["death_age"]:.0f}', "",
        f'GAM Cox hazard ratio {g["hr"]:.2f} applied to the US male life table '
        f'(95% interval {g["ci"]["death_age"][0]:.0f} to {g["ci"]["death_age"][1]:.0f}). '
        f'Average man the same age: {bio["average"]["death_age"]:.0f}.'))
    bio_cards.append(card(
        "Chance of reaching 100", f'{g["p100"]:.1%}', "",
        f'Same basis. Reaching 90: {g["p90"]:.0%}. Average man: {bio["average"]["p100"]:.1%} and {bio["average"]["p90"]:.0%}.'))
    kpis.append(kpi("Biological age", f'{g["bio_age"]:.1f}', f'GAM Cox, at age {bio["age"]:.1f}'))

    # One-off tests ────────────────────────────────────────────────────────
    tests = []
    for e in other["vo2max"]:
        tests.append((e["date"], "VO₂max", f'{e["value"]} ml/kg/min' + (f' ({e["value_15s"]} on a 15 s average)' if "value_15s" in e else ""), e["source"]))
    for e in other["sweat_tests"]:
        tests.append((e["date"], "Sweat test", f'{e["sweat_rate_l_per_h"]} L/h, sodium {e["sweat_sodium_mmol_per_l"]} mmol/L', e["source"]))
    for e in other["body_composition"]:
        tests.append((e["date"], "Body composition", f'{e["weight_lb"]} lb, lean {e["lean_body_mass_lb"]} lb, fat {e["body_fat_pct"]}%', e["source"]))
    tests_rows = "\n".join(
        f"<tr><td>{d}</td><td>{escape(t)}</td><td>{escape(r)}</td><td>{escape(s)}</td></tr>"
        for d, t, r, s in sorted(tests, reverse=True))

    def hms(s: int) -> str:
        h, rem = divmod(int(s), 3600)
        return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else mmss(s)

    def race_name(r: dict) -> str:
        ids = r.get("strava_ids") or ([r["strava_id"]] if r.get("strava_id") else [])
        return activity_link(ids[0], r["name"]) if len(ids) == 1 else escape(r["name"])

    # Fastest result per comparable distance.
    best_ids = {id(min(g, key=lambda r: r["time_seconds"])) for cat in ("5k", "8k", "10k", "half", "marathon")
                if (g := [r for r in all_races if r["sport"] == "run" and r["category"] == cat])}
    race_rows = "\n".join(
        f'<tr><td>{r["date"]}</td><td>{race_name(r)}</td><td>{escape(r["sport"])}</td>'
        f'<td>{r["distance_km"]:.1f} km</td><td>{hms(r["time_seconds"])}'
        + (' <span class="badge good">best ' + escape(r["category"]) + '</span>' if id(r) in best_ids else "")
        + f'</td><td>{escape(r.get("note", ""))}</td></tr>'
        for r in reversed(all_races))

    # Sources ──────────────────────────────────────────────────────────────
    newest = lambda con, sql: con.execute(sql).fetchone()[0]  # noqa: E731
    sources = [
        ("Strava", "https://strava.andyreagan.com/", "Runs, rides, power", newest(strava, "SELECT max(date(start_date_local)) FROM activities")),
        ("WHOOP", "https://whoop.andyreagan.com/", "Resting HR, HRV, sleep, recovery", newest(whoop, "SELECT max(date) FROM daily")),
        ("Garmin", "https://garmin.andyreagan.com/", "Weight, steps", newest(garmin, "SELECT max(date) FROM daily")),
        ("Bloodwork", "https://labs.andyreagan.com/", f'{lab["n_draws"]} lab draws', latest["date"]),
        ("Strength", "https://strength.andyreagan.com/", "StrongLifts export + Strava workout notes", newest(lifts_db, "SELECT max(date) FROM workouts")),
        ("Other", "https://github.com/andyreagan/health-other", "VO₂max tests, sweat test, body composition, FTP history, races",
         max(e["date"] for k in other for e in other[k])),
        ("Training", "https://training.andyreagan.com/", "Training log and plan", ""),
    ]
    src_rows = "\n".join(
        f"<tr><td>{link(u, n) if u else escape(n)}</td><td>{escape(w)}</td><td>{d}</td></tr>" for n, u, w, d in sources)

    methods = "".join(f"<li><b>{escape(t)}.</b> {escape(' '.join(f.__doc__.split(':', 1)[1].split()).capitalize()[:1] + ' '.join(f.__doc__.split(':', 1)[1].split())[1:])}</li>" for t, f in [
        ("Estimated 5k", running), ("FTP", ftp_metric), ("VO₂max", vo2max_metric), ("Estimated 1RM", strength)])
    methods += ("<li><b>Lab status.</b> Same reference ranges as the bloodwork pages: optimal, in range, or out of range.</li>")

    body_html = (
        f'<div class="kpi-strip">{"".join(kpis)}</div>'
        + section("Endurance", link("https://strava.andyreagan.com/", "Strava") + " · " + link("https://training.andyreagan.com/", "Training"), grid(endurance))
        + section("Strength", link("https://strength.andyreagan.com/", "Progressions: what to lift next"), grid(strength_cards))
        + section("Body", link("https://garmin.andyreagan.com/", "Garmin"), grid(body))
        + section("Recovery", link("https://whoop.andyreagan.com/", "WHOOP"), grid(rec))
        + nutrition_section()
        + section("Labs", link("https://labs.andyreagan.com/", "Bloodwork"), lab_note + grid(lab_cards))
        + section("Longevity", link("https://labs.andyreagan.com/bioage.html", "Biological age, by model") + " · "
                  + link("projections.html", "Projections to age 100"), grid(bio_cards))
        + section("Tests", "", f'<div class="table-wrap"><table><thead><tr><th>Date</th><th>Test</th><th>Result</th><th>Where</th></tr></thead><tbody>{tests_rows}</tbody></table></div>')
        + section("Races", f"{len(all_races)} results; times are Strava elapsed time, not chip time", f'<div class="table-wrap"><table><thead><tr><th>Date</th><th>Race</th><th>Sport</th><th>GPS distance</th><th>Time</th><th>Note</th></tr></thead><tbody>{race_rows}</tbody></table></div>')
        + section("Sources", "", f'<div class="table-wrap"><table><thead><tr><th>Source</th><th>What</th><th>Newest record</th></tr></thead><tbody>{src_rows}</tbody></table></div>')
        + section("How the estimates are made", "", f'<ul class="methods">{methods}</ul>')
    )
    return PAGE.format(generated=TODAY.isoformat(), body=body_html, charts=json.dumps(CHARTS),
                       sidebar=shell.sidebar("index.html"))


PAGE = """<!DOCTYPE html>
<html lang="en" data-site="home">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="ar-repo" content="health-home">
<meta name="ar-generated" content="{generated}">
<title>Andy's health and fitness</title>
<link rel="stylesheet" href="ar.css">
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script src="ar.js"></script>
<style>
  .section-heading {{ margin-top: 28px; border-bottom: 1px solid var(--border); padding-bottom: 6px; }}
  .section-heading .more {{ font-weight: 400; font-size: .78rem; color: var(--muted); margin-left: 8px; }}
  .metric-card-val .unit {{ font-size: .8rem; font-weight: 400; color: var(--muted); }}
  .metric-card-val .badge {{ font-size: .72rem; margin-left: 6px; vertical-align: middle; }}
  .metric-card-sub {{ line-height: 1.45; }}
  .methods {{ font-size: .82rem; line-height: 1.55; padding-left: 18px; max-width: 760px; }}
  .methods li {{ margin-bottom: 6px; }}
  table {{ max-width: 900px; }}
</style>
</head>
<body>

{sidebar}
<div class="main">
  <div class="topbar"><div><h1>Health and fitness</h1>
    <div class="subtitle">Current numbers from every source. Generated {generated}.</div></div></div>
  <div class="content">
{body}
  </div>
</div>
<script>
const CHARTS = {charts};
const mmss = s => Math.floor(s / 60) + ':' + String(Math.round(s % 60)).padStart(2, '0');
for (const c of CHARTS) {{
  AR.lineChart('#' + c.id, {{
    x: c.x, y: c.y, height: 110, dots: c.dots, yTicks: 3,
    yFmt: c.fmt === 'time' ? mmss : undefined,
    band: c.band && (c.band.lo != null || c.band.hi != null) ? c.band : undefined,
  }});
}}
</script>
</body>
</html>
"""

if __name__ == "__main__":
    out = HERE / "index.html"
    out.write_text(build())
    print(f"wrote {out} ({out.stat().st_size:,} bytes, {len(CHARTS)} charts)")
