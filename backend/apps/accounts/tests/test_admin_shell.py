"""
Tests for the Admin Shell (shared topbar + sidebar template every
Owner/Admin screen extends). Verifies the shell itself renders correctly
around the real admin_dashboard view (Dashboard Home) -- its own
access-control behavior (role + 2FA gating) is already covered by
test_rbac_and_2fa.py and isn't re-tested here.
"""

import pytest
from django.conf import settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.models import Branch, Role, User
from apps.inventory.models import Inventory, Product
from conftest import verify_otp_for_client

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner_admin_role():
    return Role.objects.create(name=Role.OWNER_ADMIN)


@pytest.fixture
def branches():
    return [
        Branch.objects.create(name="Batangas City", code="BATANGAS"),
        Branch.objects.create(name="Lipa", code="LIPA"),
        Branch.objects.create(name="Alangilan", code="ALANGILAN", is_kahero_branch=True),
    ]


@pytest.fixture
def admin(owner_admin_role):
    return User.objects.create_user(
        username="owner1",
        email="owner@example.com",
        password="adminpass123",
        role=owner_admin_role,
    )


@pytest.fixture
def authed_client(client, admin):
    TOTPDevice.objects.create(user=admin, name="default", confirmed=True)
    client.force_login(admin)
    verify_otp_for_client(client, admin)
    return client


class TestAdminShell:
    def test_dashboard_renders_inside_shell(self, authed_client):
        response = authed_client.get(reverse("accounts:admin_dashboard"))
        assert response.status_code == 200
        content = response.content.decode()

        # Sidebar nav: all 7 screens present with real url-reversed hrefs.
        assert reverse("accounts:admin_dashboard") in content
        assert reverse("production:batch_management") in content
        assert reverse("forecasting:forecasting_dashboard") in content
        assert reverse("forecasting:resource_management_dashboard") in content
        # Was analytics:sales_dashboard -- the Reports & Export sidebar
        # item now points at the dedicated Reports hub instead (Reports
        # & Export batch), which itself links onward to sales_dashboard/
        # product_performance/resource_consumption as report tabs.
        assert reverse("analytics:reports_hub") in content
        assert reverse("inventory:product_management") in content
        assert reverse("system_config:system_settings") in content

        # Dashboard is the active nav item on this screen.
        assert "jc-nav-item active" in content

    def test_branch_dropdown_lists_active_non_commissary_branches(self, authed_client, branches):
        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()

        assert "All Branches" in content
        assert "Batangas City" in content
        assert "Lipa" in content
        assert "Alangilan" in content

    def test_selecting_a_branch_marks_it_selected(self, authed_client, branches):
        alangilan = next(b for b in branches if b.code == "ALANGILAN")
        response = authed_client.get(reverse("accounts:admin_dashboard"), {"branch": alangilan.pk})
        content = response.content.decode()

        assert f'value="{alangilan.pk}" selected' in content

    def test_logout_link_present(self, authed_client):
        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()
        assert reverse("accounts:logout") in content

    def test_sidebar_defaults_to_expanded_with_labels_visible(self, authed_client):
        """Adviser feedback (compliance check item 21): icon-only
        navigation needs labels. Every nav item already carries a real
        text label in the markup; this confirms the sidebar now defaults
        to the expanded state so that label is visible without
        requiring a click, rather than just existing in markup a
        collapsed sidebar hides by default."""
        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()
        assert 'data-expanded="true"' in content

    def test_mobile_sidebar_open_button_is_outside_the_drawer(self, authed_client):
        """CT-04/CT-09 retest (Dean's letter item #113, true 360px): a
        live Playwright check at exactly 360px wide found that once the
        off-canvas drawer correctly starts closed on a phone (see
        TestMobileSidebarCollapseScriptPresent), the ONLY button that
        could reopen it (#jc-sidebar-toggle) lived inside #jc-sidebar
        itself -- so it went off-canvas with the drawer and there was no
        way to reopen the sidebar on a phone at all. #jc-mobile-sidebar-
        open is the fix: it must render in the topbar, not inside the
        sidebar nav, so it stays on screen while the drawer is closed."""
        content = authed_client.get(reverse("accounts:admin_dashboard")).content.decode()

        topbar_start = content.index('<header class="jc-topbar')
        topbar_end = content.index("</header>", topbar_start)
        sidebar_start = content.index('id="jc-sidebar"')

        assert "jc-mobile-sidebar-open" in content
        assert topbar_start < content.index("jc-mobile-sidebar-open") < topbar_end
        assert content.index("jc-mobile-sidebar-open") < sidebar_start


