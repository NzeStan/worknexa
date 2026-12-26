"""Abstract bases shared by every WorkNexa model."""

import uuid

from django.db import models


class TimeStampedModel(models.Model):
    """Public UUID for APIs (internal integer keys never leave the server) plus timestamps."""

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
