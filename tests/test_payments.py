"""Step 5: paying an approved payroll by bank file or the company's own Monnify account."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
from datetime import date
from decimal import Decimal

import pytest
from django.test import Client, TestCase, override_settings
from openpyxl import load_workbook

from apps.approvals import services as approvals
from apps.approvals.models import ApprovalChain, ApprovalStep
from apps.configuration.services import set_value
from apps.core.exceptions import FeatureDisabled, NotAllowed
from apps.employees.models import BankAccount
from apps.employees.services import create_employee
from apps.features.services import set_feature
from apps.payments import monnify, services
from apps.payments.models import ProviderAccount
from apps.payroll import services as payroll
from apps.payroll.models import EmployeePay
from apps.permissions.models import Role
from apps.tenants import context
from tests.conftest import add_member, csv_upload

D = Decimal
SECRET = "test-secret-key"


def _approved_payroll(company, owner, *extra):
    """Three people on ₦300,000 (net 241,580 each by the starter structure); two have bank
    accounts. Returns the approved run and the employees."""
    with context.tenant_context(company):
        for key in ("payroll", *extra):
            set_feature(key, True)
        set_value("approvals.auto_approve_without_chain", True, by=owner)
        payroll.seed_starter_structure(by=owner)
        people = []
        for n, acct in (("P1", "0123456789"), ("P2", "0987654321"), ("P3", None)):
            emp = create_employee(employee_number=n, first_name=f"Ada{n}", last_name="Obi",
                                  hire_date=date(2025, 1, 6))
            EmployeePay.objects.create(employee=emp, effective_from=emp.hire_date,
                                       basis="monthly", amount=D("300000"))
            if acct:
                BankAccount.objects.create(employee=emp, bank_code="058", bank_name="GTBank",
                                           account_number=acct, account_name=f"Ada{n} Obi")
            people.append(emp)
        run = payroll.create_run(2026, 1, by=owner)
        payroll.calculate(run, by=owner)
        payroll.submit(run, by=owner)
        run.refresh_from_db()
        assert run.status == "approved"
    return run, people


def test_bank_file_flow_with_results_and_retry(company_a):
    company, owner = company_a
    run, (p1, p2, p3) = _approved_payroll(company, owner, "payments.bank_file")
    with context.tenant_context(company):
        net = run.lines.get(employee=p1).net
        batch = services.prepare_batch(run, "bank_file", by=owner)
        assert batch.count == 2 and batch.total == net * 2
        assert batch.warnings == [{"employee": "P3", "message": "No bank account; not included"}]
        with pytest.raises(NotAllowed, match="open payment batch"):
            services.prepare_batch(run, "bank_file", by=owner)

        content, name, mime = services.bank_file(batch, by=owner)
        rows = list(csv.reader(io.StringIO(content.decode())))
        assert rows[0] == ["Beneficiary Name", "Account Number", "Bank Code", "Bank Name",
                           "Amount", "Narration", "Reference"]
        assert rows[1][:5] == ["AdaP1 Obi", "0123456789", "058", "GTBank", f"{net:.2f}"]
        assert rows[1][5] == "Salary Jan 2026"
        batch.refresh_from_db()
        assert batch.status == "sent" and batch.downloads == 1

        items = list(batch.items.order_by("reference"))
        from apps.imports import services as imports

        imp = imports.preview("payment_results", csv_upload(
            "r.csv", "reference,status,reason\n"
                     f"{items[0].reference},paid,\n{items[1].reference},failed,Invalid account\n"
                     "NOPE-1,paid,\n"), by=owner)
        assert len(imp.accepted) == 2 and len(imp.rejected) == 1
        imports.commit(imp, by=owner)
        batch.refresh_from_db()
        assert batch.status == "partly_failed"
        run.refresh_from_db()
        assert run.status == "approved"  # not everyone is paid

        # fix P2's account, add P3's, and pay the rest in a second batch
        BankAccount.objects.filter(employee=p2).update(is_primary=False)
        BankAccount.objects.create(employee=p2, bank_code="044", bank_name="Access",
                                   account_number="1111111111", account_name="AdaP2 Obi")
        BankAccount.objects.create(employee=p3, bank_code="033", bank_name="UBA",
                                   account_number="2222222222", account_name="AdaP3 Obi")
        retry = services.prepare_batch(run, "bank_file", by=owner)
        assert {i.employee_id for i in retry.items.all()} == {p2.pk, p3.pk}
        assert retry.items.get(employee=p2).bank_code == "044"
        services.bank_file(retry, by=owner)
        services.mark_all_paid(retry, by=owner, note="GTB upload 4471")
        retry.refresh_from_db()
        run.refresh_from_db()
        assert retry.status == "completed"
        assert run.status == "paid" and batch.reference in run.note
        assert services.summary(run)["unpaid"] == 0


def test_company_bank_layout_in_excel(company_a, api):
    company, owner = company_a
    run, _ = _approved_payroll(company, owner, "payments.bank_file")
    c = api(owner, company)
    r = c.post("/api/v1/bank-file-formats/", {
        "name": "Our bank", "file_type": "xlsx", "amount_format": "kobo", "is_default": True,
        "columns": [{"header": "ACCOUNT", "field": "account_number"},
                    {"header": "AMOUNT", "field": "amount"},
                    {"header": "CURRENCY", "value": "NGN"}]}, format="json")
    assert r.status_code == 201, r.content
    bad = c.post("/api/v1/bank-file-formats/", {"name": "x", "columns": [
        {"header": "A", "field": "bvn"}]}, format="json")
    assert bad.status_code == 400
    r = c.post("/api/v1/payment-batches/", {"run": str(run.uuid), "method": "bank_file"},
               format="json")
    assert r.status_code == 201, r.content
    f = c.get(f"/api/v1/payment-batches/{r.json()['uuid']}/file/")
    assert f.status_code == 200
    ws = load_workbook(io.BytesIO(f.content)).active
    values = [[cell.value for cell in row] for row in ws.iter_rows()]
    assert values[0] == ["ACCOUNT", "AMOUNT", "CURRENCY"]
    assert values[1][0] == "0123456789"  # leading zero kept
    with context.tenant_context(company):
        net = run.lines.first().net
    assert values[1][1] == str(int(net * 100)) and values[1][2] == "NGN"


def test_bank_file_needs_an_approved_payroll_and_its_feature(company_a):
    company, owner = company_a
    run, _ = _approved_payroll(company, owner)
    with context.tenant_context(company):
        with pytest.raises(FeatureDisabled):
            services.prepare_batch(run, "bank_file", by=owner)
        set_feature("payments.bank_file", True)
        draft = payroll.create_run(2026, 2, by=owner)
        with pytest.raises(NotAllowed, match="approved"):
            services.prepare_batch(draft, "bank_file", by=owner)
        batch = services.prepare_batch(run, "bank_file", by=owner)
        services.bank_file(batch, by=owner)
        services.cancel_batch(batch, by=owner, note="Bank rejected the file")
        assert set(batch.items.values_list("status", flat=True)) == {"cancelled"}
        assert services.prepare_batch(run, "bank_file", by=owner).count == 2


def test_monnify_is_off_until_the_operator_turns_it_on(company_a, api):
    company, owner = company_a
    with context.tenant_context(company):
        set_feature("payroll", True)
        with pytest.raises(FeatureDisabled, match="not available yet"):
            set_feature("payments.monnify", True)
        with pytest.raises(FeatureDisabled):
            set_feature("payments.opay", True)
    feats = {f["key"]: f for f in api(owner, company).get("/api/v1/features/").json()}
    assert feats["payments.monnify"]["available"] is False
    assert feats["payments.bank_file"]["available"] is True


class FakeMonnify:
    """Answers like Monnify's documented disbursement API and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.batch_status = "PENDING_AUTHORIZATION"
        self.transactions: list[dict] = []
        self.names: dict[str, str] = {}
        self.fail_login = False

    def __call__(self, method, url, headers, body):
        path = url.split(".com", 1)[1].split("?")[0]
        data = json.loads(body) if body else {}
        self.calls.append((method, path, data))

        def ok(payload):
            return 200, json.dumps({"requestSuccessful": True, "responseMessage": "success",
                                    "responseCode": "0", "responseBody": payload}).encode()
        if path == monnify.LOGIN:
            if self.fail_login:
                return 401, json.dumps({"requestSuccessful": False,
                                        "responseMessage": "Invalid credentials"}).encode()
            return ok({"accessToken": "tok", "expiresIn": 3600})
        assert headers["Authorization"] == "Bearer tok"
        if path == monnify.BULK_TRANSFER:
            return ok({"batchReference": data["batchReference"],
                       "batchStatus": self.batch_status,
                       "totalAmount": sum(t["amount"] for t in data["transactionList"])})
        if path == monnify.BULK_AUTHORIZE:
            return ok({"batchReference": data["reference"], "batchStatus": "AWAITING_PROCESSING"})
        if path.endswith("/transactions"):
            return ok({"content": self.transactions, "last": True})
        if path == monnify.VALIDATE_ACCOUNT:
            number = url.split("accountNumber=")[1].split("&")[0]
            return ok({"accountNumber": number, "accountName": self.names.get(number, "")})
        raise AssertionError(f"unexpected call {method} {path}")


