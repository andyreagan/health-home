# uv supplies pyyaml so the build does not depend on which python3 is on PATH.
PYTHON ?= uv run --no-project --with pyyaml --with pandas python3
P = $(HOME)/projects/2026

SOURCES = $(P)/03-strava-database/strava.db $(P)/03-whoop-database/whoop.db \
          $(P)/03-garmin-database/garmin.db $(P)/03-bloodwork/bloodwork_data.yaml \
          $(P)/12-strength-database/strength.db $(P)/12-health-other/other_data.yaml
NUTRITION = $(P)/12-nutrition-database/nutrition.db
LABS_CODE = $(P)/03-bloodwork/fitness_sources.py $(P)/03-bloodwork/ranges.py

all: nutrition.html index.html projections.html correlations.html models.html

# The nutrition database is built from exports in its own repo.
$(NUTRITION): $(P)/12-nutrition-database/nutrition_db.py $(wildcard $(P)/12-nutrition-database/sources/*/*.csv)
	$(MAKE) -C $(P)/12-nutrition-database

# Writes nutrition.json too, which index.html reads.
nutrition.html: nutrition.py nutrition_windows.py generate_correlations.py shell.py $(NUTRITION) $(SOURCES)
	$(PYTHON) nutrition.py

index.html: build.py shell.py nutrition.html $(SOURCES) $(P)/03-bloodwork/bioage.json
	$(PYTHON) build.py

projections.html: projections.py build.py shell.py $(SOURCES)
	$(PYTHON) projections.py

# Lab values against everything else.  Moved here from the bloodwork repo.
correlations.html: generate_correlations.py nutrition_windows.py shell.py $(LABS_CODE) $(NUTRITION) $(SOURCES)
	$(PYTHON) generate_correlations.py

models.html: generate_models.py nutrition_windows.py shell.py correlations.html $(LABS_CODE) $(NUTRITION) $(SOURCES)
	$(PYTHON) generate_models.py

.PHONY: clean
clean:
	rm -f index.html projections.html nutrition.html nutrition.json correlations.html models.html

# Facts for the weekly coach (git-ignored; the plan itself lives in ~/brain/coach.org).
.PHONY: coach
coach: nutrition.html
	$(PYTHON) coach.py
