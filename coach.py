"""Digest for the weekly coach: one JSON file with where things stand against
the goals, what the last weeks looked like, what the commute usually takes
and the weather for the coming week.

    python coach.py            # writes coach_digest.json (git-ignored)

The digest is facts only.  The plan is written from it by the `weekly-coach`
job in ~/brain/scheduled.org, which also reads the calendar and
~/brain/coach.org (goals, constraints, earlier plans).
"""
import json
import statistics
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

import build as home

HERE = Path(__file__).parent
OUT = HERE / "coach_digest.json"
TODAY = date.today()
LB_PER_KG = 2.20462

sys.path.append(str(home.P / "12-strength-database"))
import progressions  # noqa: E402

# Targets.  WHOOP's are from the 2025 Healthspan white paper, "younger adult".
TOTAL_GOAL_LB = 1000
WKG_GOAL = 4.0
WHOOP_TARGETS = {
    "sleep_hours": "7-9 h per night",
    "sleep_consistency": "at least 70% (WHOOP's score; the digest has bed/wake spread instead)",
    "steps": "8,000 per day",
    "zone_1_3_min_per_week": "at least 70-100",
    "zone_4_5_min_per_week": "at least 7-10",
    "strength_min_per_week": "at least 40",
}
STRENGTH_SPORTS = ("weightlifting", "powerlifting", "functional-fitness", "hiking-rucking",
                   "yoga", "pilates", "hiit", "strength-trainer")
# Weekday rides of this length are the commute, whether or not they are tagged.
COMMUTE_MI = (23.0, 28.5)
# Forecast points: Shutesbury town center and downtown Springfield.
PLACES = {"Shutesbury": (42.456, -72.410), "Springfield": (42.101, -72.590)}
COMMUTE_HOURS = {"am": (6, 7, 8), "pm": (15, 16, 17)}


def ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def r(x, nd=1):
    return None if x is None else round(x, nd)


def goals(strava, streams, lifts_db, garmin) -> dict:
    lifts = home.strength(lifts_db)
    wt = home.weight(garmin, lifts["bodyweight"])
    weight_lb = wt["last"][1]
    one_rm = {}
    for lift in ("Squat", "Bench Press", "Deadlift"):
        cur, best = lifts[lift]["current"], lifts[lift]["best"]
        one_rm[lift] = {"e1rm_lb_90d": r(cur[1], 0) if cur else None, "from": cur[0] if cur else None,
                        "all_time_e1rm_lb": r(best[1], 0), "all_time_date": best[0],
                        "last_session": lifts[lift]["last"][0]}
    have = [v["e1rm_lb_90d"] for v in one_rm.values()]
    other = yaml.safe_load(home.OTHER_FILE.read_text())
    efforts = home.power_bests(strava, streams)
    ftp = home.ftp_metric(other, efforts)
    win = ftp["win"]            # no current FTP from any source is an error for the coach
    vo2 = home.vo2max_metric(other, efforts, home.best_5k(home.running(strava), other),
                             {}, home.kg_lookup(wt))

    def ranked(m, nd):
        return [{"rank": x["rank"], "source": x["label"], "value": r(x["value"], nd), "date": x["date"],
                 "detail": x["detail"], "current": x["current"], "valid_days": x["valid_days"]}
                for x in m["ranked"]]
    kg = weight_lb / LB_PER_KG
    return {
        "weight_lb": r(weight_lb), "weight_date": wt["last"][0],
        "total_1000lb": {"goal_lb": TOTAL_GOAL_LB, "lifts": one_rm,
                         "total_lb": sum(have) if all(have) else None,
                         "note": "Epley estimate from the best set of 10 reps or fewer in 90 days"},
        "ftp": {"goal_w_per_kg": WKG_GOAL, "goal_w_at_current_weight": r(WKG_GOAL * kg, 0),
                "ftp_w": r(win["value"], 0), "w_per_kg": r(win["value"] / kg, 2),
                "set": win["date"], "source": f'{win["label"]}: {win["detail"]}',
                "days_since_set": (TODAY - date.fromisoformat(win["date"])).days,
                "history": ftp["ranked"][0]["series"][-8:],
                "sources_ranked": ranked(ftp, 0),
                "note": "FTP is one metric with ranked sources; ftp_w is from the highest-ranked source "
                        "that has a current value. TrainerRoad's number is entered by hand in "
                        "12-health-other/other_data.yaml, so it can lag the app. 20-minute power is a "
                        "floor, since few rides hold a 20-minute maximal effort"},
        "vo2max": {"value": r(vo2["win"]["value"], 1) if vo2["win"] else None,
                   "source": vo2["win"] and f'{vo2["win"]["label"]}: {vo2["win"]["detail"]}',
                   "date": vo2["win"] and vo2["win"]["date"], "sources_ranked": ranked(vo2, 1)},
    }