@pytest.fixture
def fake(monkeypatch):
    f = FakeMonnify()
    monkeypatch.setattr(monnify.MonnifyClient, "transport", staticmethod(f))
    return f


def _sign(body: bytes) -> str:
    return hmac.new(SECRET.encode(), body, hashlib.sha512).hexdigest()


@override_settings(WORKNEXA_MONNIFY_ENABLED=True)
def test_monnify_payout_with_approval_otp_webhooks_and_status_checks(company_a, api, fake):
    company, owner = company_a
    run, (p1, p2, _) = _approved_payroll(company, owner, "payments.monnify")
    finance, _ = add_member(company, "finance@example.com", ["Finance Approver"])
    c = api(owner, company)
    r = c.put("/api/v1/payments/monnify/", {
        "environment": "sandbox", "api_key": "MK_TEST_ABCD1234", "secret_key": SECRET,
        "contract_code": "123", "source_account_number": "9900112233"}, format="json")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["verified_at"] and body["api_key_hint"] == "****1234"
    assert "secret_key" not in body and "api_key" not in body

    with context.tenant_context(company):
        set_value("approvals.auto_approve_without_chain", False, by=owner)
        chain = ApprovalChain.objects.create(request_type="payment", name="Payouts")
        ApprovalStep.objects.create(chain=chain, order=1, approver_type="role",
                                    role=Role.objects.get(name="Finance Approver"))
        batch = services.prepare_batch(run, "monnify", by=owner)
        services.request_release(batch, by=owner)
        batch.refresh_from_db()
        assert batch.status == "awaiting_approval"
        assert not [x for x in fake.calls if x[1] == monnify.BULK_TRANSFER]  # nothing sent yet
        req = approvals.waiting_for(finance)[0]
        with TestCase.captureOnCommitCallbacks(execute=True):
            approvals.decide(req, by=finance, approve=True)
        batch.refresh_from_db()
        assert batch.status == "awaiting_otp"
        sent = [x for x in fake.calls if x[1] == monnify.BULK_TRANSFER][0][2]
        assert sent["batchReference"] == batch.reference
        assert sent["sourceAccountNumber"] == "9900112233"
        assert sent["onValidationFailure"] == "CONTINUE"
        assert {t["destinationAccountNumber"] for t in sent["transactionList"]} == \
            {"0123456789", "0987654321"}
        with pytest.raises(NotAllowed):  # a batch is sent once
            services.send_to_monnify(batch, by=owner)

    r = c.post(f"/api/v1/payment-batches/{batch.uuid}/authorize/", {"otp": "40538652"},
               format="json")
    assert r.status_code == 200 and r.json()["status"] == "sent"

    with context.tenant_context(company):
        i1, i2 = batch.items.get(employee=p1), batch.items.get(employee=p2)
    hook = Client()
    url = f"/api/payments/webhooks/monnify/{company.uuid}/"
    event = json.dumps({"eventType": "SUCCESSFUL_DISBURSEMENT", "eventData": {
        "reference": i1.reference, "status": "SUCCESS", "amount": float(i1.amount),
        "transactionReference": "MFDS|1"}}).encode()
    bad = hook.post(url, event, content_type="application/json",
                    HTTP_MONNIFY_SIGNATURE="0" * 128)
    assert bad.status_code == 401
    good = hook.post(url, event, content_type="application/json",
                     HTTP_MONNIFY_SIGNATURE=_sign(event))
    assert good.json() == {"ok": True, "result": "applied"}
    assert hook.post(url, event, content_type="application/json",
                     HTTP_MONNIFY_SIGNATURE=_sign(event)).status_code == 200  # duplicates ok

    # an unsigned event is never trusted: it only makes WorkNexa ask Monnify
    fake.transactions = [{"reference": i1.reference, "status": "SUCCESS"},
                         {"reference": i2.reference, "status": "FAILED",
                          "transactionDescription": "Invalid account"}]
    unsigned = json.dumps({"eventType": "SUCCESSFUL_DISBURSEMENT",
                           "eventData": {"reference": i2.reference}}).encode()
    assert hook.post(url, unsigned, content_type="application/json").json()["result"] == \
        "checked"
    with context.tenant_context(company):
        i1.refresh_from_db()
        i2.refresh_from_db()
        batch.refresh_from_db()
        assert (i1.status, i2.status) == ("paid", "failed")
        assert i2.failure_reason == "Invalid account"
        assert batch.status == "partly_failed"
        assert services.summary(run)["unpaid"] == 2  # P2 failed, P3 has no account


