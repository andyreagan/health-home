# uv supplies pyyaml so the build does not depend on which python3 is on PATH.
PYTHON ?= uv run --no-project --with pyyaml python3
P = $(HOME)/projects/2026

SOURCES = $(P)/03-strava-database/strava.db $(P)/03-whoop-database/whoop.db \
          $(P)/03-garmin-database/garmin.db $(P)/03-bloodwork/bloodwork_data.yaml \
          $(P)/12-strength-database/strength.db $(P)/12-health-other/other_data.yaml

all: index.html projections.html

index.html: build.py $(SOURCES) $(P)/03-bloodwork/bioage.json
	$(PYTHON) build.py

projections.html: projections.py build.py $(SOURCES)
	$(PYTHON) projections.py

.PHONY: clean
clean:
	rm -f index.html projections.html
