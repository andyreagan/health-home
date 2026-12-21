#!/usr/bin/env python3
"""Build projections.html: where the current numbers go by age 100.

Four numbers are carried forward from today: VO2max, FTP, 5k time and
deadlift 1RM.  The point is not the forecast.  It is to see how much a
change made now is worth at 80 or 100, and what is needed now to be above a
chosen level then (Peter Attia's backcasting).

How each is projected
  VO2max    falls by a percentage per decade that grows with age (AEROBIC).
  FTP       the same curve: at constant weight, sustainable power moves with
            VO2max.
  5k        the Daniels VDOT that today's time implies is put on the same
            curve, and turned back into a time at each age.
  Deadlift  falls by a percentage per decade that grows with age (STRENGTH).

The decline rates are for the general population, taken from the papers in
REFERENCES, not fit to my data:
  AEROBIC   Fleg 2005 followed 810 adults for a median of 8 years: peak VO2
            fell 3 to 6% per decade in the 20s and 30s and more than 20% per
            decade from the 70s.  A secondary summary of the paper gives 8.3%
            for men from 40 and 23.2% from 70.  The 50s and 60s here are
            interpolated between those.
  STRENGTH  Hughes 2001: knee extensor strength fell about 14% per decade in
            adults followed from ages 46 to 78.  Goodpaster 2006: 3.4% a year
            in men over 70, which is 29% per decade.  Nothing is cited for
            the 30s and 40s; no loss and 5% are assumptions.
People who keep training lose less.  Masters endurance athletes who hold
their training volume lose about 5 to 6.5% of VO2max per decade (Rogers 1990;
Burtscher 2022), roughly half the typical rate in midlife, and trained
masters powerlifters lose about 0.3% a year on the deadlift (OpenPowerlifting
analysis, 2025).
The "rate of decline" control scales the typical rates for that.  A change
made today is carried forward in proportion: that is an assumption, and it
only holds if the training that produced it continues.
"""
import json
import sqlite3
from datetime import date
from pathlib import Path

import yaml

import build

HERE = Path(__file__).parent
BIRTH_YEAR = 1989            # only the year is public; age is taken from 1 July

# percent lost per decade, by the age the decade starts at
AEROBIC = {30: 5, 40: 8, 50: 13, 60: 18, 70: 23, 80: 23, 90: 23}
STRENGTH = {30: 0, 40: 5, 50: 14, 60: 14, 70: 29, 80: 29, 90: 29}

REFERENCES = [
    ("Fleg JL, et al. Accelerated longitudinal decline of aerobic capacity in healthy older adults. Circulation 2005;112:674-82.",
     "https://doi.org/10.1161/CIRCULATIONAHA.105.545459"),
    ("Rogers MA, et al. Decline in VO2max with aging in master athletes and sedentary men. J Appl Physiol 1990;68:2195-9.",
     "https://profiles.wustl.edu/en/publications/decline-in-vo2-max-with-aging-in-master-athletes-and-sedentary-me/"),
    ("Burtscher J, et al. The impact of training on the loss of cardiorespiratory fitness in aging masters endurance athletes. Int J Environ Res Public Health 2022;19:11050.",
     "https://doi.org/10.3390/ijerph191711050"),
    ("Tanaka H, Seals DR. Endurance exercise performance in Masters athletes: age-associated changes and underlying physiological mechanisms. J Physiol 2008;586:55-63.",
     "https://pmc.ncbi.nlm.nih.gov/articles/PMC2375571"),
    ("Hughes VA, et al. Longitudinal muscle strength changes in older adults: influence of muscle mass, physical activity, and health. J Gerontol A 2001;56:B209-17.",
     "https://pubmed.ncbi.nlm.nih.gov/11320101/"),
    ("Goodpaster BH, et al. The loss of skeletal muscle strength, mass, and quality in older adults: the Health, Aging and Body Composition Study. J Gerontol A 2006;61:1059-64.",
     "https://pubmed.ncbi.nlm.nih.gov/17077199/"),
    ("Analysis of OpenPowerlifting results in masters lifters (2025): about -0.33% a year on the deadlift in men.",
     "https://hrcak.srce.hr/en/341126"),
    ("Shephard RJ. Maximal oxygen intake and independence in old age. Br J Sports Med 2009;43:342-6.",
     "https://bjsm.bmj.com/content/43/5/342"),
]


