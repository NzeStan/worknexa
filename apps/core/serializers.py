"""Serializer helpers: refer to company records by UUID, only within the current company."""

from __future__ import annotations

from typing import Any

from rest_framework import serializers


class CompanyRelatedField(serializers.SlugRelatedField):
    """A foreign key written and read as the related record's UUID.

    The queryset is evaluated through the tenant manager at request time, so a UUID from
    another company simply does not exist.
    """

    def __init__(self, model: Any, **kwargs: Any) -> None:
        self.model = model
        kwargs.setdefault("slug_field", "uuid")
        super().__init__(**kwargs)

    def get_queryset(self) -> Any:
        return self.model.objects.all()
