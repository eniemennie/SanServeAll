"""
Tests for Week 5: Payment Processing (Fig. 3-16), Transaction Receipt
(Fig. 3-17), and the real-time inventory deduction hook (Row 5.3).
"""

from unittest.mock import patch

import pytest
from django.urls import reverse

from apps.accounts.models import Branch, CashierPIN, Role, User
from apps.inventory.models import Inventory, InventoryTransaction, Product, ProductPackaging
from apps.pos import services
from apps.pos.models import SalesTransaction

pytestmark = pytest.mark.django_db


@pytest.fixture
def branch():
    return Branch.objects.create(name="Lipa City", code="LIPA", is_kahero_branch=False)


@pytest.fixture
def kahero_branch():
    return Branch.objects.create(name="Alangilan", code="ALANGILAN", is_kahero_branch=True)


@pytest.fixture
def product(branch):
    """Provisioned at `branch` (an Inventory row, quantity 0) -- POS now
    only allows adding a product that's actually stocked at the
    cashier's branch (QA fix: branch-specific product availability).
    Tests that need a specific starting quantity update this row rather
    than creating a second one (branch+product is unique)."""
    product = Product.objects.create(name="Spanish Latte", price="125.00")
    Inventory.objects.create(branch=branch, product=product, quantity_on_hand=0)
    return product


@pytest.fixture
def cashier(branch):
    role = Role.objects.create(name=Role.BRANCH_STAFF)
    user = User.objects.create_user(
        username="cashier1", password="testpass123", role=role, branch=branch
    )
    pin = CashierPIN.objects.create(user=user)
    pin.set_pin("1234")
    pin.save()
    return user


@pytest.fixture
def unlocked_client(client, cashier, branch):
    client.force_login(cashier)
    session = client.session
    session["selected_branch_id"] = branch.pk
    session["pos_unlocked"] = True
    session.save()
    return client


