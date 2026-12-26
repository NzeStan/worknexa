"""Layered, dated, per-company settings: the core of WorkNexa's flexibility."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.configuration import services as s
from apps.configuration.models import PlatformSettingValue, SettingTemplate, SettingTemplateValue
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.employees.services import create_employee
from apps.employees.services import setting as employee_setting
from apps.tenants import context

TODAY = timezone.localdate()


def test_layers_most_specific_wins(company_a):
    company, owner = company_a
    key = "company.working_days"
    weekdays = ["mon", "tue", "wed", "thu", "fri"]
    with context.tenant_context(company):
        assert s.resolve_detail(key).layer == "default"
        assert s.resolve(key) == weekdays

        PlatformSettingValue.objects.create(key=key, value=["mon", "tue"], effective_from=TODAY)
        assert s.resolve_detail(key).layer == "platform"

        template = SettingTemplate.objects.create(code="construction", name="Construction")
        SettingTemplateValue.objects.create(template=template, key=key,
                                            value=[*weekdays, "sat"], effective_from=TODAY)
        company.setting_template = template
        company.save()
        assert s.resolve(key, company=company) == [*weekdays, "sat"]

        s.set_value(key, weekdays, by=owner)
        assert s.resolve(key) == weekdays

        site = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
        s.set_value(key, site, scope="group", scope_ref="pay_group:daily-site", by=owner)
        assert s.resolve(key, groups=["pay_group:daily-site"]) == site
        assert s.resolve(key, groups=["pay_group:monthly"]) == weekdays

        emp = create_employee(first_name="Ada", last_name="Obi",
                              assignment={"pay_group": "daily-site"})
        assert employee_setting(key, emp) == site
        s.set_value(key, ["sat", "sun"], scope="employee", scope_ref=str(emp.uuid))
        assert employee_setting(key, emp) == ["sat", "sun"]


def test_dated_versions_never_rewrite_history(company_a):
    company, owner = company_a
    later = TODAY + timedelta(days=30)
    with context.tenant_context(company):
        s.set_value("payroll.fixed_divisor", 22, by=owner)
        s.set_value("payroll.fixed_divisor", 26, effective_from=later, by=owner)
        assert s.resolve("payroll.fixed_divisor") == 22
        assert s.resolve("payroll.fixed_divisor", on=later) == 26
        # a future version can be changed or removed until it starts
        s.set_value("payroll.fixed_divisor", 25, effective_from=later, by=owner)
        assert s.resolve("payroll.fixed_divisor", on=later) == 25
        s.clear_value("payroll.fixed_divisor", effective_from=later)
        assert s.resolve("payroll.fixed_divisor", on=later) == 22
        with pytest.raises(InvalidInput, match="backdated"):
            s.set_value("payroll.fixed_divisor", 20, effective_from=TODAY - timedelta(days=1))
        s.set_value("payroll.fixed_divisor", 20, effective_from=TODAY - timedelta(days=40),
                    allow_backdate=True)
        with pytest.raises(NotAllowed):
            s.set_value("payroll.fixed_divisor", 21, effective_from=TODAY - timedelta(days=40),
                        allow_backdate=True)


def test_validation(company_a):
    with context.tenant_context(company_a[0]):
        with pytest.raises(InvalidInput):
            s.set_value("payroll.pay_day", 0)
        with pytest.raises(InvalidInput):
            s.set_value("payroll.pay_day", "ten")
        with pytest.raises(InvalidInput):
            s.set_value("company.working_days", ["monday"])
        with pytest.raises(InvalidInput):
            s.set_value("payroll.divisor_basis", "lunar")
        with pytest.raises(InvalidInput, match="cannot be set per employee"):
            s.set_value("payroll.require_locked_attendance", True, scope="employee", scope_ref="x")
        with pytest.raises(InvalidInput, match="Unknown setting"):
            s.set_value("made.up", 1)
        s.set_value("payroll.min_days_for_full_pay", None)
        assert s.resolve("payroll.min_days_for_full_pay") is None


def test_settings_api(company_a, api):
    company, owner = company_a
    c = api(owner, company)
    items = {i["key"]: i for i in c.get("/api/v1/settings/").json()}
    assert items["payroll.pay_day"]["source"] == "default"
    r = c.put("/api/v1/settings/payroll.pay_day/", {"value": 28}, format="json")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["value"] == 28 and body["source"] == "company"
    assert len(body["versions"]) == 1
    r = c.put("/api/v1/settings/payroll.pay_day/", {"value": 40}, format="json")
    assert r.status_code == 400
    r = c.put("/api/v1/settings/notifications.channels.payslip_ready/",
              {"value": ["sms", "whatsapp"]}, format="json")
    assert r.status_code == 200 and r.json()["value"] == ["sms", "whatsapp"]


def test_unknown_setting_is_404(company_a, api):
    company, owner = company_a
    assert api(owner, company).get("/api/v1/settings/made.up/").status_code == 404


def test_formula_test_endpoint(company_a, api):
    company, owner = company_a
    c = api(owner, company)
    r = c.post("/api/v1/formulas/test/", {"formulas": {"housing": "basic * 0.2",
                                                       "gross": "basic + housing"},
                                          "inputs": {"basic": 300000}}, format="json")
    assert r.status_code == 200, r.content
    assert r.json()["values"]["gross"] == "360000.0"
    r = c.post("/api/v1/formulas/test/", {"formulas": {"x": "basic *"}, "inputs": {"basic": 1}},
               format="json")
    assert r.status_code == 400 and r.json()["ok"] is False
