from __future__ import annotations

from typing import Any

from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from apps.accounts.models import User
from apps.core.api import CompanyAPIView, CompanyGenericViewSet, CompanyViewSet, actor
from apps.core.serializers import CompanyRelatedField
from apps.employees.models import Employee
from apps.permissions.models import Role

from . import services
from .models import Grievance, GrievanceCategory, GrievanceMessage

FEATURE = "portal.grievances"


# --------------------------------------------------------------------------- categories


class GrievanceCategorySerializer(serializers.ModelSerializer):
    handler_roles = serializers.SlugRelatedField(slug_field="uuid", many=True, required=False,
                                                 queryset=Role.all_objects.none())
    handler_users = serializers.SlugRelatedField(slug_field="email", many=True, required=False,
                                                 queryset=User.objects.none())

    class Meta:
        model = GrievanceCategory
        fields = ["uuid", "name", "description", "handler_roles", "handler_users", "is_active",
                  "order"]
        read_only_fields = ["uuid"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        from apps.tenants import context

        if context.current_company_id():
            self.fields["handler_roles"].child_relation.queryset = Role.objects.all()
            self.fields["handler_users"].child_relation.queryset = User.objects.filter(
                memberships__company_id=context.current_company_id(),
                memberships__is_active=True)


class CategoryViewSet(CompanyViewSet):
    """Grievance categories and who handles each. A category with no handler roles or users is
    handled by everyone with ``grievances.handle``. Everyone can list active categories."""

    serializer_class = GrievanceCategorySerializer
    feature_required = FEATURE
    permission_map = {"list": None, "retrieve": None, "create": "grievances.manage",
                      "partial_update": "grievances.manage", "destroy": "grievances.manage",
                      "seed": "grievances.manage"}

    def get_queryset(self) -> Any:
        qs = GrievanceCategory.objects.prefetch_related("handler_roles", "handler_users")
        from apps.permissions import services as perms

        if getattr(self, "swagger_fake_view", False):
            return qs.none()
        if not perms.has_perm(self.request.membership, "grievances.manage"):
            return qs.filter(is_active=True)
        return qs

    def perform_destroy(self, instance: GrievanceCategory) -> None:
        if instance.grievances.exists():
            instance.is_active = False
            instance.save(update_fields=["is_active", "updated_at"])
        else:
            instance.delete()

    def list(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        from apps.permissions import services as perms

        if perms.has_perm(request.membership, "grievances.manage"):
            return super().list(request, *args, **kwargs)
        # people raising a grievance see names only, not who handles them
        return Response([{"uuid": str(c.uuid), "name": c.name, "description": c.description}
                         for c in self.get_queryset()])

    @action(detail=False, methods=["post"])
    def seed(self, request: Request) -> Response:
        return Response({"created": services.seed_categories(by=actor(request))},
                        status=status.HTTP_201_CREATED)


# --------------------------------------------------------------------------- reporters


class MessageSerializer(serializers.ModelSerializer):
    author = serializers.SerializerMethodField()

    class Meta:
        model = GrievanceMessage
        fields = ["uuid", "author", "from_reporter", "internal", "body", "created_at"]
        read_only_fields = fields

    def get_author(self, m: GrievanceMessage) -> str:
        if m.from_reporter:
            return "You" if self.context.get("reporter_view") else (
                "Anonymous" if m.grievance.anonymous else m.author.email if m.author else "")
        return "HR" if self.context.get("reporter_view") else (
            m.author.email if m.author else "")


def reporter_view(g: Grievance) -> dict[str, Any]:
    return {"uuid": str(g.uuid), "case_number": g.case_number, "category": g.category.name,
            "subject": g.subject, "description": g.description, "anonymous": g.anonymous,
            "status": g.status, "created_at": g.created_at, "due_on": g.due_on,
            "resolution": g.resolution or None,
            "messages": MessageSerializer(services.reporter_messages(g), many=True,
                                          context={"reporter_view": True}).data}


class RaiseSerializer(serializers.Serializer):
    category = CompanyRelatedField(GrievanceCategory, help_text="Category uuid")
    subject = serializers.CharField(max_length=200)
    description = serializers.CharField(max_length=10000)
    anonymous = serializers.BooleanField(default=False)
    about_employee = CompanyRelatedField(Employee, required=False, allow_null=True,
                                         help_text="Employee uuid, if it is about someone")


class ReplySerializer(serializers.Serializer):
    body = serializers.CharField(max_length=10000)


class KeySerializer(serializers.Serializer):
    case_number = serializers.CharField(max_length=20)
    access_key = serializers.CharField(max_length=100)
    body = serializers.CharField(max_length=10000, required=False)
    action = serializers.ChoiceField(choices=["view", "reply", "withdraw", "confirm"],
                                     default="view")


class MyGrievancesViewSet(CompanyGenericViewSet):
    """Raise a grievance (``POST``), and follow the ones you raised under your name.
    An anonymous grievance returns a case number and an access key, shown once: keep both
    and follow it at ``/grievances/anonymous/``."""

    serializer_class = RaiseSerializer
    feature_required = FEATURE
    scoped_writes = True  # an Employee (own scope) may raise their own grievance
    permission_map = {"list": None, "retrieve": None, "create": "grievances.submit",
                      "reply": None, "withdraw": None, "confirm": None}

    def get_queryset(self) -> Any:
        if getattr(self, "swagger_fake_view", False):
            return Grievance.objects.none()
        return services.for_reporter(self.request.user).select_related("category")

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def create(self, request: Request) -> Response:
        s = RaiseSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        g, key = services.raise_grievance(by=actor(request), category=d["category"],
                                          subject=d["subject"], description=d["description"],
                                          anonymous=d["anonymous"],
                                          about_employee=d.get("about_employee"))
        body = reporter_view(g)
        if key:
            body["access_key"] = key
            body["notice"] = ("Keep the case number and access key. Nobody, including "
                              "WorkNexa, can recover the key, and your name is not stored.")
        return Response(body, status=status.HTTP_201_CREATED)

    @extend_schema(responses=OpenApiTypes.OBJECT, operation_id="grievances_mine_list")
    def list(self, request: Request) -> Response:
        return Response([{"uuid": str(g.uuid), "case_number": g.case_number,
                          "category": g.category.name, "subject": g.subject,
                          "status": g.status, "created_at": g.created_at}
                         for g in self.get_queryset()])

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def retrieve(self, request: Request, uuid: str | None = None) -> Response:
        return Response(reporter_view(self.get_object()))

    @extend_schema(request=ReplySerializer, responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["post"], serializer_class=ReplySerializer)
    def reply(self, request: Request, uuid: str | None = None) -> Response:
        s = ReplySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        g = self.get_object()
        services.reporter_reply(g, s.validated_data["body"], by=actor(request))
        return Response(reporter_view(g))

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["post"])
    def withdraw(self, request: Request, uuid: str | None = None) -> Response:
        return Response(reporter_view(services.withdraw(self.get_object(), by=actor(request))))

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["post"])
    def confirm(self, request: Request, uuid: str | None = None) -> Response:
        """Agree the grievance is resolved, which closes it. Reply instead to reopen it."""
        return Response(reporter_view(services.confirm_resolved(self.get_object(),
                                                                by=actor(request))))