@override_settings(WORKNEXA_MONNIFY_ENABLED=True)
def test_monnify_unreachable_and_rejected_keys(company_a, api, fake, monkeypatch):
    company, owner = company_a
    run, _ = _approved_payroll(company, owner, "payments.monnify")
    fake.fail_login = True
    r = api(owner, company).put("/api/v1/payments/monnify/", {
        "api_key": "k", "secret_key": "s", "source_account_number": "1"}, format="json")
    assert r.json()["verified_at"] is None and "Invalid credentials" in r.json()["last_error"]
    fake.fail_login = False

    def unreachable(*a, **kw):
        raise monnify.MonnifyError("Could not reach Monnify: timed out", code="unreachable")

    with context.tenant_context(company):
        batch = services.prepare_batch(run, "monnify", by=owner)
        monkeypatch.setattr(monnify.MonnifyClient, "bulk_transfer", unreachable)
        with TestCase.captureOnCommitCallbacks(execute=True):
            services.request_release(batch, by=owner)  # auto-approved (no chain), then sent
        batch.refresh_from_db()
        # the outcome is unknown, so it waits for a status check instead of sending again
        assert batch.status == "sent" and "timed out" in batch.provider_message
        with pytest.raises(NotAllowed):
            services.send_to_monnify(batch, by=owner)


