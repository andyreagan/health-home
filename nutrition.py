#!/usr/bin/env python3
"""Build nutrition.html and nutrition.json from the nutrition database.

Food logging is in bursts (about 195 complete days across 2021-2026), so the
page reads it three ways, each matched to what the data can support:

  periods    what each logged stretch averaged
  nights     day-level: what was eaten on day D against WHOOP's reading for
             the night that followed, as a deviation from the 28 days before,
             with that day's strain held constant.  About 190 day-night pairs.
  draws      draw-level: intake averaged over the 90 days before a blood draw
             against the lab values.  Nine draws at most, so this is weak, and
             a permutation test says how many strong correlations chance
             alone produces.

    make nutrition.html
"""
import json
import sqlite3
from datetime import date
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

import generate_correlations as gc
import shell
from nutrition_windows import MIN_DAYS, NUTRITION, WINDOW_DAYS, load_nutrition_windows

P = Path.home() / "projects/2026"
NUTRITION_DB = P / "12-nutrition-database/nutrition.db"
WHOOP_DB = P / "03-whoop-database/whoop.db"
HERE = Path(__file__).parent
TODAY = date.today()
LB_PER_KG = 2.20462

PREDICTORS = [("kcal", "Energy", "kcal"), ("carbs_g", "Carbs", "g"), ("protein_g", "Protein", "g"),
              ("fat_g", "Fat", "g"), ("alcohol_g", "Alcohol", "g"), ("caffeine_mg", "Caffeine", "mg"),
              ("sodium_mg", "Sodium", "mg"), ("last_hour", "Time of last entry", "h"),
              ("kcal_after_8pm", "Energy after 8pm", "kcal")]
OUTCOMES = [("hrv", "HRV (ms)", 1), ("rhr", "Resting HR (bpm)", 1), ("rec", "Recovery (points)", 0),
            ("sleep_h", "Sleep (hours)", 2), ("perf", "Sleep performance (points)", 0)]
BASELINE_DAYS = 28
N_BOOT = 2000
N_PERM = 2000


def ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def partial_slope(x, y, z) -> tuple[float, float]:
    """Correlation and slope of y on x, with z regressed out of both."""
    rx = x - np.polyval(np.polyfit(z, x, 1), z)
    ry = y - np.polyval(np.polyfit(z, y, 1), z)
    return float(np.corrcoef(rx, ry)[0, 1]), float(np.polyfit(rx, ry, 1)[0])


def nights(days: pd.DataFrame) -> pd.DataFrame:
    """Each predictor against each outcome for the following night.

    WHOOP's row for a date holds the sleep that ended that morning and the
    recovery scored from it, so food on day D is paired with the row for D+1.
    The outcome is that reading minus the median of the 28 days before it,
    which takes out the slow drift across years.  Strain on day D is held
    constant.  The interval is a bootstrap over day-night pairs.
    """
    w = pd.read_sql(
        "SELECT date, strain, recovery_score rec, hrv_rmssd_ms hrv, resting_hr rhr, sleep_performance_pct perf, "
        "(sleep_total_in_bed_ms - sleep_awake_ms) / 3.6e6 sleep_h FROM daily", ro(WHOOP_DB),
        parse_dates=["date"]).set_index("date").asfreq("D")
    out = [k for k, _, _ in OUTCOMES]
    dev = w[out] - w[out].shift(1).rolling(BASELINE_DAYS, min_periods=10).median()
    d = days.set_index("date").join(w[["strain"]]).join(dev.shift(-1).add_suffix("_next"))
    rng = np.random.default_rng(1)
    rows = []
    for p, _, _ in PREDICTORS:
        for o in out:
            s = d[[p, o + "_next", "strain"]].dropna()
            if len(s) < 30:
                continue
            x, y, z = (s[c].to_numpy(float) for c in s)
            r, b = partial_slope(x, y, z)
            boot = [partial_slope(x[i], y[i], z[i])[1] for i in (rng.integers(0, len(s), len(s)) for _ in range(N_BOOT))]
            lo, hi = np.percentile(boot, [2.5, 97.5])
            sd = x.std()
            rows.append({"pred": p, "out": o, "n": len(s), "r": r, "sd": sd, "per_sd": b * sd, "lo": lo * sd, "hi": hi * sd})
    t = pd.DataFrame(rows)
    t["clear"] = (t.lo > 0) | (t.hi < 0)
    return t