def lifting_next() -> dict:
    p = progressions.plan(TODAY)
    keep = ("name", "group", "next", "why", "warmup", "last", "best", "goal", "weeks")
    return {"bodyweight": p["bodyweight"], "rows": [{k: row.get(k) for k in keep} for row in p["rows"]]}


def clock_minutes(iso: str, offset: str) -> float:
    """Local minutes after noon for a UTC timestamp (so bedtimes do not wrap)."""
    t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    sign = -1 if offset.startswith("-") else 1
    h, m = offset.lstrip("+-").split(":")
    t += sign * timedelta(hours=int(h), minutes=int(m))
    return (t.hour * 60 + t.minute - 720) % 1440


def hhmm(after_noon: float) -> str:
    m = int(after_noon + 720) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def healthspan(whoop, garmin) -> dict:
    out = {"targets": WHOOP_TARGETS}
    for label, days in (("last_7_days", 7), ("last_30_days", 30)):
        since = ago(days)
        sleep_h = [v for (v,) in whoop.execute(
            "SELECT (sleep_total_in_bed_ms - sleep_awake_ms) / 3600000.0 FROM daily "
            "WHERE date >= ? AND sleep_total_in_bed_ms IS NOT NULL", (since,))]
        nights = whoop.execute("SELECT start, end, timezone_offset FROM sleeps WHERE nap = 0 AND date >= ?",
                               (since,)).fetchall()
        bed = [clock_minutes(s, tz) for s, _, tz in nights]
        wake = [clock_minutes(e, tz) for _, e, tz in nights]
        steps = [v for (v,) in garmin.execute(
            "SELECT total_steps FROM daily WHERE date >= ? AND date < ? AND total_steps > 0",
            (since, TODAY.isoformat()))]
        z = whoop.execute(
            "SELECT sum(zone_one_ms + zone_two_ms + zone_three_ms) / 60000.0, "
            "sum(zone_four_ms + zone_five_ms) / 60000.0 FROM workouts WHERE date >= ?", (since,)).fetchone()
        marks = ",".join("?" * len(STRENGTH_SPORTS))
        (strength_min,) = whoop.execute(
            f"SELECT sum((julianday(end) - julianday(start)) * 1440) FROM workouts "
            f"WHERE date >= ? AND sport_name IN ({marks})", (since, *STRENGTH_SPORTS)).fetchone()
        wk = days / 7
        out[label] = {
            "sleep_hours_avg": r(statistics.mean(sleep_h), 2) if sleep_h else None,
            "nights_under_7h": sum(h < 7 for h in sleep_h), "nights": len(sleep_h),
            "bedtime_median": hhmm(statistics.median(bed)) if bed else None,
            "wake_median": hhmm(statistics.median(wake)) if wake else None,
            "bedtime_sd_min": r(statistics.pstdev(bed), 0) if len(bed) > 1 else None,
            "wake_sd_min": r(statistics.pstdev(wake), 0) if len(wake) > 1 else None,
            "steps_per_day": r(statistics.mean(steps), 0) if steps else None,
            "zone_1_3_min_per_week": r((z[0] or 0) / wk, 0),
            "zone_4_5_min_per_week": r((z[1] or 0) / wk, 0),
            "strength_min_per_week": r((strength_min or 0) / wk, 0),
        }
    return out