class TestTopbarResponsiveOverflow:
    """Task #163 (adviser dry-run, 2026-11-05): QA reported a horizontal
    page overflow while reviewing the Product Performance Report. The
    actual cause wasn't specific to that page -- it's the shared
    .jc-topbar (logo, branding text, branch filter, user menu), which
    is wide enough (~790px) that it overflowed EVERY Owner/Admin page
    at exactly iPad-portrait width (768px) and the narrow end of the
    768-991px tablet range, since the existing mobile wrap rule only
    applied below 768px (`max-width: 767.98px`) and nothing covered
    the gap above it. Confirmed live with Playwright against the real
    rendered page across 320-1200px: before this fix, 768px alone
    needed 790px (page-level horizontal scroll); after it, every width
    from 320px to 1200px fits with zero scroll, with no visual change
    at the widths that already fit on one line."""

    def test_topbar_wrap_is_not_gated_to_the_mobile_breakpoint(self):
        css = (settings.BASE_DIR / "static" / "css" / "main.css").read_text()

        # The base (always-on) .jc-topbar rule -- not the one nested
        # inside @media (max-width: 767.98px) -- must itself allow
        # wrapping, so a mid-range width that doesn't fit on one line
        # (e.g. 768px) wraps instead of forcing the whole page wider
        # than the viewport.
        base_rule_start = css.index(".jc-topbar {")
        base_rule_end = css.index("}", base_rule_start)
        base_rule = css[base_rule_start:base_rule_end]
        assert "flex-wrap: wrap" in base_rule


class TestIncludeAdditionalSalesToggle:
    """Task #139 (client review, 2026-11-04): a browser never submits an
    unchecked checkbox's name/value at all, so unchecking "Include
    Additional Sales" previously left the "additional" query param
    entirely absent -- indistinguishable, to the view's own
    request.GET.get("additional", "1") default, from it being checked.
    The switch could turn on but never actually turn off. Fixed via a
    hidden "additional=0" field in the template (see
    admin_dashboard.html); these tests cover the real end-to-end
    behavior, not just the view's own param parsing (which was already
    correct for an explicit "0" -- the bug was that the browser could
    never produce one)."""

    def test_hidden_fallback_field_present_so_unchecking_can_submit_off(self, authed_client):
        content = authed_client.get(reverse("accounts:admin_dashboard")).content.decode()
        assert '<input type="hidden" name="additional" value="0">' in content

    def test_toggling_off_excludes_additional_sales_from_total_revenue(
        self, authed_client, branches, admin
    ):
        from apps.pos.models import SalesItem, SalesTransaction

        branch = branches[0]
        catalog_product = Product.objects.create(name="Spanish Latte", price="125.00")

        from django.utils import timezone

        catalog_txn = SalesTransaction.objects.create(
            branch=branch,
            cashier=admin,
            status=SalesTransaction.Status.COMPLETED,
            payment_method=SalesTransaction.PaymentMethod.CASH,
            amount_tendered="125.00",
            completed_at=timezone.now(),
        )
        SalesItem.objects.create(
            transaction=catalog_txn, product=catalog_product, unit_price="125.00", quantity=1
        )

        additional_txn = SalesTransaction.objects.create(
            branch=branch,
            cashier=admin,
            status=SalesTransaction.Status.COMPLETED,
            payment_method=SalesTransaction.PaymentMethod.CASH,
            amount_tendered="300.00",
            completed_at=timezone.now(),
        )
        SalesItem.objects.create(
            transaction=additional_txn,
            product=None,
            custom_name="Off-menu item",
            unit_price="300.00",
            quantity=1,
        )

        # Selecting a single branch both isolates the Total Revenue card
        # from the (un-toggled) Branch Performance Overview section --
        # which is hidden once a branch is selected -- and matches how
        # an admin would actually use this toggle in practice.

        # Default (no "additional" param at all, matching a fresh page
        # load / branch selection): additional sales are included, same
        # as before this fix.
        default_content = authed_client.get(
            reverse("accounts:admin_dashboard"), {"branch": branch.pk}
        ).content.decode()
        assert "&#8369;425" in default_content

        # The real bug: submitting the form with the checkbox unchecked.
        # A browser omits "additional" entirely in that case; the hidden
        # field now supplies "0" instead, which must actually exclude
        # the off-menu sale.
        toggled_off_content = authed_client.get(
            reverse("accounts:admin_dashboard"), {"branch": branch.pk, "additional": "0"}
        ).content.decode()
        assert "&#8369;125" in toggled_off_content
        assert "&#8369;425" not in toggled_off_content


