# 0001: Modular monolith on Django REST Framework

**Status:** accepted

## Context
WorkNexa needs HR, attendance, leave, payroll, payments and notifications that share data closely
(attendance feeds payroll, leave feeds attendance, approvals touch everything). The team is small.

## Decision
One Django project with well-separated apps. Each app owns its models, keeps business rules in
`services.py` and exposes a REST API in `api.py`. Apps talk through services and signals, never by
reaching into each other's views. PostgreSQL, Celery and Redis support it. Backend only; the
frontend consumes the OpenAPI schema.

## Consequences
Simple to run, test and deploy. Clear app boundaries keep the option of splitting out a service
later (e.g. payments) if load or compliance demands it.