def recovery(whoop) -> dict:
    cols = {"recovery_pct": "recovery_score", "hrv_ms": "hrv_rmssd_ms", "resting_hr": "resting_hr",
            "strain": "strain"}
    out = {"daily_last_10": [dict(zip(("date", *cols), row)) for row in whoop.execute(
        f"SELECT date, {', '.join(cols.values())} FROM daily WHERE date >= ? ORDER BY date", (ago(10),))]}
    for k, c in cols.items():
        a7, a30 = (whoop.execute(f"SELECT avg({c}) FROM daily WHERE date >= ?", (ago(d),)).fetchone()[0]
                   for d in (7, 30))
        out[k] = {"avg_7d": r(a7), "avg_30d": r(a30)}
    return out


def training(strava, lifts_db) -> dict:
    acts = [dict(zip(("date", "start", "sport", "name", "miles", "moving_min", "avg_watts", "suffer"), row))
            for row in strava.execute(
        "SELECT date(start_date_local), substr(start_date_local, 12, 5), sport_type, name, "
        "round(distance_m / 1609.344, 1), round(moving_time_s / 60.0), round(average_watts), suffer_score "
        "FROM activities WHERE date(start_date_local) >= ? ORDER BY start_date_local", (ago(21),))]
    weeks = {}
    for label, types, expr in (("run_miles", ("Run", "VirtualRun"), "distance_m / 1609.344"),
                               ("ride_hours_no_ebike", home.RIDE_TYPES, "moving_time_s / 3600.0"),
                               ("ebike_hours", ("EBikeRide", "EMountainBikeRide"), "moving_time_s / 3600.0")):
        weeks[label] = {d: r(v) for d, v in home.weekly(strava, types, expr, weeks=8)}
    lift_days = [d for (d,) in lifts_db.execute(
        "SELECT DISTINCT date FROM workouts WHERE date >= ? ORDER BY date", (ago(56),))]
    return {"weekly_totals_by_monday": weeks, "lifting_dates_8_weeks": lift_days, "activities_3_weeks": acts}


def commute(strava) -> dict:
    """What the ride to the office has taken, by bike and direction."""
    rows = strava.execute(
        "SELECT date(start_date_local), substr(start_date_local, 12, 5), sport_type, "
        "distance_m / 1609.344, moving_time_s / 60.0, elapsed_time_s / 60.0, average_watts "
        "FROM activities WHERE sport_type IN ('Ride', 'EBikeRide', 'GravelRide') "
        "AND date(start_date_local) >= ? AND strftime('%w', date(start_date_local)) BETWEEN '1' AND '5' "
        "ORDER BY 1, 2", (ago(365),)).fetchall()
    legs: dict[tuple, list] = {}
    days_by_month: dict[str, set] = {}
    for d, t, sport, mi, mov, el, w in rows:
        hour = int(t[:2])
        if not COMMUTE_MI[0] <= mi <= COMMUTE_MI[1] or 10 <= hour < 14:
            continue
        leg = "to_work" if hour < 10 else "home"
        legs.setdefault(("ebike" if sport == "EBikeRide" else "road_bike", leg), []).append((t, mov, el, w))
        days_by_month.setdefault(d[:7], set()).add(d)
    out = {"miles_each_way": 26, "drive": "close to an hour each way (Andy)", "legs": {},
           "days_ridden_by_month": {m: len(s) for m, s in sorted(days_by_month.items())}}
    for (bike, leg), v in sorted(legs.items()):
        starts = sorted(t for t, *_ in v)
        watts = [w for *_, w in v if w]
        out["legs"][f"{bike}_{leg}"] = {
            "n": len(v), "moving_min_median": r(statistics.median(m for _, m, _, _ in v), 0),
            "elapsed_min_median": r(statistics.median(e for _, _, e, _ in v), 0),
            "start_earliest": starts[0], "start_median": starts[len(starts) // 2], "start_latest": starts[-1],
            "avg_watts_median": r(statistics.median(watts), 0) if watts else None}
    return out


def flag(name: str, value: float, unit: str, ref: dict) -> dict:
    low = ref.get("low") is not None and value < ref["low"]
    return {"marker": name, "value": value, "unit": unit, "direction": "low" if low else "high",
            "range_low": ref.get("low"), "range_high": ref.get("high")}


def labs() -> dict:
    lab = home.labs()
    bw = yaml.safe_load((home.BLOODWORK / "bloodwork_data.yaml").read_text())
    draws = sorted(bw["draws"], key=lambda d: d["date"])
    latest = lab["latest"]
    ranges = home.resolve_active(bw["reference_ranges"])
    series = lambda name: [(str(d["date"]), d["measurements"][name]["value"])  # noqa: E731
                           for d in draws if name in d["measurements"]][-8:]
    return {"latest_draw": str(latest["date"]), "source": latest["source"],
            "days_since": (TODAY - date.fromisoformat(str(latest["date"]))).days,
            "flagged_out_of_range": [flag(n, v, u, ranges.get(n) or {}) for n, v, u in lab["flagged"]],
            "draw_notes": latest.get("notes"),
            "history": {n: series(n) for n in ("HbA1c", "Glucose", "hsCRP", "Vitamin D", "Apolipoprotein B", "LDL")},
            "key_marker_status": {n: m["status"] for n, m in lab["markers"].items()}}


def nutrition() -> dict:
    n = json.loads((HERE / "nutrition.json").read_text())
    return {"latest_logged_stretch": {k: n[k] for k in ("start", "end", "days_logged", "kcal", "protein_g",
                                                         "carbs_g", "fat_g", "alcohol_g", "protein_g_per_kg")},
            "days_since_last_log": (TODAY - date.fromisoformat(n["end"])).days,
            "night_after_effects": n["nights"]["clear_effects"],
            "night_after_note": "average change in next-morning WHOOP HRV (ms), resting HR (bpm) and recovery (%) "
                                "after a day above the split, own data; 7 of 28 tests exclude zero. High-fat is "
                                ">140 g, high-energy >3,370 kcal, energy after 8pm >328 kcal.",
            "blood_draw_note": "no nutrition-to-lab relationship beyond chance in 9 draws"}


def get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "weekly-planner-script", "Accept": "application/geo+json"})
    with urllib.request.urlopen(req, timeout=30) as f:
        return json.load(f)