class TestBranchPerformanceRevenueFormatting:
    """Task #137 (client review): currency/number formatting
    standardization. The per-branch Revenue figure in the Branch
    Performance Overview cards used |floatformat:0 while the Total
    Revenue KPI card directly below it on the same page used
    |floatformat:2 -- the same peso amount shown two different ways on
    one screen. Aligned to 2 decimal places, matching every other
    currency figure on this page and across the Reports/Resource
    Management screens."""

    def test_branch_revenue_shows_two_decimal_places(self, authed_client, branches, admin):
        from django.utils import timezone

        from apps.pos.models import SalesItem, SalesTransaction

        branch = branches[0]
        product = Product.objects.create(name="Spanish Latte", price="95.50")
        txn = SalesTransaction.objects.create(
            branch=branch,
            cashier=admin,
            status=SalesTransaction.Status.COMPLETED,
            payment_method=SalesTransaction.PaymentMethod.CASH,
            amount_tendered="95.50",
            completed_at=timezone.now(),
        )
        SalesItem.objects.create(transaction=txn, product=product, unit_price="95.50", quantity=1)

        # No "branch" param -- Branch Performance Overview only renders
        # when no single branch is selected.
        content = authed_client.get(reverse("accounts:admin_dashboard")).content.decode()

        # Before the fix, |floatformat:0 rendered this as "&#8369;96"
        # (rounded to a whole peso) rather than the real "&#8369;95.50".
        assert "&#8369;95.50" in content
        assert "&#8369;96<" not in content


class TestBranchPerformanceCardsRespectTheRevenueToggles:
    """Client review (2026-11-10): the dashboard-home revenue audit found
    that admin_dashboard() called get_branch_performance() with no
    arguments at all, so the Branch Performance Overview cards never
    actually changed on screen when an admin flipped Include Additional
    Sales / Exclude Discounts / Exclude VAT -- only the Total Revenue KPI
    card (which does receive the toggles) responded. This is the
    view-layer half of that fix; apps/analytics/tests/test_analytics_module.py
    already covers the underlying service function's own toggle-awareness."""

    def test_unchecking_additional_sales_changes_the_branch_card_not_just_the_total(
        self, authed_client, branches, admin
    ):
        from django.utils import timezone

        from apps.pos.models import SalesItem, SalesTransaction

        branch = branches[0]
        catalog_product = Product.objects.create(name="Spanish Latte", price="125.00")

        catalog_txn = SalesTransaction.objects.create(
            branch=branch,
            cashier=admin,
            status=SalesTransaction.Status.COMPLETED,
            payment_method=SalesTransaction.PaymentMethod.CASH,
            amount_tendered="125.00",
            completed_at=timezone.now(),
        )
        SalesItem.objects.create(
            transaction=catalog_txn, product=catalog_product, unit_price="125.00", quantity=1
        )

        additional_txn = SalesTransaction.objects.create(
            branch=branch,
            cashier=admin,
            status=SalesTransaction.Status.COMPLETED,
            payment_method=SalesTransaction.PaymentMethod.CASH,
            amount_tendered="50.00",
            completed_at=timezone.now(),
        )
        SalesItem.objects.create(
            transaction=additional_txn,
            product=None,
            custom_name="Special Order",
            unit_price="50.00",
            quantity=1,
        )

        with_additional = authed_client.get(
            reverse("accounts:admin_dashboard"), {"additional": "1"}
        ).content.decode()
        without_additional = authed_client.get(
            reverse("accounts:admin_dashboard"), {"additional": "0"}
        ).content.decode()

        # With both sales included, this branch's card shows the combined
        # 175.00; with the toggle off, the branch card itself must drop
        # to 125.00 -- not just the Total Revenue KPI card above it.
        assert "&#8369;175.00" in with_additional
        assert "&#8369;125.00" in without_additional
        assert "&#8369;175.00" not in without_additional


