"""Seed the published plans. Prices are proposals; edit them in the admin."""

from decimal import Decimal

from django.db import migrations

FREE = ["leave", "payroll", "payroll.payslips", "payroll.remittance_files", "payments.bank_file",
        "portal", "notifications.email", "notifications.in_app"]
BASIC = [*FREE, "attendance", "attendance.fingerprint", "attendance.adjustments",
         "notifications.sms"]
PLANS = [
    {"code": "free", "name": "Free", "price_per_employee": Decimal("0"),
     "monthly_minimum": Decimal("0"), "max_employees": 10, "included_features": FREE,
     "description": "Payroll, payslips, leave and the employee portal for up to 10 people."},
    {"code": "basic", "name": "Basic", "price_per_employee": Decimal("500"),
     "monthly_minimum": Decimal("15000"), "max_employees": None, "included_features": BASIC,
     "description": "Adds fingerprint attendance, timesheet adjustments and SMS."},
    {"code": "pro", "name": "Pro", "price_per_employee": Decimal("1000"),
     "monthly_minimum": Decimal("15000"), "max_employees": None, "included_features": ["*"],
     "description": "Everything, including direct payouts, WhatsApp, grievances and the API."},
]


def seed(apps, schema_editor):
    Plan = apps.get_model("features", "Plan")
    for p in PLANS:
        Plan.objects.update_or_create(code=p["code"], defaults=p)


def unseed(apps, schema_editor):
    apps.get_model("features", "Plan").objects.filter(
        code__in=[p["code"] for p in PLANS]).delete()


class Migration(migrations.Migration):
    dependencies = [("features", "0002_initial")]
    operations = [migrations.RunPython(seed, unseed)]
