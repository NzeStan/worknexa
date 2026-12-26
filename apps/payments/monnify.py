"""Monnify disbursement client, using the company's own Monnify account.

Endpoints follow Monnify's published disbursement guides (v2 bulk transfers, OTP authorisation,
batch transactions, account validation, HMAC-SHA512 signed webhooks). They are kept together
here so they can be checked line by line against Monnify's sandbox during Monnify's review.
Live payouts also need WorkNexa's static outbound IP whitelisted by Monnify.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from django.conf import settings

LOGIN = "/api/v1/auth/login"
BULK_TRANSFER = "/api/v2/disbursements/batch"
BULK_AUTHORIZE = "/api/v2/disbursements/batch/validate-otp"
RESEND_OTP = "/api/v2/disbursements/single/resend-otp"
BULK_SUMMARY = "/api/v2/disbursements/batch/summary"
BULK_TRANSACTIONS = "/api/v2/disbursements/bulk/{reference}/transactions"
VALIDATE_ACCOUNT = "/api/v1/disbursements/account/validate"
MAX_PER_BATCH = 5000

#: Monnify batch status -> WorkNexa batch status
BATCH_STATUS = {
    "PENDING_AUTHORIZATION": "awaiting_otp",
    "OTP_EMAIL_DISPATCH_FAILED": "awaiting_otp",
    "AWAITING_PROCESSING": "sent",
    "IN_PROGRESS": "sent",
    "COMPLETED": "sent",  # per-transaction results decide the final state
    "FAILED_ON_ACCOUNTS_VALIDATION": "failed",
    "FAILED": "failed",
}
#: Monnify transaction status -> WorkNexa item status (None = still waiting)
ITEM_STATUS: dict[str, str | None] = {
    "PENDING": None, "AWAITING_PROCESSING": None, "IN_PROGRESS": None,
    "PENDING_AUTHORIZATION": None,
    "SUCCESS": "paid", "COMPLETED": "paid",
    "FAILED": "failed", "EXPIRED": "failed", "REVERSED": "reversed",
}

Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


class MonnifyError(Exception):
    def __init__(self, message: str, *, status: int | None = None, code: str = "") -> None:
        super().__init__(message)
        self.message, self.status, self.code = message, status, code


def _urllib_transport(method: str, url: str, headers: dict[str, str],
                      body: bytes | None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=settings.MONNIFY_TIMEOUT_SECONDS) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        raise MonnifyError(f"Could not reach Monnify: {exc}", code="unreachable") from None


def _default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return float(o)
    raise TypeError(repr(o))


class MonnifyClient:
    #: tests replace this with a fake; nothing else should
    transport: Transport = staticmethod(_urllib_transport)

    def __init__(self, account: Any) -> None:
        self.account = account
        self.base = settings.MONNIFY_BASE_URLS[account.environment].rstrip("/")
        self._token: str | None = None

    # ------------------------------------------------------------------ plumbing
    def _call(self, method: str, path: str, *, body: dict[str, Any] | None = None,
              query: dict[str, Any] | None = None, auth: str | None = None) -> Any:
        url = self.base + path + (("?" + urllib.parse.urlencode(query)) if query else "")
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Authorization": auth or f"Bearer {self.token()}"}
        data = json.dumps(body, default=_default).encode() if body is not None else None
        status, raw = self.transport(method, url, headers, data)
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            raise MonnifyError(f"Monnify answered {status} with an unreadable body",
                               status=status) from None
        if status >= 400 or not payload.get("requestSuccessful", False):
            raise MonnifyError(payload.get("responseMessage") or f"Monnify answered {status}",
                               status=status, code=str(payload.get("responseCode", "")))
        return payload.get("responseBody")

    def token(self) -> str:
        if self._token is None:
            basic = base64.b64encode(
                f"{self.account.api_key}:{self.account.secret_key}".encode()).decode()
            body = self._call("POST", LOGIN, auth=f"Basic {basic}")
            self._token = body["accessToken"]
        return self._token

    # ------------------------------------------------------------------ operations
    def check(self) -> None:
        self.token()

    def bulk_transfer(self, *, reference: str, title: str, narration: str,
                      items: list[dict[str, Any]]) -> dict[str, Any]:
        if len(items) > MAX_PER_BATCH:
            raise MonnifyError(f"Monnify takes at most {MAX_PER_BATCH} payments per batch")
        return self._call("POST", BULK_TRANSFER, body={
            "title": title[:100], "batchReference": reference, "narration": narration,
            "sourceAccountNumber": self.account.source_account_number,
            "onValidationFailure": "CONTINUE", "notificationInterval": 25,
            "transactionList": [{
                "amount": i["amount"], "reference": i["reference"], "narration": narration,
                "destinationBankCode": i["bank_code"],
                "destinationAccountNumber": i["account_number"], "currency": "NGN",
            } for i in items]})

    def authorize(self, reference: str, otp: str) -> dict[str, Any]:
        return self._call("POST", BULK_AUTHORIZE,
                          body={"reference": reference, "authorizationCode": otp})

    def resend_otp(self, reference: str) -> dict[str, Any]:
        return self._call("POST", RESEND_OTP, body={"reference": reference})

    def summary(self, reference: str) -> dict[str, Any]:
        return self._call("GET", BULK_SUMMARY, query={"reference": reference})

    def transactions(self, reference: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 0
        while True:
            body = self._call("GET", BULK_TRANSACTIONS.format(reference=reference),
                              query={"pageNo": page, "pageSize": 500}) or {}
            content = body.get("content", [])
            out.extend(content)
            if body.get("last", True) or not content:
                return out
            page += 1

    def account_name(self, account_number: str, bank_code: str) -> str:
        body = self._call("GET", VALIDATE_ACCOUNT,
                          query={"accountNumber": account_number, "bankCode": bank_code})
        return (body or {}).get("accountName", "")


def valid_signature(secret: str, raw_body: bytes, signature: str) -> bool:
    """Monnify signs webhooks with HMAC-SHA512 of the raw body, keyed by the client secret."""
    if not signature:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())