class AnonymousView(CompanyAPIView):
    """Follow an anonymous grievance with its case number and access key:
    ``{"case_number", "access_key", "action": "view" | "reply" | "withdraw" | "confirm",
    "body"}``."""

    serializer_class = KeySerializer
    feature_required = FEATURE
    permission_map = {"post": None}

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def post(self, request: Request) -> Response:
        s = KeySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        g = services.by_access_key(d["case_number"], d["access_key"])
        if d["action"] == "reply":
            services.reporter_reply(g, d.get("body", ""), by=None)
        elif d["action"] == "withdraw":
            services.withdraw(g, by=None)
        elif d["action"] == "confirm":
            services.confirm_resolved(g, by=None)
        g.refresh_from_db()
        return Response(reporter_view(g))


# --------------------------------------------------------------------------- handlers


class CaseSerializer(serializers.ModelSerializer):
    category = serializers.CharField(source="category.name", read_only=True)
    reporter = serializers.SerializerMethodField()
    about = serializers.SerializerMethodField()
    assigned_to = serializers.EmailField(source="assigned_to.email", default=None,
                                         read_only=True)
    overdue = serializers.SerializerMethodField()

    class Meta:
        model = Grievance
        fields = ["uuid", "case_number", "category", "subject", "description", "anonymous",
                  "reporter", "about", "status", "priority", "assigned_to", "due_on",
                  "overdue", "resolution", "resolved_at", "created_at"]
        read_only_fields = fields

    def get_reporter(self, g: Grievance) -> str:
        if g.anonymous:
            return "Anonymous"
        emp = Employee.objects.filter(user=g.reporter).first() if g.reporter else None
        return emp.full_name if emp else (g.reporter.email if g.reporter else "")

    def get_about(self, g: Grievance) -> str | None:
        return g.about_employee.full_name if g.about_employee else None

    def get_overdue(self, g: Grievance) -> bool:
        return g.status in Grievance.ACTIVE and g.due_on < timezone.localdate()