def draws() -> dict:
    """Intake before each blood draw against the lab values, and how many
    strong correlations appear when the intake rows are shuffled between
    draws."""
    m, _ = gc.load_bloodwork(gc.BLOODWORK_FILE)
    dates = sorted({pt["date"] for pts in m.values() for pt in pts})
    nw = load_nutrition_windows(dates)
    covered = [d for d in dates if nw[d]["nutr_kcal_90d"] is not None]
    keys = [k for k, _, _, _ in NUTRITION]
    labs = {bm: {pt["date"]: pt["value"] for pt in m[bm]} for bm in gc.BIOMARKERS_FOR_CORR if bm in m}

    def pairs(assign: dict) -> list:
        out = []
        for bm, bv in labs.items():
            sh = [d for d in covered if d in bv]
            if len(sh) < 5:
                continue
            y = np.array([bv[d] for d in sh], float)
            if y.std() == 0:
                continue
            for k in keys:
                x = np.array([nw[assign[d]][k] for d in sh], float)
                if x.std() == 0:
                    continue
                out.append((bm, k, len(sh), float(np.corrcoef(x, y)[0, 1])))
        return out

    real = pairs({d: d for d in covered})
    strong = lambda ps: sum(1 for p in ps if abs(p[3]) >= 0.7)  # noqa: E731
    rng = np.random.default_rng(2)
    null = [strong(pairs(dict(zip(covered, rng.permutation(covered))))) for _ in range(N_PERM)]
    return {"covered": [(d, nw[d]["nutr_days_90d"]) for d in covered], "n_draws": len(dates),
            "pairs": sorted(real, key=lambda p: -abs(p[3])), "strong": strong(real),
            "null_median": float(np.median(null)), "null_95": float(np.percentile(null, 95)),
            "null_share": float(np.mean(np.array(null) >= strong(real)))}


def hhmm(h: float) -> str:
    return "" if pd.isna(h) else f"{int(h)}:{int(round((h % 1) * 60)) % 60:02d}"


