"""Nothing but core is compulsory: each company switches features on and off, within its plan."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.core.exceptions import FeatureDisabled, InvalidInput, NotAllowed
from apps.features import services as f
from apps.tenants import context
from apps.tenants.services import change_plan


def test_defaults_core_always_on_channels_opt_in(company_a):
    company = company_a[0]
    with context.tenant_context(company):
        assert f.is_enabled("core.employees")
        assert f.is_enabled("notifications.email")       # plan default, can be switched off
        assert not f.is_enabled("notifications.sms")     # opt-in
        assert not f.is_enabled("notifications.whatsapp")
        assert not f.is_enabled("attendance")


def test_company_switches_channels_freely(company_a):
    company, owner = company_a
    with context.tenant_context(company):
        f.set_feature("notifications.whatsapp", True, by=owner)
        assert f.is_enabled("notifications.whatsapp")
        f.set_feature("notifications.email", False, by=owner)
        assert not f.is_enabled("notifications.email")


def test_core_cannot_be_switched_off(company_a):
    with context.tenant_context(company_a[0]), pytest.raises(NotAllowed):
        f.set_feature("core.employees", False)


def test_plan_limits_what_can_be_switched_on(make_company):
    company, owner = make_company("Small Co", plan="free")
    with context.tenant_context(company):
        with pytest.raises(FeatureDisabled):
            f.set_feature("notifications.whatsapp", True, by=owner)
        f.set_feature("payroll", True, by=owner)  # in the free plan
        assert f.is_enabled("payroll")
    change_plan(company, "pro", by=owner)
    with context.tenant_context(company):
        f.set_feature("notifications.whatsapp", True, by=owner)
        assert f.is_enabled("notifications.whatsapp")
    change_plan(company, "free", by=owner)
    with context.tenant_context(company):
        assert not f.is_enabled("notifications.whatsapp")  # plan no longer allows it
    change_plan(company, "pro", by=owner)
    with context.tenant_context(company):
        assert f.is_enabled("notifications.whatsapp")      # the company's choice was kept


def test_dependencies(company_a):
    company, owner = company_a
    with context.tenant_context(company):
        with pytest.raises(NotAllowed, match="attendance"):
            f.set_feature("attendance.fingerprint", True)
        f.set_feature("attendance", True)
        f.set_feature("attendance.fingerprint", True)
        with pytest.raises(NotAllowed, match="attendance.fingerprint"):
            f.set_feature("attendance", False)


def test_scheduled_change_and_no_backdating(company_a):
    company = company_a[0]
    today = timezone.localdate()
    with context.tenant_context(company):
        f.set_feature("leave", True, effective_from=today + timedelta(days=10))
        assert not f.is_enabled("leave")
        assert f.is_enabled("leave", on=today + timedelta(days=10))
        with pytest.raises(InvalidInput):
            f.set_feature("leave", True, effective_from=today - timedelta(days=1))


def test_feature_api(company_a, api):
    company, owner = company_a
    c = api(owner, company)
    states = {s["key"]: s for s in c.get("/api/v1/features/").json()}
    assert states["core.employees"]["core"] is True
    assert states["notifications.sms"]["enabled"] is False
    r = c.put("/api/v1/features/notifications.sms/", {"enabled": True,
                                                      "config": {"sender": "ALPHA"}},
              format="json")
    assert r.status_code == 200, r.content
    assert r.json()["enabled"] is True and r.json()["config"] == {"sender": "ALPHA"}
    r = c.put("/api/v1/features/core.employees/", {"enabled": False}, format="json")
    assert r.status_code == 409


def test_plans_are_public(client, db):
    r = client.get("/api/v1/plans/")
    assert r.status_code == 200
    assert {p["code"] for p in r.json()} >= {"free", "basic", "pro"}


def test_unknown_feature_is_404(company_a, api):
    company, owner = company_a
    assert api(owner, company).get("/api/v1/features/made.up/").status_code == 404