@override_settings(WORKNEXA_MONNIFY_ENABLED=True)
def test_account_name_checks(company_a, fake):
    company, owner = company_a
    _approved_payroll(company, owner, "payments.monnify")
    with context.tenant_context(company):
        ProviderAccount.objects.create(provider="monnify", api_key="k", secret_key=SECRET,
                                       source_account_number="1")
        fake.names = {"0123456789": "OBI ADAP1 CHIOMA", "0987654321": "MUSA BELLO"}
        report = {r["employee"]: r["result"] for r in services.verify_accounts(by=owner)}
        assert report == {"P1": "match", "P2": "mismatch"}
        assert BankAccount.objects.get(employee__employee_number="P1").verified_at is not None


@override_settings(WORKNEXA_MONNIFY_ENABLED=True)
def test_background_status_check(company_a, fake):
    company, owner = company_a
    run, (p1, p2, _) = _approved_payroll(company, owner, "payments.monnify")
    from apps.payments.tasks import refresh_open_batches

    with context.tenant_context(company):
        ProviderAccount.objects.create(provider="monnify", api_key="k", secret_key=SECRET,
                                       source_account_number="1")
        fake.batch_status = "AWAITING_PROCESSING"  # an account without OTP
        batch = services.prepare_batch(run, "monnify", by=owner)
        with TestCase.captureOnCommitCallbacks(execute=True):
            services.request_release(batch, by=owner)
        batch.refresh_from_db()
        assert batch.status == "sent"
        fake.transactions = [{"reference": i.reference, "status": "SUCCESS"}
                             for i in batch.items.all()]
    context.clear()
    assert refresh_open_batches() == 1
    with context.tenant_context(company):
        batch.refresh_from_db()
        assert batch.status == "completed"
        run.refresh_from_db()
        assert run.status == "approved"  # P3 still has no bank account


def test_webhook_for_unknown_company_or_no_account(company_a):
    company, _ = company_a
    r = Client().post(f"/api/payments/webhooks/monnify/{company.uuid}/", b"{}",
                      content_type="application/json")
    assert r.status_code == 404

