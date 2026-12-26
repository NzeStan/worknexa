from django.apps import AppConfig


class EmployeesConfig(AppConfig):
    name = "apps.employees"
    label = "employees"

    def ready(self) -> None:
        from . import imports  # noqa: F401  registers import templates
