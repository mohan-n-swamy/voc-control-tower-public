.PHONY: start

VENV := .venv

start: .env $(VENV)/.deps
	$(VENV)/bin/python bin/voc-demo.py
	$(VENV)/bin/pytest -q tests_public/

.env:
	cp .env.example .env

$(VENV)/.deps: pyproject.toml
	[ -x $(VENV)/bin/python ] || python3 -m venv $(VENV)
	$(VENV)/bin/pip install --no-cache-dir -q -e '.[dev]'
	touch $@
