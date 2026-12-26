from apps.accounts.models import Invitation, Membership
from apps.features.models import CompanyFeature
from apps.permissions.models import RoleAssignment
from apps.tenants import context


def test_register_company_via_api(client, db):
    r = client.post("/api/v1/auth/register/", {
        "company_name": "Delta Scaffolds", "owner_email": "Boss@Delta.ng",
        "owner_password": "a-Very-good-passw0rd", "plan_code": "basic",
        "industry": "Construction"}, content_type="application/json")
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["company"]["plan"] == "basic" and body["company"]["status"] == "pending"
    assert body["tokens"]["access"]

    from rest_framework.test import APIClient

    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {body['tokens']['access']}")
    me = c.get("/api/v1/auth/me/").json()
    assert me["email"] == "boss@delta.ng" and me["companies"][0]["is_owner"]
    assert c.post("/api/v1/company/activate/").json()["status"] == "active"
    with context.platform_context():
        m = Membership.objects.get(user__email="boss@delta.ng")
        assert RoleAssignment.objects.filter(membership=m, role__name="Company Owner").exists()
        assert set(CompanyFeature.objects.filter(company=m.company, enabled=True)
                   .values_list("key", flat=True)) == {"notifications.email",
                                                       "notifications.in_app"}


def test_weak_password_and_duplicate_email(client, company_a):
    r = client.post("/api/v1/auth/register/", {"company_name": "X", "owner_email": "x@x.ng",
                                               "owner_password": "password"},
                    content_type="application/json")
    assert r.status_code == 400
    r = client.post("/api/v1/auth/register/", {
        "company_name": "Again", "owner_email": company_a[1].email,
        "owner_password": "a-Very-good-passw0rd"}, content_type="application/json")
    assert r.status_code == 409


def test_invite_and_accept(company_a, api, mailoutbox):
    company, owner = company_a
    c = api(owner, company)
    r = c.post("/api/v1/invitations/", {"email": "hr@alpha.ng", "role_names": ["HR Admin"],
                                        "accept_url": "https://app.worknexa.ng/accept"},
               format="json")
    assert r.status_code == 201, r.content
    assert c.post("/api/v1/invitations/", {"email": "x@alpha.ng", "role_names": ["Nope"]},
                  format="json").status_code == 400
    with context.platform_context():
        token = Invitation.objects.get(email="hr@alpha.ng").token

    from django.test import Client

    r = Client().post("/api/v1/invitations/accept/", {"token": token,
                                                      "password": "an0ther-Good-pass",
                                                      "first_name": "Halima"},
                      content_type="application/json")
    assert r.status_code == 201, r.content
    from rest_framework.test import APIClient

    hr = APIClient()
    hr.credentials(HTTP_AUTHORIZATION=f"Bearer {r.json()['tokens']['access']}")
    assert hr.get("/api/v1/settings/").status_code == 200  # HR Admin can see settings
    r2 = Client().post("/api/v1/invitations/accept/",
                       {"token": token, "password": "an0ther-Good-pass"},
                       content_type="application/json")
    assert r2.status_code == 409  # used
