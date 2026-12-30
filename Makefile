# `make check` before every push: the lint, format, type and test checks CI
# runs. `make audit` checks the lock against the vulnerability advisories.
.PHONY: install lint format types test audit check

install:
	python -m pip install -e ".[dev]"

lint:
	ruff check .
	ruff format --check .

format:
	ruff check --fix .
	ruff format .

types:
	mypy

test:
	pytest -q

audit:
	pip-audit --no-deps --disable-pip -r requirements.lock.txt

check: lint types test
