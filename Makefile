.PHONY: install migrate run worker test lint format schema check

install:
	pip install -e ".[dev]"

migrate:
	python manage.py migrate

run:
	python manage.py runserver

worker:
	celery -A config worker -l info

test:
	pytest --cov --cov-report=term-missing:skip-covered

lint:
	ruff check .

format:
	ruff check . --fix

schema:
	python manage.py spectacular --validate --file schema.yml

check:
	python manage.py check --database default
	python manage.py makemigrations --check --dry-run