class TestMobileSidebarCollapseScriptPresent:
    """CT-04/CT-09 retest (Dean's letter item #113, 360px mobile
    compatibility). The sidebar-collapse script in admin_base.html's
    {% block extra_js %} is what makes the off-canvas drawer start
    CLOSED below the 768px breakpoint (see that template's inline
    comment) -- the server always renders data-expanded="true" (the
    desktop default), so on a phone the drawer covers the whole screen
    on first load unless this script runs and corrects it.

    Several screens override {% block extra_js %} to add their own
    Chart.js script and must call {{ block.super }} first to keep the
    base script -- a page that doesn't is silently missing BOTH the
    initial-collapse fix and the toggle-button click handler, which is
    exactly the regression a live Playwright retest at a true 360px
    viewport caught on accounts:admin_dashboard, forecasting:
    forecasting_dashboard, forecasting:decision_support, analytics:
    reports_hub and analytics:sales_dashboard before this fix."""

    @pytest.mark.parametrize(
        "url_name",
        [
            "accounts:admin_dashboard",
            "production:batch_management",
            "forecasting:forecasting_dashboard",
            "forecasting:decision_support",
            "forecasting:resource_management_dashboard",
            "analytics:reports_hub",
            "analytics:sales_dashboard",
            "production:stock_transfers",
            "purchasing:supplier_management",
            "purchasing:purchase_order_list",
        ],
    )
    def test_sidebar_collapse_script_present(self, authed_client, url_name):
        response = authed_client.get(reverse(url_name))
        assert response.status_code == 200
        content = response.content.decode()
        assert "MOBILE_BREAKPOINT" in content, (
            f"{url_name} overrides {{% block extra_js %}} without {{{{ block.super }}}}, "
            "so the sidebar never collapses below 768px (CT-04/CT-09 regression)."
        )


class TestNoTemplateSyntaxLeaksIntoPages:
    """Regression: Django's {# ... #} comment only works on a SINGLE line.
    A multi-line one in admin_base.html was not treated as a comment and
    rendered as visible text inside the page's flex layout, squeezing the
    sidebar and content to one side. Every admin screen extends
    admin_base.html, so checking each one catches it however it recurs."""

    @pytest.mark.parametrize(
        "url_name",
        [
            "accounts:admin_dashboard",
            "production:batch_management",
            "forecasting:forecasting_dashboard",
            "forecasting:resource_management_dashboard",
            "analytics:reports_hub",
            "inventory:product_management",
            "system_config:system_settings",
        ],
    )
    def test_no_unrendered_template_comments_or_tags(self, authed_client, url_name):
        content = authed_client.get(reverse(url_name)).content.decode()
        assert "{#" not in content
        assert "#}" not in content
        assert "{%" not in content


class TestBranchPerformanceOverviewVisibility:
    """Item 1: Branch Performance Overview should only show for the
    "All Branches" view -- once a specific branch is selected, every
    other section already shows that branch's own numbers, so the
    separate multi-branch comparison is redundant."""

    def test_shown_when_no_branch_selected(self, authed_client, branches):
        response = authed_client.get(reverse("accounts:admin_dashboard"))
        assert "Branch Performance Overview" in response.content.decode()

    def test_hidden_when_a_branch_is_selected(self, authed_client, branches):
        batangas = next(b for b in branches if b.code == "BATANGAS")
        response = authed_client.get(reverse("accounts:admin_dashboard"), {"branch": batangas.pk})
        assert "Branch Performance Overview" not in response.content.decode()


