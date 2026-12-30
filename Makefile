# The same checks CI runs. `make check` before every push.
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