class TestCompleteSalePayment:
    """Service-layer tests for the core payment logic -- the most
    consequential function in the system so far, since it moves real money
    and real stock. Tested directly, not just through the view."""

    def test_cannot_pay_for_an_empty_order(self, cashier, branch):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        with pytest.raises(services.PaymentError, match="empty order"):
            services.complete_sale_payment(draft, "CASH", "100.00")

    def test_invalid_payment_method_is_rejected(self, cashier, branch, product):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        with pytest.raises(services.PaymentError, match="payment method"):
            services.complete_sale_payment(draft, "BITCOIN", "1000.00")

    def test_insufficient_amount_tendered_is_rejected(self, cashier, branch, product):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)  # total = 125.00
        with pytest.raises(services.PaymentError, match="less than the total"):
            services.complete_sale_payment(draft, "CASH", "100.00")

    def test_valid_payment_completes_the_transaction(self, cashier, branch, product):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 2)  # total = 250.00

        result = services.complete_sale_payment(draft, "CASH", "300.00")

        assert result.status == SalesTransaction.Status.COMPLETED
        assert result.payment_method == "CASH"
        assert result.amount_tendered == pytest.approx(300.00)
        assert result.change_due == pytest.approx(50.00)
        assert result.completed_at is not None

    @pytest.mark.parametrize("method", ["GCASH", "CARD", "OTHER_DIGITAL_BANKS"])
    def test_non_cash_methods_always_record_the_exact_total_as_tendered(
        self, cashier, branch, product, method
    ):
        """Backend gap assessment: GCash/Card/Other Digital Banks have no
        "change" concept -- the cashier charges the exact total, so
        whatever (if anything) is posted as amount_tendered for these
        methods is ignored in favor of the total itself."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 2)  # total = 250.00

        result = services.complete_sale_payment(draft, method, "1.00")

        assert result.status == SalesTransaction.Status.COMPLETED
        assert result.payment_method == method
        assert result.amount_tendered == pytest.approx(250.00)
        assert result.change_due == pytest.approx(0.00)

    @pytest.mark.parametrize("method", ["GCASH", "CARD", "OTHER_DIGITAL_BANKS"])
    def test_non_cash_methods_succeed_with_no_amount_tendered_posted(
        self, cashier, branch, product, method
    ):
        """The payment template no longer requires an amount for these
        modes client-side (see payment.html's applyPaymentModeVisibility),
        so the service itself must not depend on receiving one either."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)  # total = 125.00

        result = services.complete_sale_payment(draft, method, "")

        assert result.status == SalesTransaction.Status.COMPLETED
        assert result.amount_tendered == pytest.approx(125.00)

    def test_native_branch_sale_deducts_inventory(self, cashier, branch, product):
        # `product` fixture already provisioned an Inventory row at
        # `branch` (quantity 0) -- set the real starting quantity on it
        # rather than creating a second row (branch+product is unique).
        Inventory.objects.filter(branch=branch, product=product).update(quantity_on_hand=10)
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 3)

        services.complete_sale_payment(draft, "CASH", "500.00")

        inventory = Inventory.objects.get(branch=branch, product=product)
        assert inventory.quantity_on_hand == 7

    def test_native_branch_sale_logs_inventory_transaction(self, cashier, branch, product):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 2)

        services.complete_sale_payment(draft, "CASH", "500.00")

        movement = InventoryTransaction.objects.get(branch=branch, product=product)
        assert movement.movement_type == InventoryTransaction.MovementType.SALE_DEDUCTION
        assert movement.quantity_change == -2

    def test_kahero_branch_sale_does_not_deduct_inventory(self, kahero_branch, product):
        """The core architectural rule (Phase 2/3): Alangilan's inventory is
        reconciled through the batch-import pipeline, not real-time POS
        sales. A sale there must NOT trigger this hook."""
        role = Role.objects.create(name=Role.BRANCH_STAFF)
        cashier = User.objects.create_user(
            username="alangilan_cashier",
            password="testpass123",
            role=role,
            branch=kahero_branch,
        )
        Inventory.objects.create(branch=kahero_branch, product=product, quantity_on_hand=10)
        draft = services.get_or_create_draft_transaction(cashier, kahero_branch)
        services.add_catalog_item(draft, product.pk, 3)

        services.complete_sale_payment(draft, "CASH", "500.00")

        inventory = Inventory.objects.get(branch=kahero_branch, product=product)
        assert inventory.quantity_on_hand == 10  # unchanged
        assert not InventoryTransaction.objects.filter(branch=kahero_branch).exists()

    def test_custom_item_does_not_affect_inventory(self, cashier, branch):
        """Off-menu items (Fig. 3-13) aren't in the product catalog, so
        there's nothing to deduct stock from -- must not error either."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_custom_item(draft, "Extra Whipped Cream", "20.00")

        services.complete_sale_payment(draft, "CASH", "50.00")

        assert not InventoryTransaction.objects.exists()

    def test_payment_completing_leaves_a_fresh_draft_available(self, cashier, branch, product):
        """After payment, the next add-to-cart should start a NEW draft,
        not reuse the just-completed one."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.complete_sale_payment(draft, "CASH", "200.00")

        new_draft = services.get_or_create_draft_transaction(cashier, branch)
        assert new_draft.pk != draft.pk
        assert new_draft.status == SalesTransaction.Status.DRAFT
        assert not new_draft.items.exists()

    def test_locks_the_draft_row_before_finalizing_it(self, cashier, branch, product):
        """POS Double-submission guard (gap assessment): the
        SalesTransaction row must be locked with select_for_update()
        before it's checked/finalized, so two near-simultaneous
        submissions can't both read status=DRAFT and both pass. In-memory
        sqlite (this project's test backend) can't reproduce the real
        concurrent race, so this asserts the locking call itself is
        actually made rather than silently skipped."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        with patch(
            "apps.pos.models.SalesTransaction.objects.select_for_update",
            wraps=SalesTransaction.objects.select_for_update,
        ) as mock_lock:
            services.complete_sale_payment(draft, "CASH", "200.00")
        mock_lock.assert_called_once()

    def test_resubmitting_an_already_completed_draft_is_rejected_cleanly(
        self, cashier, branch, product
    ):
        """Whether or not the two submissions are truly concurrent, a
        second finalize attempt against an already-COMPLETED transaction
        must always be rejected, not silently re-run the deduction a
        second time against the same stock and the same transaction
        record."""
        Inventory.objects.filter(branch=branch, product=product).update(quantity_on_hand=10)
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 3)

        services.complete_sale_payment(draft, "CASH", "500.00")

        with pytest.raises(services.PaymentError, match="already been paid for"):
            services.complete_sale_payment(draft, "CASH", "500.00")

        # Inventory was deducted exactly once, not twice.
        inventory = Inventory.objects.get(branch=branch, product=product)
        assert inventory.quantity_on_hand == 7
        assert InventoryTransaction.objects.filter(branch=branch, product=product).count() == 1


class TestAtomicityOnMidBlockFailure:
    """Revision #42: complete_sale_payment's docstring claims the status
    change and every inventory deduction happen together, or none of
    them do, but nothing previously forced a failure partway through
    that atomic() block to prove it. These force a real exception after
    the first of two inventory deductions has already run in-memory and
    assert the whole block rolled back cleanly -- the transaction stays
    DRAFT, neither product's stock moved, and no InventoryTransaction
    audit rows were left behind from the partial work."""

    @pytest.fixture
    def second_product(self, branch):
        second = Product.objects.create(name="Caramel Macchiato", price="135.00")
        Inventory.objects.create(branch=branch, product=second, quantity_on_hand=20)
        return second

    def test_a_mid_block_exception_rolls_back_the_entire_sale(
        self, cashier, branch, product, second_product
    ):
        Inventory.objects.filter(branch=branch, product=product).update(quantity_on_hand=10)
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 2)
        services.add_catalog_item(draft, second_product.pk, 1)

        # The deduction loop in _deduct_inventory_for_sale processes
        # items in order; raising on the second call simulates a crash
        # partway through, after the first item's deduction already
        # happened in-memory.
        with patch(
            "apps.pos.services._deduct_packaging_for_sale_item",
            side_effect=[None, RuntimeError("simulated mid-block failure")],
        ):
            with pytest.raises(RuntimeError, match="simulated mid-block failure"):
                services.complete_sale_payment(draft, "CASH", "500.00")

        draft.refresh_from_db()
        assert draft.status == SalesTransaction.Status.DRAFT  # never finalized

        # Neither product's stock moved, even the one processed first.
        assert (
            Inventory.objects.get(branch=branch, product=product).quantity_on_hand == 10
        )  # unchanged, not 8
        assert (
            Inventory.objects.get(branch=branch, product=second_product).quantity_on_hand == 20
        )  # unchanged, not 19

        # No partial audit trail left behind from the first item's
        # deduction either.
        assert not InventoryTransaction.objects.exists()

    def test_the_draft_can_still_be_paid_for_after_a_rolled_back_failure(
        self, cashier, branch, product, second_product
    ):
        """A rolled-back atomic block must leave the draft exactly as
        payable as before the failed attempt -- not stuck in some
        half-finalized state that blocks a legitimate retry."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.add_catalog_item(draft, second_product.pk, 1)

        with patch(
            "apps.pos.services._deduct_packaging_for_sale_item",
            side_effect=[None, RuntimeError("simulated mid-block failure")],
        ):
            with pytest.raises(RuntimeError):
                services.complete_sale_payment(draft, "CASH", "500.00")

        result = services.complete_sale_payment(draft, "CASH", "500.00")
        assert result.status == SalesTransaction.Status.COMPLETED