def build() -> tuple[str, dict]:
    con = ro(NUTRITION_DB)
    days = pd.read_sql("SELECT * FROM days WHERE complete = 1", con, parse_dates=["date"])
    logged = pd.read_sql("SELECT COUNT(*) n FROM days", con).n[0]
    periods = pd.read_sql("SELECT * FROM periods", con)
    entries = pd.read_sql("SELECT * FROM entries WHERE source = 'macrofactor'", con)
    exp = pd.read_sql("SELECT * FROM expenditure", con, parse_dates=["date"]).set_index("date").expenditure
    trend = pd.read_sql("SELECT * FROM weight_trend", con, parse_dates=["date"]).set_index("date").trend_weight
    weight_kg = trend.iloc[-1] / LB_PER_KG

    # Latest stretch with at least 5 logged days, and all logged stretches of 3+
    big = periods[periods.days_logged >= 5]
    last = big.iloc[-1]
    kpis = "".join(
        f'<div class="kpi-card"><div class="kpi-label">{label}</div><div class="kpi-value">{value}</div>'
        f'<div class="kpi-sub">{sub}</div></div>' for label, value, sub in [
            ("Energy", f"{last.kcal:,.0f}", "kcal a day"),
            ("Protein", f"{last.protein_g:.0f} g", f"{last.protein_g / weight_kg:.1f} g per kg"),
            ("Carbs", f"{last.carbs_g:.0f} g", f"{last.carbs_g * 4 / last.kcal:.0%} of energy"),
            ("Fat", f"{last.fat_g:.0f} g", f"{last.fat_g * 9 / last.kcal:.0%} of energy"),
            ("Alcohol", f"{last.alcohol_g:.0f} g", f"a day; a drink is about 14 g"),
        ])
    shown = periods[periods.days_logged >= 3]
    period_rows = "".join(
        f'<tr><td>{r.start}</td><td>{r.end}</td><td>{r.days_logged} of {r.span_days}</td><td>{r.source}</td>'
        f'<td>{r.kcal:,.0f}</td><td>{r.protein_g:.0f}</td><td>{r.carbs_g:.0f}</td><td>{r.fat_g:.0f}</td>'
        f'<td>{r.fiber_g:.0f}</td><td>{r.alcohol_g:.0f}</td><td>{hhmm(r.first_hour)}</td><td>{hhmm(r.last_hour)}</td></tr>'
        for r in shown.iloc[::-1].itertuples())

    # Intake against MacroFactor's expenditure estimate, same days
    mf = days[days.source == "macrofactor"].set_index("date")
    mf = mf.join(exp).dropna(subset=["expenditure"])
    bal = mf.kcal.mean() - mf.expenditure.mean()
    span = (trend.index[-1] - trend.index[0]).days
    trend_change = trend.iloc[-1] - trend.iloc[0]

    # Share of energy by hour of day (MacroFactor entries carry energy)
    by_hour = entries.assign(h=entries.hour.astype(int)).groupby("h").kcal.sum().reindex(range(24), fill_value=0)
    hour_share = (by_hour / by_hour.sum()).round(4).tolist()
    after8 = by_hour[20:].sum() / by_hour.sum()

    # Food and the night after
    nt = nights(days)
    plab = {k: (label, unit) for k, label, unit in PREDICTORS}
    cells = {(r.pred, r.out): r for r in nt.itertuples()}
    head = "".join(f"<th>{escape(label)}</th>" for _, label, _ in OUTCOMES)
    night_rows = ""
    for p, label, unit in PREDICTORS:
        rs = [cells.get((p, o)) for o, _, _ in OUTCOMES]
        if not any(rs):
            continue
        r0 = next(r for r in rs if r)
        tds = ""
        for (o, _, nd), r in zip(OUTCOMES, rs):
            if r is None:
                tds += "<td></td>"
                continue
            txt = f"{r.per_sd:+.{nd}f} ({r.lo:+.{nd}f} to {r.hi:+.{nd}f})"
            tds += f'<td class="{"clear" if r.clear else "dim"}">{txt}</td>'
        night_rows += f'<tr><td>{label}</td><td>{r0.sd:,.0f} {unit}</td><td>{r0.n}</td>{tds}</tr>' if unit != "h" else \
                      f'<tr><td>{label}</td><td>{r0.sd:.1f} {unit}</td><td>{r0.n}</td>{tds}</tr>'
    n_clear, n_tests = int(nt.clear.sum()), len(nt)

    # Food and blood draws
    dr = draws()
    nlab = {k: label.replace(" 90d", "") for k, label, _, _ in NUTRITION}
    draw_rows = "".join(f"<tr><td>{bm}</td><td>{nlab[k]}</td><td>{n}</td><td>{r:+.2f}</td></tr>" for bm, k, n, r in dr["pairs"][:8])
    covered = ", ".join(f"{d} ({n})" for d, n in dr["covered"])

    generated = TODAY.isoformat()
    payload = json.dumps({
        "periods": {"labels": shown.start.tolist(), "kcal": shown.kcal.round(0).tolist(), "days": shown.days_logged.tolist()},
        "hours": hour_share})
    html = shell.head("Andy — Nutrition", generated, PAGE_CSS) + f"""<body>

{shell.sidebar("nutrition.html")}
<div class="main">
  <div class="topbar"><div>
    <h1>Nutrition</h1>
    <div class="subtitle">Food logs from Cronometer (2021 to 2025) and MacroFactor (from October 2025):
      {logged} days with anything logged, {len(days)} of them complete. Generated {generated}.</div>
  </div></div>
  <div class="content">
    <h2 class="section-heading">Latest logged stretch <span class="more">{last.start} to {last.end}, {last.days_logged} days</span></h2>
    <div class="kpi-strip">{kpis}</div>
    <div class="note">Logging is in bursts, so a single day or week says little. A stretch is a run of complete days
      with no gap longer than a week, and the numbers are the mean over the days logged in it. A day counts as complete
      at 1,500 kcal or more.</div>

    <h2 class="section-heading">Logged stretches</h2>
    <div class="chart-area" id="periods"></div>
    <div class="table-wrap"><table><thead><tr><th>From</th><th>To</th><th>Days logged</th><th>App</th><th>kcal</th>
      <th>Protein g</th><th>Carbs g</th><th>Fat g</th><th>Fiber g</th><th>Alcohol g</th><th>First entry</th><th>Last entry</th>
      </tr></thead><tbody>{period_rows}</tbody></table></div>
    <div class="note">Stretches of three or more logged days, newest first. Entry times exist for Cronometer between
      May 2022 and February 2023 and for all of MacroFactor.</div>

    <h2 class="section-heading">Time of day</h2>
    <div class="chart-area" id="hours"></div>
    <div class="note">Share of logged energy by hour, MacroFactor entries only ({len(entries):,} entries).
      {after8:.0%} of energy is logged at 8pm or later. More than half the entries sit exactly on the hour, so this is
      hour-level at best.</div>

    <h2 class="section-heading">Intake against expenditure</h2>
    <div class="note">On the {len(mf)} complete MacroFactor days, logged intake averaged {mf.kcal.mean():,.0f} kcal and
      MacroFactor's expenditure estimate averaged {mf.expenditure.mean():,.0f}, a difference of {bal:+,.0f} kcal a day.
      Over the {span} days of the export, trend weight went from {trend.iloc[0]:.1f} to {trend.iloc[-1]:.1f} lb
      ({trend_change:+.1f}). These do not have to agree: the logged days are {len(mf) / span:.0%} of the days, and
      MacroFactor works its expenditure out from the same logs and weigh-ins.</div>

    <h2 class="section-heading">Food and the night after</h2>
    <div class="table-wrap"><table><thead><tr><th>Eaten that day</th><th>One SD is</th><th>Days</th>{head}</tr></thead>
      <tbody>{night_rows}</tbody></table></div>
    <div class="note">Each cell is the change in WHOOP's reading for the following night per one standard deviation
      more of the row, with a 95% interval; cells whose interval excludes zero are in bold.
      The reading is taken as a deviation from the median of the {BASELINE_DAYS} days before, and that day's strain
      is held constant. {n_clear} of {n_tests} intervals exclude zero where about {n_tests * 0.05:.0f} would by chance.
      <br>This is association on the days I chose to log. Energy, fat and carbs move together, so the rows are not
      separate effects, and a big eating day differs from other days in more ways than food.</div>

    <h2 class="section-heading">Food and blood draws</h2>
    <div class="table-wrap"><table><thead><tr><th>Lab</th><th>Intake, {WINDOW_DAYS} days before</th><th>Draws</th><th>r</th></tr></thead>
      <tbody>{draw_rows}</tbody></table></div>
    <div class="note">{len(dr["covered"])} of {dr["n_draws"]} draws have at least {MIN_DAYS} complete logged days in
      the {WINDOW_DAYS} days before them: {covered}. Across {len(dr["pairs"])} lab and nutrient pairs, {dr["strong"]}
      have a correlation of 0.7 or stronger. Shuffling which intake goes with which draw gives a median of
      {dr["null_median"]:.0f} such pairs and {dr["strong"]} or more in {dr["null_share"]:.0%} of shuffles, so the table
      above is what chance looks like at this sample size. The same intake averages are columns in
      <a href="correlations.html">Correlations</a> and candidates in <a href="models.html">Models</a>.</div>

    <h2 class="section-heading">Where this comes from</h2>
    <div class="note">The exports and the code that turns them into a database are in the nutrition-database repo,
      which is private. This page is built by
      <a href="https://github.com/andyreagan/health-home/blob/main/nutrition.py">nutrition.py</a>.</div>
  </div>
</div>
<script>
const D = {payload};
AR.barChart('#periods', {{labels: D.periods.labels, values: D.periods.kcal, height: 220,
  yFmt: v => d3.format(',')(v), xFmt: l => l.slice(0, 7),
  tip: i => D.periods.labels[i] + ': ' + d3.format(',')(D.periods.kcal[i]) + ' kcal a day over ' + D.periods.days[i] + ' days'}});
AR.barChart('#hours', {{labels: d3.range(24).map(String), values: D.hours, height: 200,
  yFmt: v => Math.round(v * 100) + '%', tip: i => i + ':00, ' + (D.hours[i] * 100).toFixed(1) + '% of energy'}});
</script>
</body>
</html>
"""
    best = nt[nt.clear].assign(a=lambda t: t.r.abs()).sort_values("a", ascending=False)
    summary = {"start": last.start, "end": last.end, "days_logged": int(last.days_logged),
               "kcal": round(float(last.kcal)), "protein_g": round(float(last.protein_g)),
               "carbs_g": round(float(last.carbs_g)), "fat_g": round(float(last.fat_g)),
               "alcohol_g": round(float(last.alcohol_g), 1), "protein_g_per_kg": round(float(last.protein_g / weight_kg), 2),
               "complete_days": int(len(days)),
               "periods": [{"start": r.start, "kcal": round(r.kcal), "protein_g": round(r.protein_g)} for r in big.itertuples()],
               "nights": {"clear": n_clear, "tests": n_tests,
                          "top": [{"pred": r.pred, "out": r.out, "n": int(r.n), "per_sd": round(r.per_sd, 2)} for r in best.head(5).itertuples()]},
               "draws": {"covered": len(dr["covered"]), "strong": dr["strong"], "null_median": dr["null_median"]}}
    return html, summary


PAGE_CSS = """<style>
  .section-heading { margin-top: 28px; border-bottom: 1px solid var(--border); padding-bottom: 6px; }
  .section-heading .more { font-weight: 400; font-size: .78rem; color: var(--muted); margin-left: 8px; }
  .note { max-width: 860px; }
  td.dim { color: var(--muted); }
  td.clear { font-weight: 600; }
  table { font-size: .82rem; }
</style>"""

if __name__ == "__main__":
    html, summary = build()
    (HERE / "nutrition.html").write_text(html)
    (HERE / "nutrition.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(f"wrote nutrition.html ({len(html):,} bytes), nutrition.json")
    print(json.dumps(summary["nights"]), json.dumps(summary["draws"]))
