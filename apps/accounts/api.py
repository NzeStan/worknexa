from __future__ import annotations

from typing import Any

from django.contrib.auth.password_validation import validate_password
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from apps.core.api import CompanyGenericViewSet, actor
from apps.tenants import services as tenant_services

from . import services
from .models import Invitation, Membership


class RegisterSerializer(serializers.Serializer):
    company_name = serializers.CharField(max_length=200)
    owner_email = serializers.EmailField()
    owner_password = serializers.CharField(write_only=True, min_length=10)
    owner_first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    owner_last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    plan_code = serializers.SlugField(required=False, default="free")
    industry = serializers.CharField(max_length=100, required=False, allow_blank=True)
    phone = serializers.CharField(max_length=30, required=False, allow_blank=True)
    address = serializers.CharField(required=False, allow_blank=True)
    rc_number = serializers.CharField(max_length=50, required=False, allow_blank=True)

    def validate_owner_password(self, value: str) -> str:
        validate_password(value)
        return value


def _tokens(user: Any) -> dict[str, str]:
    refresh = RefreshToken.for_user(user)
    return {"refresh": str(refresh), "access": str(refresh.access_token)}


class RegisterView(APIView):
    """Public: create a company and its owner account."""

    serializer_class = RegisterSerializer

    permission_classes = [AllowAny]
    authentication_classes: list[Any] = []

    def post(self, request: Request) -> Response:
        s = RegisterSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        company, user = tenant_services.register_company(**s.validated_data)
        return Response({"company": {"uuid": str(company.uuid), "name": company.name,
                                     "slug": company.slug, "status": company.status,
                                     "plan": company.plan.code},
                         "user": {"email": user.email}, "tokens": _tokens(user)},
                        status=status.HTTP_201_CREATED)


class MeSerializer(serializers.Serializer):
    email = serializers.EmailField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    companies = serializers.ListField(child=serializers.DictField())


class MeView(APIView):
    serializer_class = MeSerializer
    permission_classes = [IsAuthenticated]

    def get(self, request: Request) -> Response:
        memberships = Membership.objects.select_related("company").filter(
            user=request.user, is_active=True)
        return Response({
            "email": request.user.email,
            "first_name": request.user.first_name,
            "last_name": request.user.last_name,
            "companies": [{"uuid": str(m.company.uuid), "name": m.company.name,
                           "slug": m.company.slug, "status": m.company.status,
                           "is_owner": m.is_owner} for m in memberships],
        })


class AcceptSerializer(serializers.Serializer):
    token = serializers.CharField()
    password = serializers.CharField(write_only=True, required=False, allow_blank=True)
    first_name = serializers.CharField(required=False, allow_blank=True)
    last_name = serializers.CharField(required=False, allow_blank=True)

    def validate_password(self, value: str) -> str:
        if value:
            validate_password(value)
        return value


class AcceptInvitationView(APIView):
    """Public or signed-in: accept an invitation by token."""

    serializer_class = AcceptSerializer

    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        s = AcceptSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        membership = services.accept(d["token"], password=d.get("password") or None,
                                     first_name=d.get("first_name", ""),
                                     last_name=d.get("last_name", ""), user=request.user)
        return Response({"company": {"uuid": str(membership.company.uuid),
                                     "name": membership.company.name},
                         "tokens": _tokens(membership.user)}, status=status.HTTP_201_CREATED)


class InvitationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Invitation
        fields = ["uuid", "email", "role_names", "expires_at", "accepted_at", "revoked_at",
                  "created_at"]
        read_only_fields = ["uuid", "expires_at", "accepted_at", "revoked_at", "created_at"]


class InvitationCreateSerializer(serializers.Serializer):
    email = serializers.EmailField()
    role_names = serializers.ListField(child=serializers.CharField(), allow_empty=False)
    accept_url = serializers.URLField(required=False, allow_blank=True)


class InvitationViewSet(CompanyGenericViewSet):
    serializer_class = InvitationSerializer
    permission_map = {"list": "members.invite", "retrieve": "members.invite",
                      "create": "members.invite", "revoke": "members.invite"}

    def get_queryset(self) -> Any:
        return Invitation.objects.all()

    def create(self, request: Request) -> Response:
        s = InvitationCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        inv = services.invite(s.validated_data["email"],
                              role_names=s.validated_data["role_names"], by=actor(request),
                              accept_url=s.validated_data.get("accept_url", ""))
        return Response(InvitationSerializer(inv).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"])
    def revoke(self, request: Request, uuid: str | None = None) -> Response:
        inv = self.get_object()
        if inv.accepted_at is None and inv.revoked_at is None:
            inv.revoked_at = timezone.now()
            inv.save(update_fields=["revoked_at", "updated_at"])
        return Response(InvitationSerializer(inv).data)