class TestPackagingConsumptionOnSale:
    """Consolidated Task Tracker "Packaging material consumption
    tracking" (2026-11-07 scoped options, Option A): a sale of a
    finished good with a configured ProductPackaging mapping also
    deducts the mapped packaging, right alongside the finished good's
    own SALE_DEDUCTION."""

    @pytest.fixture
    def cup(self, branch):
        cup = Product.objects.create(
            name="16oz Cup", price="3.00", product_type=Product.ProductType.PACKAGING
        )
        Inventory.objects.create(branch=branch, product=cup, quantity_on_hand=50)
        return cup

    @pytest.fixture
    def packaged_product(self, product, cup):
        ProductPackaging.objects.create(
            finished_good=product, packaging_material=cup, quantity_per_unit="1"
        )
        return product

    def test_selling_a_mapped_product_deducts_its_packaging(
        self, cashier, branch, packaged_product, cup
    ):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, packaged_product.pk, 3)

        services.complete_sale_payment(draft, "CASH", "500.00")

        cup_inventory = Inventory.objects.get(branch=branch, product=cup)
        assert cup_inventory.quantity_on_hand == 47  # 50 - (1 x 3)

    def test_packaging_deduction_is_logged_as_its_own_movement_type(
        self, cashier, branch, packaged_product, cup
    ):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, packaged_product.pk, 2)

        services.complete_sale_payment(draft, "CASH", "500.00")

        movement = InventoryTransaction.objects.get(branch=branch, product=cup)
        assert movement.movement_type == InventoryTransaction.MovementType.PACKAGING_CONSUMPTION
        assert movement.quantity_change == -2

    def test_quantity_per_unit_scales_with_items_sold(self, cashier, branch, product, cup):
        """A product needing 2 of a packaging material per unit (e.g.
        a double-cup iced drink) deducts a multiple, not a flat amount."""
        ProductPackaging.objects.create(
            finished_good=product, packaging_material=cup, quantity_per_unit="2"
        )
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 3)

        services.complete_sale_payment(draft, "CASH", "500.00")

        cup_inventory = Inventory.objects.get(branch=branch, product=cup)
        assert cup_inventory.quantity_on_hand == 44  # 50 - (2 x 3)

    def test_selling_an_unmapped_product_does_not_touch_packaging_stock(
        self, cashier, branch, product, cup
    ):
        """No ProductPackaging row exists for `product` in this test --
        nothing should be guessed or deducted."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 3)

        services.complete_sale_payment(draft, "CASH", "500.00")

        cup_inventory = Inventory.objects.get(branch=branch, product=cup)
        assert cup_inventory.quantity_on_hand == 50  # unchanged
        assert not InventoryTransaction.objects.filter(branch=branch, product=cup).exists()

    def test_a_product_can_require_several_packaging_materials_at_once(
        self, cashier, branch, product, cup
    ):
        lid = Product.objects.create(
            name="Cup Lid", price="1.00", product_type=Product.ProductType.PACKAGING
        )
        Inventory.objects.create(branch=branch, product=lid, quantity_on_hand=50)
        ProductPackaging.objects.create(finished_good=product, packaging_material=cup)
        ProductPackaging.objects.create(finished_good=product, packaging_material=lid)

        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 2)
        services.complete_sale_payment(draft, "CASH", "500.00")

        assert Inventory.objects.get(branch=branch, product=cup).quantity_on_hand == 48
        assert Inventory.objects.get(branch=branch, product=lid).quantity_on_hand == 48

    def test_kahero_branch_sale_does_not_deduct_packaging_either(
        self, kahero_branch, packaged_product, cup
    ):
        """Same architectural rule as the finished-good deduction hook:
        a Kahero-imported branch's inventory is reconciled through the
        batch-import pipeline, not real-time POS sales, so packaging
        must not move there either."""
        role = Role.objects.create(name=Role.BRANCH_STAFF)
        cashier = User.objects.create_user(
            username="alangilan_cashier2",
            password="testpass123",
            role=role,
            branch=kahero_branch,
        )
        Inventory.objects.create(
            branch=kahero_branch, product=packaged_product, quantity_on_hand=10
        )
        Inventory.objects.create(branch=kahero_branch, product=cup, quantity_on_hand=50)
        draft = services.get_or_create_draft_transaction(cashier, kahero_branch)
        services.add_catalog_item(draft, packaged_product.pk, 3)

        services.complete_sale_payment(draft, "CASH", "500.00")

        cup_inventory = Inventory.objects.get(branch=kahero_branch, product=cup)
        assert cup_inventory.quantity_on_hand == 50  # unchanged


class TestPaymentView:
    def test_payment_page_loads_with_current_draft(self, unlocked_client, cashier, branch, product):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        response = unlocked_client.get(reverse("pos:payment"))
        assert response.status_code == 200
        assert b"Spanish Latte" in response.content

    def test_shows_discount_line_when_a_transaction_wide_discount_is_applied(
        self, unlocked_client, cashier, branch, product
    ):
        """Task #144 (client review, 2026-11-04): before this fix, the
        Payment screen showed only Subtotal and Total with no indication
        a discount had even been applied, let alone its percentage --
        unlike the Order Summary and receipt screens. A cashier
        reviewing the final amount before taking payment had no way to
        see why Total was lower than Subtotal."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.apply_transaction_discount(draft, "FAMILY", "PERCENT", "10")

        response = unlocked_client.get(reverse("pos:payment"))
        content = response.content.decode()
        assert "Discount" in content
        assert "(FAMILY - 10%)" in content

    def test_no_discount_line_when_no_discount_is_applied(
        self, unlocked_client, cashier, branch, product
    ):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        response = unlocked_client.get(reverse("pos:payment"))
        assert "Discount" not in response.content.decode()

    def test_shows_all_four_payment_modes(self, unlocked_client, cashier, branch, product):
        """Payment method reorganization: Cash, GCash, Debit/Credit Card,
        and Other Digital Banks are all shown as equal, top-level
        buttons -- one click each, no sub-menu and no free-text field."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        response = unlocked_client.get(reverse("pos:payment"))
        assert b"Cash" in response.content
        assert b"GCash" in response.content
        assert b"Debit/Credit Card" in response.content
        assert b"Other Digital Banks" in response.content

    def test_payment_methods_context_has_all_four_in_order(
        self, unlocked_client, cashier, branch, product
    ):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        response = unlocked_client.get(reverse("pos:payment"))
        values = [value for value, _ in response.context["payment_methods"]]
        assert values == ["CASH", "GCASH", "CARD", "OTHER_DIGITAL_BANKS"]

    def test_all_four_payment_methods_complete_successfully(
        self, unlocked_client, cashier, branch, product
    ):
        """End-to-end: every one of the four methods must be a valid,
        recordable payment method, not just a visible button."""
        for method in ["CASH", "GCASH", "CARD", "OTHER_DIGITAL_BANKS"]:
            draft = services.get_or_create_draft_transaction(cashier, branch)
            services.add_catalog_item(draft, product.pk, 1)
            draft.refresh_from_db()

            response = unlocked_client.post(
                reverse("pos:payment"),
                {"payment_method": method, "amount_tendered": str(draft.grand_total)},
            )
            assert response.status_code == 302

            draft.refresh_from_db()
            assert draft.status == SalesTransaction.Status.COMPLETED
            assert draft.payment_method == method

    def test_non_cash_payment_succeeds_via_the_view_with_no_amount_posted(
        self, unlocked_client, cashier, branch, product
    ):
        """End-to-end confirmation of the same gap-assessment fix: the
        view must not require amount_tendered for a non-cash mode either,
        matching the template's own js-driven relaxation of the field."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        response = unlocked_client.post(
            reverse("pos:payment"), {"payment_method": "GCASH", "amount_tendered": ""}
        )
        assert response.status_code == 302

        draft.refresh_from_db()
        assert draft.status == SalesTransaction.Status.COMPLETED
        assert draft.payment_method == "GCASH"
        assert draft.amount_tendered == draft.grand_total

    def test_shows_the_quick_amount_buttons(self, unlocked_client, cashier, branch, product):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        response = unlocked_client.get(reverse("pos:payment"))
        for expected in (b'data-amount="1"', b'data-amount="500"', b'data-amount="1000"'):
            assert expected in response.content

    def test_shows_the_grand_total_not_just_subtotal(
        self, unlocked_client, cashier, branch, product
    ):
        """Row 3 redesign: confirms the payment page displays
        grand_total (post transaction-discount) as the actual amount
        due, not just the raw subtotal."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.apply_transaction_discount(draft, "SD", "AMOUNT", "20.00")

        response = unlocked_client.get(reverse("pos:payment"))
        assert str(draft.grand_total).encode() in response.content

    def test_successful_payment_redirects_to_ordering_with_completion_flag(
        self, unlocked_client, cashier, branch, product
    ):
        """Row 3 redesign: successful payment now redirects back to the
        ordering screen (which auto-opens the Transaction Complete modal
        for this specific transaction), not to the standalone receipt
        page directly -- that page/URL still exists separately for
        later re-viewing or reprinting a past transaction."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        response = unlocked_client.post(
            reverse("pos:payment"), {"payment_method": "CASH", "amount_tendered": "200.00"}
        )
        assert response.status_code == 302
        assert response.url == reverse("pos:ordering")

        follow = unlocked_client.get(response.url)
        assert b'id="transactionCompleteModal"' in follow.content
        assert b"Spanish Latte" in follow.content

    def test_completion_modal_shows_the_discount_that_was_applied(
        self, unlocked_client, cashier, branch, product
    ):
        """Found 2026-11-08 testing the receipt printer flow: the
        Transaction Complete modal showed only Subtotal and Total, with
        no line explaining the gap between them -- so an SC/PWD discount
        silently disappeared from view right after payment, even though
        it was still correctly applied (grand_total already reflected
        it) and even though the standalone receipt.html page already
        shows this breakdown (task #48's BIR requirement). The modal
        must show the same discount line the pre-payment Order Summary
        and the standalone receipt page already show."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.apply_transaction_discount(
            draft, category="SC", discount_type="PERCENT", amount="20"
        )

        response = unlocked_client.post(
            reverse("pos:payment"), {"payment_method": "CASH", "amount_tendered": "200.00"}
        )
        assert response.status_code == 302

        follow = unlocked_client.get(response.url)
        content = follow.content.decode()
        assert "Discount" in content
        assert "-₱25.00" in content  # 20% of 125.00

    def test_completion_modal_does_not_reappear_on_a_page_refresh(
        self, unlocked_client, cashier, branch, product
    ):
        """The session flag is a genuine one-time signal -- a page
        refresh right after must not keep re-showing the modal for an
        old, already-acknowledged transaction."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        unlocked_client.post(
            reverse("pos:payment"), {"payment_method": "CASH", "amount_tendered": "200.00"}
        )

        first_load = unlocked_client.get(reverse("pos:ordering"))
        assert b'id="transactionCompleteModal"' in first_load.content

        second_load = unlocked_client.get(reverse("pos:ordering"))
        assert b'id="transactionCompleteModal"' not in second_load.content

    def test_print_css_isolates_the_modal_without_a_fixed_position_bug(
        self, unlocked_client, cashier, branch, product
    ):
        """Regression test for the "3 identical copies" print/PDF bug:
        the old @media print rule only used `visibility: hidden` on the
        rest of the page, which doesn't collapse layout height, while
        the modal itself kept Bootstrap's `position: fixed` -- a
        fixed-position element is redrawn on every paginated print
        page, so a tall (invisible) POS page produced that many
        identical printed copies of the receipt. The fix hides every
        other direct child of <body> with `display: none` (actually
        removing them from layout) and drops the modal's fixed
        positioning during print. This only checks the rule is present
        in the rendered page -- Django's test client can't execute
        real browser pagination -- so it guards against someone
        reverting to the old `visibility`-only approach by accident."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        unlocked_client.post(
            reverse("pos:payment"), {"payment_method": "CASH", "amount_tendered": "200.00"}
        )

        response = unlocked_client.get(reverse("pos:ordering"))

        # The fix: other direct children of <body> are actually removed
        # from layout (not just hidden), and the modal's fixed
        # positioning is dropped during print.
        assert b"body > *:not(#transactionCompleteModal) { display: none !important; }" in (
            response.content
        )
        assert b"position: static !important;" in response.content

        # The old buggy pattern must not come back: visibility alone
        # doesn't collapse layout height, which is what caused the
        # multi-page repeat in the first place.
        assert b"body * { visibility: hidden; }" not in response.content

    def test_insufficient_payment_shows_error_and_stays_on_page(
        self, unlocked_client, cashier, branch, product
    ):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)

        response = unlocked_client.post(
            reverse("pos:payment"), {"payment_method": "CASH", "amount_tendered": "10.00"}
        )
        assert response.status_code == 200
        assert b"less than the total" in response.content

        draft.refresh_from_db()
        assert draft.status == SalesTransaction.Status.DRAFT  # not completed


class TestReceiptView:
    def test_cashier_can_view_their_own_completed_receipt(
        self, unlocked_client, cashier, branch, product
    ):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.complete_sale_payment(draft, "CASH", "200.00")

        response = unlocked_client.get(reverse("pos:receipt", kwargs={"transaction_id": draft.pk}))
        assert response.status_code == 200
        assert b"Spanish Latte" in response.content

    def test_cannot_view_another_cashiers_receipt(self, unlocked_client, cashier, branch, product):
        other_cashier = User.objects.create_user(
            username="other_cashier", password="testpass123", role=cashier.role, branch=branch
        )
        other_draft = services.get_or_create_draft_transaction(other_cashier, branch)
        services.add_catalog_item(other_draft, product.pk, 1)
        services.complete_sale_payment(other_draft, "CASH", "200.00")

        response = unlocked_client.get(
            reverse("pos:receipt", kwargs={"transaction_id": other_draft.pk})
        )
        assert response.status_code == 404

    def test_cannot_view_a_still_draft_transaction_as_a_receipt(
        self, unlocked_client, cashier, branch, product
    ):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)  # never paid

        response = unlocked_client.get(reverse("pos:receipt", kwargs={"transaction_id": draft.pk}))
        assert response.status_code == 404

    def test_receipt_shows_vat_breakdown_for_an_ordinary_sale(
        self, unlocked_client, cashier, branch, product
    ):
        """Regression test (found via task #48's live demo dry-run): the
        receipt used to jump straight from Subtotal to Total with no VAT
        breakdown at all, even though SalesTransaction.vat_breakdown()
        already computed it correctly -- it just was never rendered."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.complete_sale_payment(draft, "CASH", "200.00")

        response = unlocked_client.get(reverse("pos:receipt", kwargs={"transaction_id": draft.pk}))
        assert response.status_code == 200
        assert b"VATable Sales" in response.content
        assert b"VAT (12%)" in response.content
        assert b"VAT-Exempt Sales" not in response.content
        vat_exclusive, vat_amount = draft.vat_breakdown(12)
        assert f"{vat_amount}".encode() in response.content
        assert f"{vat_exclusive}".encode() in response.content

    def test_receipt_shows_discount_line_for_an_ordinary_discount(
        self, unlocked_client, cashier, branch, product
    ):
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.apply_transaction_discount(draft, "FAMILY", "PERCENT", "10")
        services.complete_sale_payment(draft, "CASH", "200.00")

        response = unlocked_client.get(reverse("pos:receipt", kwargs={"transaction_id": draft.pk}))
        assert response.status_code == 200
        assert b"Discount" in response.content
        # Task #144 (client review, 2026-11-04): the percentage must be
        # shown alongside the category, not just the category code.
        assert b"(FAMILY - 10%)" in response.content
        # An ordinary discount (not SC2/PWD2) is still subject to VAT.
        assert b"VATable Sales" in response.content

    def test_receipt_shows_vat_exempt_sales_for_sc_pwd_discount(
        self, unlocked_client, cashier, branch, product
    ):
        """BIR rules make an SC2/PWD2-discounted sale wholly VAT-exempt
        (SalesTransaction.VAT_EXEMPT_DISCOUNT_CATEGORIES), not merely
        discounted -- the receipt must say so, not silently omit VAT."""
        draft = services.get_or_create_draft_transaction(cashier, branch)
        services.add_catalog_item(draft, product.pk, 1)
        services.apply_transaction_discount(draft, "SC2", "PERCENT", "20")
        services.complete_sale_payment(draft, "CASH", "200.00")

        response = unlocked_client.get(reverse("pos:receipt", kwargs={"transaction_id": draft.pk}))
        assert response.status_code == 200
        # Task #144 (client review, 2026-11-04): the percentage must be
        # shown alongside the category, not just the category code.
        assert b"(SC2 - 20%)" in response.content
        assert b"VAT-Exempt Sales" in response.content
        assert b"VATable Sales" not in response.content
        assert b"VAT (12%)" not in response.content


class TestCustomizeModalScrolling:
    """Regression test for the 2026-11-08 report: the product
    customization modal (#customizeModal) already had Bootstrap's
    `modal-dialog-scrollable` class, but a product with add-ons and a
    discount category selected still grew past the bottom of the
    screen with no way to reach the ADD button. Root cause: the
    modal's .modal-body/.modal-footer are wrapped in a <form> (needed
    for the POST submit), which breaks the flexbox chain
    `modal-dialog-scrollable` relies on -- the <form>, not .modal-body,
    became the flex item, and a flex item's default min-height:auto
    stops it (and everything inside it) from ever shrinking enough to
    let .modal-body's overflow-y:auto actually have something to
    scroll within. This only checks the fix's CSS rule is present in
    the rendered page -- Django's test client can't execute real
    browser layout -- so it guards against the fix being reverted or
    narrowed to only this one modal by accident."""

    def test_scrollable_modal_css_makes_the_form_part_of_the_flex_chain(self, unlocked_client):
        response = unlocked_client.get(reverse("pos:ordering"))
        content = response.content.decode()

        assert ".modal-dialog-scrollable .modal-content > form {" in content
        assert ".modal-dialog-scrollable .modal-content > form .modal-body {" in content
        assert "overflow-y: auto;" in content
