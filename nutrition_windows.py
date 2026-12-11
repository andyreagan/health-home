"""Average logged intake in the 90 days before a date, from nutrition.db.

Food logging is in bursts, so a window is only used when it holds at least
MIN_DAYS complete days.  The average is over the days that were logged, which
assumes they are typical of the days that were not.
"""
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

NUTRITION_DB = Path.home() / "projects/2026/12-nutrition-database/nutrition.db"
WINDOW_DAYS = 90
MIN_DAYS = 5

# (key, label, column in days, expected direction)
NUTRITION = [
    ("nutr_kcal_90d",    "Energy intake 90d (kcal/day)", "kcal",       "?"),
    ("nutr_protein_90d", "Protein 90d (g/day)",          "protein_g",  "?"),
    ("nutr_carbs_90d",   "Carbs 90d (g/day)",            "carbs_g",    "?"),
    ("nutr_fat_90d",     "Fat 90d (g/day)",              "fat_g",      "?"),
    ("nutr_satfat_90d",  "Saturated fat 90d (g/day)",    "sat_fat_g",  "?"),
    ("nutr_fiber_90d",   "Fiber 90d (g/day)",            "fiber_g",    "?"),
    ("nutr_alcohol_90d", "Alcohol 90d (g/day)",          "alcohol_g",  "?"),
    ("nutr_sodium_90d",  "Sodium 90d (mg/day)",          "sodium_mg",  "?"),
]
COVARIATES_4 = [(k, label, d, "Nutrition") for k, label, _, d in NUTRITION]   # correlations page
COVARIATES_3 = [(k, label, "Nutrition") for k, label, _, _ in NUTRITION]      # models page


def load_nutrition_windows(dates: list[str]) -> dict[str, dict]:
    out = {}
    if not NUTRITION_DB.exists():
        return out
    cols = ", ".join(f"AVG({c})" for _, _, c, _ in NUTRITION)
    con = sqlite3.connect(f"file:{NUTRITION_DB}?mode=ro", uri=True)
    for d in dates:
        since = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=WINDOW_DAYS)).strftime("%Y-%m-%d")
        r = con.execute(f"SELECT COUNT(*), {cols} FROM days WHERE complete = 1 AND date >= ? AND date < ?",
                        (since, d)).fetchone()
        ok = r[0] >= MIN_DAYS
        out[d] = {k: (r[i + 1] if ok else None) for i, (k, _, _, _) in enumerate(NUTRITION)}
        out[d]["nutr_days_90d"] = r[0]
    con.close()
    return out
