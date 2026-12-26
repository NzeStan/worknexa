"""Step 4: payroll. Three reference companies, each worked out by hand, must match to the kobo.

The starter structure is used (basic 50%, housing 25%, transport 15%, pension 8% / 10% of
basic + housing + transport, NSITF 1%, PAYE under the Nigeria Tax Act 2025 bands with rent
relief, cumulative method, no PAYE at or below the minimum wage).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from django.test import TestCase

from apps.approvals import services as approvals
from apps.approvals.models import ApprovalChain, ApprovalStep
from apps.configuration.services import set_value
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.employees.services import create_employee
from apps.features.services import set_feature
from apps.payroll import engine, services
from apps.payroll.models import (
    EmployeePay,
    FrozenRunError,
    PayComponent,
    PayComponentRule,
    PayrollInput,
    PayVariable,
)
from apps.permissions.models import Role
from apps.tenants import context
from tests.conftest import add_member, csv_upload

D = Decimal


def _setup(company, owner, *extra_features):
    with context.tenant_context(company):
        for key in ("payroll", "payroll.payslips", "payroll.remittance_files", *extra_features):
            set_feature(key, True)
        set_value("approvals.auto_approve_without_chain", True, by=owner)
        services.seed_starter_structure(by=owner)


def _person(number, amount, basis="monthly", hire=date(2025, 1, 6), values=None, **kw):
    emp = create_employee(employee_number=number, first_name=number, last_name="Test",
                          hire_date=hire, **kw)
    EmployeePay.objects.create(employee=emp, effective_from=hire, basis=basis,
                               amount=D(amount), values=values or {})
    return emp


def _run(owner, year, month, approve=True, **kw):
    run = services.create_run(year, month, by=owner, **kw)
    run = services.calculate(run, by=owner)
    if approve:
        services.submit(run, by=owner)
        run.refresh_from_db()
    return run


def _line(run, emp):
    return run.lines.get(employee=emp)


def _v(line, code):
    return D(line.values[code])


# --------------------------------------------------------------------------- company 1


def test_reference_company_monthly_staff_cumulative_paye_and_rent_relief(company_a):
    """Ada Foods: ₦500,000 a month. January and February 2026."""
    company, owner = company_a
    _setup(company, owner)
    with context.tenant_context(company):
        a = _person("A1", "500000")
        b = _person("A2", "500000", values={"annual_rent": "1200000"})
        jan = _run(owner, 2026, 1)
        assert jan.status == "approved"
        la = _line(jan, a)
        assert la.status == "ok", la.error
        assert (_v(la, "basic"), _v(la, "housing"), _v(la, "transport"),
                _v(la, "other_allowance")) == (D("250000.00"), D("125000.00"), D("75000.00"),
                                               D("50000.00"))
        assert la.gross == D("500000.00")
        assert _v(la, "pension") == D("36000.00")
        # taxable 464,000 x 12 = 5,568,000 -> 330,000 + 2,568,000 x 18% = 792,240 / 12
        assert _v(la, "paye") == D("66020.00")
        assert la.total_deductions == D("102020.00")
        assert la.net == D("397980.00")
        assert _v(la, "employer_pension") == D("45000.00") and _v(la, "nsitf") == D("5000.00")
        assert la.employer_cost == D("550000.00")
        # rent relief: min(20% of 1,200,000, 500,000) / 12 = 20,000 a month
        lb = _line(jan, b)
        assert _v(lb, "paye") == D("62420.00") and lb.net == D("401580.00")
        assert jan.totals["net"] == "799560.00"

        feb = _run(owner, 2026, 2)
        lf = _line(feb, a)
        assert lf.inputs["ytd_paye"] == "66020.00"
        assert _v(lf, "paye") == D("66020.00")  # cumulative method, same pay: same tax
        assert lf.payslip_number.endswith("-A1")


# --------------------------------------------------------------------------- company 2


def test_reference_company_daily_workers_from_attendance(company_a):
    """Bonny Site Services: daily rates, paid on attendance credit, February 2026."""
    company, owner = company_a
    _setup(company, owner, "attendance")
    from fingerprint_attendance import services as fpa
    from fingerprint_attendance.models import AttendanceDay

    from apps.attendance.models import AttendanceIdentity

    with context.tenant_context(company):
        a = _person("S1", "8000", basis="daily")
        b = _person("S2", "3000", basis="daily")
        weekdays = [d for d in engine._dates(date(2026, 2, 1), date(2026, 2, 28))
                    if d.weekday() < 5]
        assert len(weekdays) == 20
        for emp in (a, b):
            enrollee = fpa.create_enrollee(AttendanceIdentity.all_objects.get(employee=emp))
            for i, d in enumerate(weekdays):
                AttendanceDay.objects.create(
                    enrollee=enrollee, owner_key=enrollee.owner_key, work_date=d,
                    status="present", credit=D("0.5") if i in (3, 7) else D("1"),
                    overtime_minutes=360 if (emp == a and i == 0) else 0)
        run = _run(owner, 2026, 2, approve=False)
        la, lb = _line(run, a), _line(run, b)
        assert D(la.inputs["payable_days"]) == 19
        # 8,000 x 19 = 152,000; overtime 1,000/h x 1.5 x 6 h = 9,000
        assert _v(la, "earned_pay") == 152000
        assert _v(la, "overtime") == D("9000.00")
        assert la.gross == D("161000.00")
        assert _v(la, "pension") == D("10944.00")
        # taxable 150,056; Feb with nothing earlier: x 12 / 2 = 900,336 -> 15,050.40 x 2 / 12
        assert _v(la, "paye") == D("2508.40")
        assert la.net == D("147547.60")
        assert la.employer_cost == D("176290.00")
        # 3,000 x 19 = 57,000: at or below the minimum wage, no PAYE
        assert lb.gross == D("57000.00") and _v(lb, "paye") == D("0.00")
        assert lb.net == D("52896.00")
        assert any("not locked" in w["message"] for w in run.warnings)


# --------------------------------------------------------------------------- company 3


def test_reference_company_minimum_days_joiners_leave_bonus_and_group_rule(company_a):
    """Delta Logistics, March 2026 (22 working days): ₦220,000 a month, full pay from 20
    days, unpaid leave from the leave module, a mid-month joiner, a bonus, and a car
    allowance for one grade only."""
    company, owner = company_a
    _setup(company, owner, "leave")
    from apps.leave import services as leave
    from apps.leave.models import LeaveType
    from apps.organisation.models import Grade

    with context.tenant_context(company):
        set_value("payroll.min_days_for_full_pay", 20, by=owner,
                  effective_from=date(2026, 1, 1), allow_backdate=True)
        senior = Grade.objects.create(name="Senior", level=5)
        a = _person("D1", "220000")
        b = _person("D2", "220000")
        c = _person("D3", "220000", hire=date(2026, 3, 16), assignment={"grade": senior})
        car = PayComponent.objects.create(code="car_allowance", name="Car allowance",
                                          kind="earning", formula="0", order=55)
        PayComponentRule.objects.create(component=car, scope="group",
                                        scope_ref=f"grade:{senior.uuid}", formula="40000",
                                        effective_from=date(2026, 1, 1))
        leave.seed_starter_types(by=owner)
        unpaid = LeaveType.objects.get(code="unpaid")
        leave.request_leave(a, unpaid, date(2026, 3, 10), date(2026, 3, 11), by=owner,
                            on_behalf=True)
        leave.request_leave(b, unpaid, date(2026, 3, 10), date(2026, 3, 12), by=owner,
                            on_behalf=True)
        PayrollInput.objects.create(employee=a, period_start=date(2026, 3, 1),
                                    variable=PayVariable.objects.get(code="bonus"),
                                    amount=D("50000"))
        run = _run(owner, 2026, 3, approve=False)
        la, lb, lc = _line(run, a), _line(run, b), _line(run, c)
        assert D(la.inputs["unpaid_leave_days"]) == 2
        assert D(la.inputs["payable_days"]) == 20
        assert _v(la, "earned_pay") == 220000  # 20 days: the minimum for full pay
        assert la.gross == D("270000.00")  # + bonus
        assert _v(la, "pension") == D("15840.00")  # bonus is not pensionable
        # taxable 254,160 x 12 / 3 = 1,016,640 -> 32,496 x 3 / 12
        assert _v(la, "paye") == D("8124.00") and la.net == D("246036.00")
        # 19 days: below the minimum, so 220,000 - 3 x 10,000
        assert lb.gross == D("190000.00")
        # joiner: 12 of 22 days = 120,000, plus the senior grade's car allowance
        assert D(lc.inputs["expected_days"]) == 12
        assert lc.gross == D("160000.00")
        assert {i["code"] for i in la.items} >= {"basic", "bonus_pay"}
        assert "car_allowance" not in {i["code"] for i in la.items}


# --------------------------------------------------------------------------- lifecycle


def test_approval_chain_freezes_and_publishes_payslips(company_a, api):
    company, owner = company_a
    _setup(company, owner)
    finance, _ = add_member(company, "finance@example.com", ["Finance Approver"])
    staff, _ = add_member(company, "staff@example.com", ["Employee"])
    with context.tenant_context(company):
        set_value("approvals.auto_approve_without_chain", False, by=owner)
        chain = ApprovalChain.objects.create(request_type="payroll", name="Payroll")
        ApprovalStep.objects.create(chain=chain, order=1, approver_type="role",
                                    role=Role.objects.get(name="Finance Approver"))
        me = _person("P1", "300000", user=staff, email="staff@example.com")
        other = _person("P2", "300000")
        run = _run(owner, 2026, 4, approve=False)
        services.submit(run, by=owner)
        run.refresh_from_db()
        assert run.status == "submitted"
        with pytest.raises(NotAllowed):
            services.calculate(run, by=owner)
        with pytest.raises(FrozenRunError):
            run.lines.first().delete()
        req = approvals.waiting_for(finance)[0]
        with TestCase.captureOnCommitCallbacks(execute=True):
            approvals.decide(req, by=finance, approve=True)
        run.refresh_from_db()
        assert run.status == "approved"
        line = _line(run, me)
        line.net = D("1")
        with pytest.raises(FrozenRunError):
            line.save()
        from apps.notifications.models import Notification

        assert Notification.objects.filter(event="payslip_ready").count() == 2
        my_net, other_line = str(_line(run, me).net), _line(run, other).uuid

    c = api(staff, company)
    slips = c.get("/api/v1/payslips/").json()["results"]
    assert [s["employee"] for s in slips] == [str(me.uuid)]
    detail = c.get(f"/api/v1/payslips/{slips[0]['uuid']}/").json()
    assert detail["net"] == my_net
    pdf = c.get(f"/api/v1/payslips/{slips[0]['uuid']}/pdf/")
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    assert c.get(f"/api/v1/payslips/{other_line}/").status_code == 404
    assert c.get("/api/v1/payroll-runs/").status_code == 403

    o = api(owner, company)
    sched = o.get(f"/api/v1/payroll-runs/{run.uuid}/schedule.csv/?components=paye"
                  "&fields=state,custom:tax_id")
    assert sched.status_code == 200
    rows = sched.content.decode().splitlines()
    assert rows[0] == "employee_number,name,state,custom:tax_id,paye,total"
    assert rows[-1].startswith("TOTAL")
    r = o.post(f"/api/v1/payroll-runs/{run.uuid}/mark-paid/", {"reference": "GTB-0425"},
               format="json")
    assert r.json()["status"] == "paid"
    assert o.post(f"/api/v1/payroll-runs/{run.uuid}/cancel/").status_code == 409


def test_problems_are_shown_not_paid(company_a, api):
    company, owner = company_a
    _setup(company, owner, "attendance", "reports.ghost_workers")
    with context.tenant_context(company):
        ok = _person("E1", "200000")
        no_pay = create_employee(employee_number="E2", first_name="No", last_name="Pay",
                                 hire_date=date(2025, 1, 1))
        run = _run(owner, 2026, 5, approve=False)
        bad = _line(run, no_pay)
        assert bad.status == "error" and "No pay record" in bad.error
        assert {"employee": "E1", "message": "No bank account"} in run.warnings
        with pytest.raises(NotAllowed, match="need attention"):
            services.submit(run, by=owner)
        services.exclude_line(bad, by=owner, reason="Joined late, paid next month")
        services.submit(run, by=owner)
        run.refresh_from_db()
        assert run.status == "approved" and run.lines.get(employee=ok).net > 0
        # the same person cannot be paid twice for a month
        again = _run(owner, 2026, 5, approve=False, name="May top-up")
        assert "Already in another payroll" in _line(again, ok).error
        # a formula that loops is reported on the line, not crashed on
        PayComponent.objects.filter(code="other_allowance").update(
            formula="earned_pay - basic - housing - transport + gross * 0")
        june = _run(owner, 2026, 6, approve=False)
        assert "Circular" in _line(june, ok).error


def test_formulas_are_checked_when_saved(company_a, api):
    company, owner = company_a
    _setup(company, owner)
    c = api(owner, company)
    r = c.post("/api/v1/pay-components/", {"code": "meal", "name": "Meal", "kind": "earning",
                                           "formula": "daily_rate * lunches"}, format="json")
    assert r.status_code == 400 and "lunches" in r.content.decode()
    r = c.post("/api/v1/pay-components/", {"code": "basic", "name": "Dup", "kind": "earning",
                                           "formula": "1"}, format="json")
    assert r.status_code == 400
    r = c.post("/api/v1/pay-components/", {"code": "meal", "name": "Meal", "kind": "earning",
                                           "formula": "2000 * payable_days"}, format="json")
    assert r.status_code == 201, r.content
    names = {x["name"] for x in c.get("/api/v1/payroll/variables/").json()}
    assert {"payable_days", "paye_bands", "ytd_paye", "annual_rent", "meal"} <= names
    with context.tenant_context(company):
        with pytest.raises(InvalidInput):
            services.check_formula("basic +", own_code="x")


def test_templates_and_earned_to_date(company_a, api):
    company, owner = company_a
    _setup(company, owner, "payroll.earned_to_date")
    from apps.imports import services as imports

    with context.tenant_context(company):
        emp = create_employee(employee_number="T1", first_name="Tola", last_name="A",
                              hire_date=date(2025, 1, 1))
        batch = imports.preview("pay_records", csv_upload(
            "p.csv", "employee_number,effective_from,basis,amount,var_annual_rent\n"
                     "T1,2025-01-01,monthly,500000,1200000\nNOPE,2025-01-01,monthly,1,\n"),
            by=owner)
        assert len(batch.accepted) == 1
        imports.commit(batch, by=owner)
        assert EmployeePay.objects.get(employee=emp).values == {"annual_rent": "1200000"}
        batch = imports.preview("payroll_inputs", csv_upload(
            "i.csv", "employee_number,month,variable,amount\nT1,2026-01,bonus,10000\n"
                     "T1,2026-13,bonus,1\n"), by=owner)
        assert len(batch.accepted) == 1
        imports.commit(batch, by=owner)
        assert PayrollInput.objects.get(employee=emp).amount == D("10000")

    with context.tenant_context(company):
        # 15 January: 11 of 22 working days so far, half of 500,000, plus the 10,000 bonus
        so_far = engine.preview(emp, 2026, 1, as_of=date(2026, 1, 15))
    assert so_far["gross"] == "260000.00"
    r = api(owner, company).get(f"/api/v1/payroll/earned-to-date/?employee={emp.uuid}")
    assert r.status_code == 200, r.content
    assert r.json()["estimate"] is True and "gross" in r.json()


def test_payroll_switched_off(company_a, api):
    company, owner = company_a
    assert api(owner, company).get("/api/v1/payroll-runs/").status_code == 403
    from apps.core.exceptions import FeatureDisabled

    with context.tenant_context(company), pytest.raises(FeatureDisabled):
        services.create_run(2026, 1, by=owner)