def age_on(d: str) -> float:
    return (date.fromisoformat(d[:10]) - date(BIRTH_YEAR, 7, 1)).days / 365.25


def data() -> dict:
    strava, streams, lifts, garmin = (build.ro(p) for p in (build.STRAVA_DB, build.STREAMS_DB, build.STRENGTH_DB, build.GARMIN_DB))
    other = yaml.safe_load(build.OTHER_FILE.read_text())
    today = date.today().isoformat()
    run, st = build.running(strava), build.strength(lifts)
    efforts = build.power_bests(strava, streams)

    fives = [r for r in other["races"] if r["sport"] == "run" and r["category"] == "5k"]
    best = build.best_5k(run, other)
    five_k = best["seconds"]
    # "now" is the highest-ranked current source of each metric; the history
    # dots are the first-ranked source's own record (TrainerRoad, lab tests).
    ftp = build.ftp_metric(other, efforts)
    vo2 = build.vo2max_metric(other, efforts, best, run["monthly"],
                              build.kg_lookup(build.weight(garmin, st["bodyweight"])))
    src = lambda m: f'{m["win"]["label"]}, {m["win"]["date"]}: {m["win"]["detail"]}'  # noqa: E731
    hist = lambda m: [[round(age_on(d), 2), v] for d, v in m["ranked"][0]["series"]]  # noqa: E731
    dl = st["Deadlift"]
    bw = st["bodyweight"][-1][1]
    month = lambda m: [[round(age_on(k + "-15"), 2), round(v, 1)] for k, v in sorted(m.items())]  # noqa: E731
    return {
        "age": round(age_on(today), 2), "generated": today, "aerobic": AEROBIC, "strength": STRENGTH,
        "metrics": [
            {"id": "vo2", "name": "VO₂max", "unit": "ml/kg/min", "curve": "aerobic", "now": round(vo2["win"]["value"], 1),
             "source": src(vo2), "history": hist(vo2),
             "target": 18, "target_age": 90,
             "target_note": "Shephard 2009 puts the level below which men are likely to lose independence at "
                            "about 18 ml/kg/min (15 for women)."},
            {"id": "ftp", "name": "FTP", "unit": "W", "curve": "aerobic", "now": round(ftp["win"]["value"]),
             "source": src(ftp), "history": hist(ftp),
             "target": 100, "target_age": 90, "target_note": "A placeholder."},
            {"id": "5k", "name": "5k", "unit": "", "curve": "vdot", "now": round(five_k), "lower_is_better": True,
             "source": "Best 5k race or equivalent in the last 90 days",
             "history": [[round(age_on(r["date"]), 2), r["time_seconds"]] for r in fives],
             "target": 2400, "target_age": 90, "target_note": "40:00, a placeholder."},
            {"id": "dl", "name": "Deadlift 1RM", "unit": "lb", "curve": "strength", "now": dl["current"][1],
             "source": f'Best estimated 1RM in the last {build.CURRENT_DAYS} days ({dl["current"][0]}); all-time {dl["best"][1]:.0f}',
             "history": month(dl["monthly"]),
             "target": round(bw), "target_age": 90, "target_note": f"Body weight ({bw:.0f} lb), a placeholder."},
        ],
    }


