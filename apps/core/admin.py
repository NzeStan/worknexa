"""Platform admin: only platform-level models.

Company-owned records are deliberately not registered here: they are scoped to one company
at a time and are managed through the company API, never across companies in bulk.
"""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from apps.accounts.models import User
from apps.configuration.models import PlatformSettingValue, SettingTemplate, SettingTemplateValue
from apps.features.models import Plan
from apps.tenants.models import Company


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    ordering = ["email"]
    list_display = ["email", "first_name", "last_name", "is_staff", "is_active"]
    search_fields = ["email", "first_name", "last_name"]
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name", "phone")}),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups",
                                    "user_permissions")}),
        ("Dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = ((None, {"classes": ("wide",),
                             "fields": ("email", "password1", "password2")}),)


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "status", "plan", "created_at"]
    list_filter = ["status", "plan"]
    search_fields = ["name", "slug", "rc_number"]
    readonly_fields = ["uuid", "created_at", "updated_at"]


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "price_per_employee", "monthly_minimum", "max_employees",
                    "is_public"]


class TemplateValueInline(admin.TabularInline):
    model = SettingTemplateValue
    extra = 0


@admin.register(SettingTemplate)
class SettingTemplateAdmin(admin.ModelAdmin):
    list_display = ["code", "name"]
    inlines = [TemplateValueInline]


@admin.register(PlatformSettingValue)
class PlatformSettingValueAdmin(admin.ModelAdmin):
    list_display = ["key", "value", "effective_from", "note"]
    list_filter = ["key"]
