from django.apps import AppConfig


class OrganisationConfig(AppConfig):
    name = "apps.organisation"
    label = "organisation"

    def ready(self) -> None:
        from . import imports  # noqa: F401  registers import templates