PAGE = """<!DOCTYPE html>
<html lang="en" data-site="home">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="ar-repo" content="health-home">
<meta name="ar-generated" content="__GENERATED__">
<title>Andy's projections to age 100</title>
<link rel="stylesheet" href="ar.css">
<script src="https://cdn.jsdelivr.net/npm/d3@7.9.0/dist/d3.min.js"></script>
<script src="ar.js"></script>
<style>
  .section-heading { margin-top: 28px; border-bottom: 1px solid var(--border); padding-bottom: 6px; }
  .controls { display: flex; flex-wrap: wrap; gap: 18px 28px; align-items: end; margin: 10px 0 4px; font-size: .85rem; }
  .controls label { display: flex; flex-direction: column; gap: 4px; color: var(--muted); }
  .controls output { color: var(--text); font-weight: 600; }
  .controls input[type=number] { width: 80px; background: var(--surface); color: var(--text); border: 1px solid var(--border); border-radius: 4px; padding: 3px 6px; }
  .proj { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 20px; align-items: start; }
  @media (max-width: 900px) { .proj { grid-template-columns: 1fr; } }
  .proj svg { width: 100%; height: 300px; display: block; }
  .proj table { font-size: .82rem; }
  .axis text { fill: var(--muted); font-size: 11px; } .axis path, .axis line { stroke: var(--axis); }
  .gridline { stroke: var(--grid); }
  .dim { color: var(--muted); }
  .note { max-width: 860px; } .note p { margin: 0 0 8px; }
</style>
</head>
<body>

__SIDEBAR__
<div class="main">
  <div class="topbar"><div><h1>Projections to age 100</h1>
    <div class="subtitle">Today's numbers carried forward. Generated __GENERATED__.</div></div></div>
  <div class="content">
    <div class="note"><p>Each chart starts from today's value and applies a typical rate of decline with age. Change
    today's level or the rate of decline to see what it is worth later. The dashed line is the unchanged projection;
    dots are my measured history.</p></div>
    <div class="controls">
      <label>Rate of decline, share of typical <output id="rate-out"></output>
        <input type="range" id="rate" min="40" max="120" step="5" value="100"></label>
      <label>Hold today's level until age <output id="hold-out"></output>
        <input type="range" id="hold" min="37" max="70" step="1" value="37"></label>
    </div>
    <div id="charts"></div>
    <h2 class="section-heading">How the projections are made</h2>
    <div class="note">__METHODS__</div>
    <h2 class="section-heading">References</h2>
    <div class="note">__REFS__</div>
  </div>
</div>
<script>
const D = __DATA__;
const AGES = d3.range(Math.floor(D.age), 101);
const fmtTime = s => Math.floor(s / 60) + ':' + String(Math.round(s % 60)).padStart(2, '0');
// Daniels & Gilbert
const vdot = s => { const t = s / 60, v = 5000 / t;
  return (-4.60 + 0.182258 * v + 0.000104 * v * v) / (0.8 + 0.1894393 * Math.exp(-0.012778 * t) + 0.2989558 * Math.exp(-0.1932605 * t)); };
const timeFor = target => { let lo = 600, hi = 14400;          // vdot falls as time rises
  for (let i = 0; i < 50; i++) { const mid = (lo + hi) / 2; if (vdot(mid) > target) lo = mid; else hi = mid; } return (lo + hi) / 2; };

// share of today's level left at each age
function factor(table, rate, hold) {
  let f = 1; const out = {};
  for (const a of AGES) {
    out[a] = f;
    if (a + 1 > hold) {
      const dec = Math.min(90, Math.max(30, Math.floor(a / 10) * 10));
      f *= Math.pow(1 - table[dec] / 100 * rate, 0.1);
    }
  }
  return out;
}
function project(m, boost, rate, hold) {
  const f = factor(m.curve === 'strength' ? D.strength : D.aerobic, rate, hold);
  if (m.curve === 'vdot') { const v0 = vdot(m.now) * (1 + boost); return AGES.map(a => [a, timeFor(v0 * f[a])]); }
  return AGES.map(a => [a, m.now * (1 + boost) * f[a]]);
}

const root = d3.select('#charts');
const state = {};
for (const m of D.metrics) {
  state[m.id] = {boost: 0, target: m.target, targetAge: m.target_age};
  const fmt = m.id === '5k' ? fmtTime : v => d3.format('.3~g')(v);
  const sec = root.append('div');
  sec.append('h2').attr('class', 'section-heading').text(m.name);
  sec.append('div').attr('class', 'dim').style('font-size', '.82rem')
    .text(`Today: ${fmt(m.now)}${m.unit ? ' ' + m.unit : ''}. ${m.source}.`);
  const c = sec.append('div').attr('class', 'controls');
  const lb = c.append('label').html(`${m.id === '5k' ? 'Fitness' : 'Level'} today, change <output></output>`);
  lb.append('input').attr('type', 'range').attr('min', -20).attr('max', 30).attr('step', 1).attr('value', 0)
    .on('input', function () { state[m.id].boost = +this.value / 100; draw(); });
  const lt = c.append('label').text(m.id === '5k' ? 'Target (seconds)' : 'Target');
  lt.append('input').attr('type', 'number').attr('value', m.target)
    .on('input', function () { state[m.id].target = +this.value; draw(); });
  const la = c.append('label').text('at age');
  la.append('input').attr('type', 'number').attr('value', m.target_age).attr('min', 40).attr('max', 100)
    .on('input', function () { state[m.id].targetAge = +this.value; draw(); });
  const row = sec.append('div').attr('class', 'proj');
  m.svg = row.append('svg'); m.side = row.append('div'); m.out = lb.select('output'); m.fmt = fmt;
  sec.append('div').attr('class', 'dim').style('font-size', '.8rem').text('Target: ' + m.target_note);
}

function draw() {
  const rate = +d3.select('#rate').property('value') / 100, hold = +d3.select('#hold').property('value');
  d3.select('#rate-out').text(Math.round(rate * 100) + '%');
  d3.select('#hold-out').text(hold <= Math.floor(D.age) ? 'no hold' : hold);
  for (const m of D.metrics) {
    const s = state[m.id];
    m.out.text((s.boost >= 0 ? '+' : '') + Math.round(s.boost * 100) + '%');
    const base = project(m, 0, 1, 0), scen = project(m, s.boost, rate, hold);
    const W = m.svg.node().clientWidth || 700, H = 300, mg = {t: 10, r: 14, b: 26, l: 48};
    const hist = m.history.filter(h => h[0] >= 20);
    const x = d3.scaleLinear([Math.min(d3.min(hist, h => h[0]) ?? D.age, D.age) - 0.5, 100], [mg.l, W - mg.r]);
    const ys = [...base, ...scen, ...hist].map(p => p[1]).concat([s.target]);
    const cap = m.id === '5k' ? Math.min(d3.max(ys), 3600) : d3.max(ys);
    const y = d3.scaleLinear([m.lower_is_better ? cap * 1.03 : 0, m.lower_is_better ? d3.min(ys) * 0.95 : cap * 1.05], [H - mg.b, mg.t]).clamp(true);
    const g = m.svg.attr('viewBox', `0 0 ${W} ${H}`).html('').append('g');
    g.append('g').attr('class', 'axis').attr('transform', `translate(0,${H - mg.b})`).call(d3.axisBottom(x).ticks(8).tickFormat(d => d));
    g.append('g').attr('class', 'axis').attr('transform', `translate(${mg.l},0)`).call(d3.axisLeft(y).ticks(5).tickFormat(m.fmt));
    g.selectAll('.gridline').data(y.ticks(5)).join('line').attr('class', 'gridline').attr('x1', mg.l).attr('x2', W - mg.r).attr('y1', y).attr('y2', y);
    const line = d3.line().x(p => x(p[0])).y(p => y(p[1]));
    g.append('line').attr('x1', mg.l).attr('x2', W - mg.r).attr('y1', y(s.target)).attr('y2', y(s.target))
      .attr('stroke', 'var(--warn)').attr('stroke-dasharray', '2 4');
    g.append('line').attr('x1', x(s.targetAge)).attr('x2', x(s.targetAge)).attr('y1', mg.t).attr('y2', H - mg.b)
      .attr('stroke', 'var(--warn)').attr('stroke-dasharray', '2 4');
    g.append('path').attr('d', line(base)).attr('fill', 'none').attr('stroke', 'var(--gray)').attr('stroke-dasharray', '5 4').attr('stroke-width', 1.5);
    g.append('path').attr('d', line(scen)).attr('fill', 'none').attr('stroke', 'var(--accent)').attr('stroke-width', 2);
    g.selectAll('circle').data(hist).join('circle').attr('cx', h => x(h[0])).attr('cy', h => y(h[1])).attr('r', 2.5)
      .attr('fill', 'var(--muted)').attr('opacity', .7);

    // table, crossing age, and the level needed today
    const at = (arr, a) => arr.find(p => p[0] === a)[1];
    const better = (v, t) => m.lower_is_better ? v <= t : v >= t;
    const cross = scen.find(p => !better(p[1], s.target));
    const ta = Math.min(100, Math.max(AGES[0], Math.round(s.targetAge)));
    let need;                                        // today's level that lands on the target at the target age
    if (m.curve === 'vdot') {
      const f = factor(D.aerobic, rate, hold)[ta]; need = timeFor(vdot(s.target) / f);
    } else {
      need = s.target / factor(m.curve === 'strength' ? D.strength : D.aerobic, rate, hold)[ta];
    }
    const rows = [50, 60, 70, 80, 90, 100].map(a =>
      `<tr><td>${a}</td><td>${m.fmt(at(base, a))}</td><td>${m.fmt(at(scen, a))}</td></tr>`).join('');
    m.side.html(
      `<table><thead><tr><th>Age</th><th>Unchanged</th><th>Scenario</th></tr></thead><tbody>${rows}</tbody></table>` +
      `<p style="font-size:.82rem;line-height:1.5;margin-top:10px">` +
      (cross ? `Crosses ${m.fmt(s.target)} ${m.unit} at age <b>${cross[0]}</b>.` : `Stays ${m.lower_is_better ? 'under' : 'above'} ${m.fmt(s.target)} ${m.unit} to 100.`) +
      `<br>To be at ${m.fmt(s.target)} at ${ta} with this rate of decline, today's level has to be <b>${m.fmt(need)} ${m.unit}</b> ` +
      `(today: ${m.fmt(m.now)}).</p>`);
  }
}
d3.selectAll('#rate, #hold').on('input', draw);
window.addEventListener('resize', draw);
draw();
</script>
</body>
</html>
"""