def weather() -> dict:
    """NWS hourly forecast at commute hours (it reaches about 6.5 days out)."""
    out = {"source": "api.weather.gov hourly forecast", "fetched": datetime.now(timezone.utc).isoformat()[:16]}
    for place, (lat, lon) in PLACES.items():
        try:
            hourly = get(get(f"https://api.weather.gov/points/{lat},{lon}")["properties"]["forecastHourly"])
        except Exception as e:  # the plan can still be written without a forecast
            out[place] = {"error": str(e)}
            continue
        days: dict[str, dict] = {}
        for p in hourly["properties"]["periods"]:
            day, hour = p["startTime"][:10], int(p["startTime"][11:13])
            for leg, hours in COMMUTE_HOURS.items():
                if hour in hours:
                    days.setdefault(day, {}).setdefault(leg, []).append({
                        "hour": hour, "temp_f": p["temperature"], "wind": f'{p["windSpeed"]} {p["windDirection"]}',
                        "precip_pct": (p.get("probabilityOfPrecipitation") or {}).get("value"),
                        "sky": p["shortForecast"]})
        out[place] = days
    return out


def digest() -> dict:
    strava, streams, whoop, garmin, lifts_db = (home.ro(p) for p in (
        home.STRAVA_DB, home.STREAMS_DB, home.WHOOP_DB, home.GARMIN_DB, home.STRENGTH_DB))
    newest = lambda con, sql: con.execute(sql).fetchone()[0]  # noqa: E731
    return {
        "generated": TODAY.isoformat(), "weekday": TODAY.strftime("%A"),
        "data_through": {"strava": newest(strava, "SELECT max(date(start_date_local)) FROM activities"),
                         "whoop": newest(whoop, "SELECT max(date) FROM daily"),
                         "garmin": newest(garmin, "SELECT max(date) FROM daily"),
                         "strength": newest(lifts_db, "SELECT max(date) FROM workouts")},
        "goals": goals(strava, streams, lifts_db, garmin),
        "lifting_next_session": lifting_next(),
        "whoop_healthspan_inputs": healthspan(whoop, garmin),
        "recovery": recovery(whoop),
        "training": training(strava, lifts_db),
        "labs": labs(),
        "nutrition": nutrition(),
        "commute": commute(strava),
        "weather": weather(),
    }


if __name__ == "__main__":
    OUT.write_text(json.dumps(digest(), indent=1, default=str))
    print(f"wrote {OUT}")
