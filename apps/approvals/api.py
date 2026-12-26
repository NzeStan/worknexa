from __future__ import annotations

from typing import Any

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from apps.audit.services import log_action
from apps.core.api import CompanyGenericViewSet, CompanyViewSet, actor
from apps.core.serializers import CompanyRelatedField
from apps.permissions.models import Role

from . import services
from .models import ApprovalAction, ApprovalChain, ApprovalRequest, ApprovalStep


class UserByEmailField(serializers.SlugRelatedField):
    """A member of the current company, referred to by email."""

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("slug_field", "email")
        super().__init__(**kwargs)

    def get_queryset(self) -> Any:
        from apps.accounts.models import User

        request = self.context.get("request")
        return User.objects.filter(memberships__company=getattr(request, "company", None),
                                   memberships__is_active=True)


class StepSerializer(serializers.ModelSerializer):
    role = CompanyRelatedField(Role, required=False, allow_null=True)
    user = UserByEmailField(required=False, allow_null=True)

    class Meta:
        model = ApprovalStep
        fields = ["order", "name", "approver_type", "role", "user", "min_amount", "max_amount"]

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        t = attrs.get("approver_type")
        if t == ApprovalStep.ApproverType.ROLE and not attrs.get("role"):
            raise serializers.ValidationError({"role": "A role step needs a role"})
        if t == ApprovalStep.ApproverType.USER and not attrs.get("user"):
            raise serializers.ValidationError({"user": "A person step needs a person"})
        return attrs


class ChainSerializer(serializers.ModelSerializer):
    steps = StepSerializer(many=True)

    class Meta:
        model = ApprovalChain
        fields = ["uuid", "request_type", "name", "effective_from", "is_active", "steps",
                  "created_at"]
        read_only_fields = ["uuid", "created_at"]

    def validate_steps(self, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not steps:
            raise serializers.ValidationError("A chain needs at least one step")
        orders = [s["order"] for s in steps]
        if len(set(orders)) != len(orders):
            raise serializers.ValidationError("Step orders must be unique")
        return steps

    @transaction.atomic
    def create(self, validated: dict[str, Any]) -> ApprovalChain:
        steps = validated.pop("steps")
        chain = ApprovalChain.objects.create(**validated)
        for s in steps:
            ApprovalStep.objects.create(chain=chain, **s)
        return chain

    @transaction.atomic
    def update(self, chain: ApprovalChain, validated: dict[str, Any]) -> ApprovalChain:
        steps = validated.pop("steps", None)
        for k, v in validated.items():
            setattr(chain, k, v)
        chain.save()
        if steps is not None:
            if chain.requests.filter(status=ApprovalRequest.Status.PENDING).exists():
                raise serializers.ValidationError(
                    {"steps": "Requests are pending on this chain; create a new chain with "
                              "a later effective date instead"})
            chain.steps.all().delete()
            for s in steps:
                ApprovalStep.objects.create(chain=chain, **s)
        return chain


class ChainViewSet(CompanyViewSet):
    serializer_class = ChainSerializer
    permission_map = {a: "approvals.manage_chains" for a in
                      ("list", "retrieve", "create", "partial_update", "destroy")}
    filterset_fields = ["request_type", "is_active"]

    def get_queryset(self) -> Any:
        return ApprovalChain.objects.prefetch_related("steps")

    def perform_create(self, serializer: Any) -> None:
        chain = serializer.save()
        log_action("approval_chain.created", actor=actor(self.request), target=chain)

    def perform_destroy(self, instance: ApprovalChain) -> None:
        if instance.requests.exists():
            instance.is_active = False
            instance.save(update_fields=["is_active", "updated_at"])
        else:
            instance.delete()


class ActionSerializer(serializers.ModelSerializer):
    actor = serializers.EmailField(source="actor.email", default=None, read_only=True)

    class Meta:
        model = ApprovalAction
        fields = ["step_order", "action", "actor", "note", "created_at"]


class RequestSerializer(serializers.ModelSerializer):
    actions = ActionSerializer(many=True, read_only=True)
    requested_by = serializers.EmailField(source="requested_by.email", default=None,
                                          read_only=True)

    class Meta:
        model = ApprovalRequest
        fields = ["uuid", "request_type", "title", "amount", "status", "current_step",
                  "step_orders", "requested_by", "decided_at", "actions", "created_at"]


class DecisionSerializer(serializers.Serializer):
    note = serializers.CharField(required=False, allow_blank=True, default="")


class RequestViewSet(CompanyGenericViewSet):
    """``?view=waiting`` lists what you can approve now; ``?view=mine`` what you asked for."""

    serializer_class = RequestSerializer
    # any member; eligibility and ownership are checked by the approval service
    permission_map = {"list": None, "retrieve": None, "approve": None, "reject": None,
                      "cancel": None}
    filterset_fields = ["status", "request_type"]

    def get_queryset(self) -> Any:
        qs = ApprovalRequest.objects.prefetch_related("actions__actor").select_related(
            "requested_by")
        if getattr(self, "swagger_fake_view", False):
            return qs.none()
        view = self.request.query_params.get("view")
        user = self.request.user
        from apps.permissions.services import has_company_perm

        if view == "waiting":
            return qs.filter(pk__in=[r.pk for r in services.waiting_for(user)])
        if view == "mine" or not has_company_perm(self.request.membership, "approvals.view"):
            waiting = [r.pk for r in services.waiting_for(user)]
            from django.db.models import Q

            return qs.filter(Q(requested_by=user) | Q(pk__in=waiting)
                             | Q(actions__actor=user)).distinct()
        return qs

    def _decide(self, request: Request, approve: bool) -> Response:
        s = DecisionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        obj = get_object_or_404(ApprovalRequest.objects.all(), uuid=self.kwargs["uuid"])
        result = services.decide(obj, by=actor(request), approve=approve,
                                 note=s.validated_data["note"])
        return Response(RequestSerializer(result).data)

    @action(detail=True, methods=["post"])
    def approve(self, request: Request, uuid: str | None = None) -> Response:
        return self._decide(request, True)

    @action(detail=True, methods=["post"])
    def reject(self, request: Request, uuid: str | None = None) -> Response:
        return self._decide(request, False)

    @action(detail=True, methods=["post"])
    def cancel(self, request: Request, uuid: str | None = None) -> Response:
        s = DecisionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        obj = get_object_or_404(ApprovalRequest.objects.all(), uuid=uuid)
        result = services.cancel(obj, by=actor(request), note=s.validated_data["note"])
        return Response(RequestSerializer(result).data)