def methods() -> str:
    doc = __doc__.split("How each is projected", 1)[1]
    paras, cur = [], []
    for line in doc.splitlines():
        if line.strip():
            cur.append(line.strip())
        elif cur:
            paras.append(" ".join(cur))
            cur = []
    if cur:
        paras.append(" ".join(cur))
    rates = lambda t: ", ".join(f"{a}s {p}%" for a, p in t.items() if a < 90)  # noqa: E731
    paras.append(f"Per decade, aerobic: {rates(AEROBIC)}. Strength: {rates(STRENGTH)}. Ages 90 and up use the 80s rate. I have not read the full text of these papers; the figures are from their abstracts and summaries.")
    return "".join(f"<p>{p}</p>" for p in paras)


if __name__ == "__main__":
    d = data()
    html = (PAGE.replace("__DATA__", json.dumps(d)).replace("__GENERATED__", d["generated"])
            .replace("__METHODS__", methods())
            .replace("__SIDEBAR__", build.shell.sidebar("projections.html"))
            .replace("__REFS__", "".join(f'<p><a href="{u}">{c}</a></p>' for c, u in REFERENCES)))
    (HERE / "projections.html").write_text(html)
    print(f"wrote projections.html ({len(html):,} bytes)")
    for m in d["metrics"]:
        print(f'  {m["name"]}: {m["now"]} {m["unit"]}')