class TestResourceMonitoringShowsRawMaterials:
    """Item 2: Resource Monitoring should track raw materials, not
    finished/premade products, and should read from the commissary
    (materials are never branch-specific)."""

    @pytest.fixture
    def commissary(self):
        return Branch.objects.create(name="Commissary", code="COMMISSARY", is_commissary=True)

    def test_material_inventory_is_listed(self, authed_client, commissary):
        flour = Product.objects.create(
            name="Flour (kg)", price="55.00", product_type=Product.ProductType.MATERIAL
        )
        Inventory.objects.create(branch=commissary, product=flour, quantity_on_hand=20)
        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()
        assert "Resource Monitoring" in content
        assert "Flour (kg)" in content

    def test_finished_products_are_not_listed_in_resource_monitoring(self, authed_client, branches):
        """A finished/sellable product's inventory at a real branch must
        not appear in the materials-only Resource Monitoring list."""
        batangas = next(b for b in branches if b.code == "BATANGAS")
        cake = Product.objects.create(name="Chocolate Cake", price="140.00")
        Inventory.objects.create(branch=batangas, product=cake, quantity_on_hand=5)

        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()
        # The card renders (possibly with "no inventory tracked" copy
        # since no commissary/material exists in this test), but the
        # finished product name must not leak into it.
        assert "Chocolate Cake" not in content.split("Low Stock Orders Tracking")[0]

    def test_no_commissary_configured_shows_friendly_message_not_error(self, authed_client):
        response = authed_client.get(reverse("accounts:admin_dashboard"))
        assert response.status_code == 200
        assert "No commissary branch configured yet." in response.content.decode()


class TestTopProductsPercentages:
    """Item 3: the Top Products pie chart data must carry each product's
    percentage share of total units sold, and the shown slices
    (including a derived "Others" slice for whatever isn't in the
    top-N) must add up to ~100%."""

    def test_top_products_json_includes_percentages(self, authed_client, branches, monkeypatch):
        from apps.analytics import services as analytics_services

        monkeypatch.setattr(
            analytics_services,
            "get_top_products",
            lambda branch=None: [
                {"product__name": "Latte", "units_sold": 60},
                {"product__name": "Cake", "units_sold": 40},
            ],
        )
        monkeypatch.setattr(analytics_services, "get_total_units_sold", lambda branch=None: 100)

        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()
        assert '"pct": 60' in content
        assert '"pct": 40' in content

    def test_others_slice_absorbs_the_remainder(self, authed_client, branches, monkeypatch):
        from apps.analytics import services as analytics_services

        monkeypatch.setattr(
            analytics_services,
            "get_top_products",
            lambda branch=None: [{"product__name": "Latte", "units_sold": 60}],
        )
        monkeypatch.setattr(analytics_services, "get_total_units_sold", lambda branch=None: 100)

        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()
        assert '"name": "Others"' in content
        assert '"pct": 40' in content

    def test_zero_total_units_sold_does_not_crash(self, authed_client, branches, monkeypatch):
        from apps.analytics import services as analytics_services

        monkeypatch.setattr(analytics_services, "get_top_products", lambda branch=None: [])
        monkeypatch.setattr(analytics_services, "get_total_units_sold", lambda branch=None: 0)

        response = authed_client.get(reverse("accounts:admin_dashboard"))
        assert response.status_code == 200
        assert "var topProducts = []" in response.content.decode()


class TestLowStockOrdersTracking:
    """Item 4: a new section tracking raw materials at/below their
    minimum stock level, reusing the existing HIGH/MEDIUM material risk
    alerts rather than fabricating any order/PO status."""

    def test_section_present_and_empty_by_default(self, authed_client, branches):
        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()
        assert "Low Stock Orders Tracking" in content
        assert "No raw materials are currently low on stock." in content

    def test_high_risk_material_appears_with_recommended_reorder_quantity(self, authed_client):
        from apps.forecasting.models import InventoryRiskScore

        commissary = Branch.objects.create(name="Commissary", code="COMMISSARY", is_commissary=True)
        flour = Product.objects.create(
            name="Flour (kg)", price="55.00", product_type=Product.ProductType.MATERIAL
        )
        InventoryRiskScore.objects.create(
            branch=commissary,
            product=flour,
            risk_level="HIGH",
            quantity_on_hand=0,
            avg_daily_demand=5.0,
            days_of_stock_left=0.0,
        )

        response = authed_client.get(reverse("accounts:admin_dashboard"))
        content = response.content.decode()
        assert "Flour (kg)" in content.split("Low Stock Orders Tracking")[1]
        assert "recommend ordering +" in content
        # No fabricated order/purchase-order status column exists.
        assert "Order #" not in content
        assert "PO-" not in content
