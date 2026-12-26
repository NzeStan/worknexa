"""SMS, WhatsApp and every other channel are each company's own choice."""

from apps.configuration.services import set_value
from apps.features.services import set_feature
from apps.notifications import services
from apps.notifications.models import NotificationPreference
from apps.tenants import context
from tests.conftest import add_member


def test_channels_follow_company_choices(company_a):
    company, owner = company_a
    user, _ = add_member(company, "staff@example.com", ["Employee"])
    r = services.Recipient(user=user, email="staff@example.com", phone="08030000000")
    with context.tenant_context(company):
        assert services.channels_for("payslip_ready", r) == ["email", "in_app"]

        # company chooses SMS and WhatsApp for payslips, but has not switched them on yet
        set_value("notifications.channels.payslip_ready", ["sms", "whatsapp", "email"])
        assert services.channels_for("payslip_ready", r) == ["email"]

        set_feature("notifications.sms", True)
        set_feature("notifications.whatsapp", True)
        assert services.channels_for("payslip_ready", r) == ["sms", "whatsapp", "email"]

        # a person can opt out of a channel
        NotificationPreference.objects.create(user=user, channel="whatsapp", enabled=False)
        assert services.channels_for("payslip_ready", r) == ["sms", "email"]

        # the company can switch email off entirely
        set_feature("notifications.email", False)
        assert services.channels_for("payslip_ready", r) == ["sms"]

        sent = services.notify("payslip_ready", [r], {"first_name": "Ada", "period": "Jan 2026",
                                                      "company": company.name})
        assert [(n.channel, n.address) for n in sent] == [("sms", "08030000000")]
        assert "Jan 2026" in sent[0].body


def test_group_specific_channels(company_a):
    company, _ = company_a
    with context.tenant_context(company):
        set_feature("notifications.sms", True)
        set_value("notifications.channels.payslip_ready", ["sms"], scope="group",
                  scope_ref="pay_group:daily-site")
        site = services.Recipient(phone="080", groups=("pay_group:daily-site",))
        office = services.Recipient(email="a@b.ng", groups=("pay_group:monthly",))
        assert services.channels_for("payslip_ready", site) == ["sms"]
        assert services.channels_for("payslip_ready", office) == ["email", "in_app"]


def test_templates_cannot_reach_attributes(company_a):
    import pytest

    with pytest.raises(ValueError):
        services.render("{user.password}", {"user": "x"})
    assert services.render("Hi {name} {unknown}", {"name": "Ada"}) == "Hi Ada {unknown}"
