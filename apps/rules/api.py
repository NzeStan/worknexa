from __future__ import annotations

from typing import Any

from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response

from apps.core.api import CompanyAPIView

from .formula import FormulaError, evaluate_set


class FormulaTestSerializer(serializers.Serializer):
    formulas = serializers.DictField(child=serializers.CharField(max_length=2000),
                                     help_text='e.g. {"housing": "basic * 0.2", '
                                     '"gross": "basic + housing"}')
    inputs = serializers.DictField(help_text='e.g. {"basic": 300000}')


class FormulaTestView(CompanyAPIView):
    """Try formulas before saving them: returns every value in calculation order, or the
    exact error and position."""

    permission_map = {"post": "formulas.test"}
    serializer_class = FormulaTestSerializer

    def post(self, request: Request) -> Response:
        s = FormulaTestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        try:
            result = evaluate_set(s.validated_data["formulas"], s.validated_data["inputs"])
        except FormulaError as exc:
            return Response({"ok": False, "error": exc.message, "position": exc.position},
                            status=400)
        values: dict[str, Any] = {k: str(v) if not isinstance(v, bool | list | tuple) else v
                                  for k, v in result.values.items()}
        return Response({"ok": True, "order": result.order, "values": values})
