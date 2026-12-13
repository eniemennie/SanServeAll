"""
Table 4-7 / Item #107 (Regression Testing, RT-03): "Demonstrate the
correction for RT-03, where the dashboard showed ₱500 revenue for a
discounted transaction charged at ₱400. Verify that revenue, discount
and VAT computations remain consistent across receipts and reports."

The underlying fix (PR #58/#59, Oct 2026) and its root-cause functions
already have thorough unit coverage in
`test_analytics_module.py` (`get_sales_summary`,
`get_weekly_sales_trend`, `get_branch_performance`,
`get_weekly_sales_trend_by_branch` each have their own
`test_revenue_reflects_transaction_wide_discount` test). What was still
missing was a single end-to-end check that the *same one* real,
discounted transaction -- taken through the actual POS checkout flow,
not constructed directly against the ORM -- reads back the identical
discounted figure from every surface that can show it: the receipt a
cashier hands over, the Sales Analytics Dashboard, and the Reports Hub.
That's the literal RT-03 scenario and is what this module checks.

Reproduces the original defect's numbers almost exactly: a ₱500
subtotal, a 20% transaction-wide discount, landing on a ₱400 actual
sale -- confirmed consistent everywhere, not just in the one place the
original bug happened to be caught.
"""

from decimal import Decimal

import pytest
from django.urls import reverse

from apps.accounts.models import Branch, Role, User
from apps.analytics import services
from apps.inventory.models import Inventory, Product
from apps.pos import services as pos_services
from apps.pos.models import DiscountCategory, DiscountType
from conftest import verify_otp_for_client

pytestmark = pytest.mark.django_db


@pytest.fixture
def branch():
    return Branch.objects.create(name="Lipa City", code="LIPA")


@pytest.fixture
def cashier(branch):
    role = Role.objects.create(name=Role.BRANCH_STAFF)
    return User.objects.create_user(
        username="cashier_rt03", password="testpass123", role=role, branch=branch
    )


@pytest.fixture
def owner():
    role = Role.objects.create(name=Role.OWNER_ADMIN)
    return User.objects.create_user(username="owner_rt03", password="testpass123", role=role)


@pytest.fixture
def owner_client(client, owner):
    client.force_login(owner)
    verify_otp_for_client(client, owner)
    return client


@pytest.fixture
def product(branch):
    """₱500.00 so a flat 20% transaction discount lands on exactly
    ₱400.00 -- the original RT-03 figures."""
    product = Product.objects.create(name="RT-03 Test Item", price=Decimal("500.00"))
    Inventory.objects.create(branch=branch, product=product)
    return product


@pytest.fixture
def discounted_transaction(cashier, branch, product):
    """One real sale through the actual service-layer checkout path
    (not assembled directly against the ORM): add the catalog item,
    apply a 20% transaction-wide discount, complete the payment."""
    draft = pos_services.get_or_create_draft_transaction(cashier, branch)
    pos_services.add_catalog_item(draft, product.pk, 1)
    pos_services.apply_transaction_discount(
        draft, DiscountCategory.FAMILY, DiscountType.PERCENT, "20"
    )
    pos_services.complete_sale_payment(draft, "CASH", "400.00")
    draft.refresh_from_db()
    return draft


class TestRt03CrossSurfaceConsistency:
    def test_the_transaction_itself_landed_on_the_discounted_total(self, discounted_transaction):
        """Sanity check the fixture reproduces RT-03's own numbers before
        checking anything downstream."""
        assert discounted_transaction.total_amount == Decimal("500.00")
        assert discounted_transaction.grand_total == Decimal("400.00")

    def test_receipt_shows_the_discounted_total_not_the_subtotal(
        self, cashier, branch, discounted_transaction
    ):
        client = self._unlocked_client(cashier, branch)
        response = client.get(
            reverse("pos:receipt", kwargs={"transaction_id": discounted_transaction.pk})
        )
        assert response.status_code == 200
        content = response.content.decode()
        assert "400.00" in content
        # The original defect's number must not silently resurface here.
        assert "₱500.00" not in content and ">500.00<" not in content

    def test_sales_analytics_dashboard_shows_the_discounted_total(
        self, owner_client, branch, discounted_transaction
    ):
        summary = services.get_sales_summary(branch=branch, days=1)
        assert summary["total_revenue"] == Decimal("400.00")

        response = owner_client.get(reverse("analytics:sales_dashboard"), {"branch": branch.pk})
        assert response.status_code == 200
        assert b"400.00" in response.content

    def test_reports_hub_shows_the_same_discounted_total_as_the_dashboard(
        self, owner_client, branch, discounted_transaction
    ):
        """The exact RT-03 assertion: dashboard and reports must not
        disagree about the same sale."""
        dashboard_summary = services.get_sales_summary(branch=branch, days=1)

        response = owner_client.get(reverse("analytics:reports_hub"), {"branch": branch.pk})
        assert response.status_code == 200
        reports_summary = response.context["sales_summary"]

        assert (
            dashboard_summary["total_revenue"]
            == reports_summary["total_revenue"]
            == Decimal("400.00")
        )
        assert b"400.00" in response.content

    def test_reports_hub_excel_export_also_matches(
        self, owner_client, branch, discounted_transaction
    ):
        """The Excel export (Table 4-10's "downloadable Excel report")
        reads from the identical service functions as the on-screen
        Reports Hub -- confirmed here rather than assumed, since an
        export path re-deriving its own numbers independently is
        exactly how a figure could quietly drift out of sync again."""
        import openpyxl
        from io import BytesIO

        response = owner_client.get(reverse("analytics:reports_hub_export"), {"branch": branch.pk})
        assert response.status_code == 200
        workbook = openpyxl.load_workbook(BytesIO(response.content))
        all_values = [
            cell.value
            for sheet in workbook.worksheets
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        ]
        assert any(
            (isinstance(v, (int, float)) and abs(float(v) - 400.00) < 0.01) for v in all_values
        )
        assert not any(
            (isinstance(v, (int, float)) and abs(float(v) - 500.00) < 0.01) for v in all_values
        )

    @staticmethod
    def _unlocked_client(cashier, branch):
        from django.test import Client

        client = Client()
        client.force_login(cashier)
        session = client.session
        session["selected_branch_id"] = branch.pk
        session["pos_unlocked"] = True
        session.save()
        return client