class HandlerReplySerializer(serializers.Serializer):
    body = serializers.CharField(max_length=10000)
    internal = serializers.BooleanField(default=False)


class CaseUpdateSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=["open", "in_review", "resolved", "closed"],
                                     required=False)
    priority = serializers.ChoiceField(choices=Grievance.Priority.choices, required=False)
    assigned_to = serializers.EmailField(required=False, allow_null=True)
    resolution = serializers.CharField(required=False, allow_blank=True, max_length=10000)


class CaseViewSet(CompanyGenericViewSet):
    """Grievances you handle: by category, and never one about yourself. ``?status=``,
    ``?overdue=true``."""

    serializer_class = CaseSerializer
    feature_required = FEATURE
    permission_map = {"list": "grievances.handle", "retrieve": "grievances.handle",
                      "reply": "grievances.handle", "update_case": "grievances.handle"}

    def get_queryset(self) -> Any:
        if getattr(self, "swagger_fake_view", False):
            return Grievance.objects.none()
        qs = services.handled_by(self.request.membership).select_related(
            "category", "assigned_to", "about_employee", "reporter")
        if self.request.query_params.get("status"):
            qs = qs.filter(status=self.request.query_params["status"])
        if self.request.query_params.get("overdue") == "true":
            qs = qs.filter(status__in=Grievance.ACTIVE, due_on__lt=timezone.localdate())
        return qs

    def retrieve(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        g = self.get_object()
        data = CaseSerializer(g).data
        data["messages"] = MessageSerializer(g.messages.select_related("author", "grievance"),
                                             many=True).data
        return Response(data)

    @action(detail=True, methods=["post"], serializer_class=HandlerReplySerializer)
    def reply(self, request: Request, uuid: str | None = None) -> Response:
        s = HandlerReplySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        g = self.get_object()
        services.handler_reply(g, s.validated_data["body"], by=actor(request),
                               membership=request.membership,
                               internal=s.validated_data["internal"])
        return self.retrieve(request)

    @action(detail=True, methods=["post"], url_path="update", serializer_class=CaseUpdateSerializer)
    def update_case(self, request: Request, uuid: str | None = None) -> Response:
        s = CaseUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        assigned: Any = "unset"
        if "assigned_to" in d:
            assigned = None if d["assigned_to"] is None else User.objects.filter(
                email__iexact=d["assigned_to"]).first()
            if d["assigned_to"] is not None and assigned is None:
                from apps.core.exceptions import InvalidInput

                raise InvalidInput("No such user", code="unknown_user")
        services.update_case(self.get_object(), by=actor(request), membership=request.membership,
                             status=d.get("status"), priority=d.get("priority"),
                             assigned_to=assigned, resolution=d.get("resolution"))
        return self.retrieve(request)
