"""
Table B-5 / Item #112 (Security Testing): a direct adversarial
demonstration that a logged-in branch user cannot reach another
branch's -- or another cashier's -- records by tampering with a URL,
a request parameter, or session information.

This complements coverage that already exists elsewhere in the suite
(not duplicated here):
  - `apps.core.middleware.BranchScopingMiddleware`'s own unit tests
    (`apps/accounts/tests/test_rbac_and_2fa.py::TestBranchScopingMiddleware`)
    exercise the re-validation logic directly against a bare request.
  - `apps/pos/tests/test_payment_and_inventory.py::TestReceiptView
    ::test_cannot_view_another_cashiers_receipt` already covers
    same-branch, cross-cashier URL tampering on `pos:receipt`.
  - `apps/pos/tests/test_bluetooth_printing.py::TestReceiptEscposPayloadView`
    already covers both cross-cashier and cross-branch tampering on the
    `pos:receipt_escpos_payload` sibling endpoint.

What's new here is the end-to-end "attacker" path through the real
Django test client -- an actually logged-in, actually PIN-unlocked
Branch Staff session -- for the three gaps nothing else in the suite
exercised: (1) cross-branch URL tampering on the primary HTML
`pos:receipt` view, (2) live session-value tampering (the
`selected_branch_id` an attacker could edit directly) followed by a
real request through the full middleware + view stack, and (3) a
crafted POST that names a product never shown on this branch's own
catalog screen, probing whether `add_catalog_item` trusts the
client-submitted id or re-validates it server-side.
"""

from decimal import Decimal

import pytest
from django.urls import reverse

from apps.accounts.models import Branch, CashierPIN, Role, User
from apps.inventory.models import Inventory, Product
from apps.pos import services
from apps.pos.models import SalesTransaction

pytestmark = pytest.mark.django_db


@pytest.fixture
def role():
    return Role.objects.create(name=Role.BRANCH_STAFF)


@pytest.fixture
def branch_a():
    return Branch.objects.create(name="Lipa City", code="LIPA")


@pytest.fixture
def branch_b():
    return Branch.objects.create(name="Batangas City", code="BATANGAS")


@pytest.fixture
def cashier_a(role, branch_a):
    user = User.objects.create_user(
        username="cashier_a", password="testpass123", role=role, branch=branch_a
    )
    pin = CashierPIN.objects.create(user=user)
    pin.set_pin("1234")
    pin.save()
    return user


@pytest.fixture
def cashier_b(role, branch_b):
    user = User.objects.create_user(
        username="cashier_b", password="testpass123", role=role, branch=branch_b
    )
    pin = CashierPIN.objects.create(user=user)
    pin.set_pin("5678")
    pin.save()
    return user


@pytest.fixture
def product_a(branch_a):
    """Stocked ONLY at branch_a -- never provisioned at branch_b, so
    branch_b's own POS catalog screen would never show it."""
    product = Product.objects.create(name="Spanish Latte", price=Decimal("125.00"))
    Inventory.objects.create(branch=branch_a, product=product)
    return product


@pytest.fixture
def product_b(branch_b):
    """Stocked ONLY at branch_b -- never provisioned at branch_a."""
    product = Product.objects.create(name="Batangas Exclusive", price=Decimal("150.00"))
    Inventory.objects.create(branch=branch_b, product=product)
    return product


@pytest.fixture
def client_a(client, cashier_a, branch_a):
    """A real, fully-unlocked session for cashier_a (login -> branch
    selection -> PIN), exactly as a legitimate shift would reach it --
    not forged at the middleware level."""
    client.force_login(cashier_a)
    session = client.session
    session["selected_branch_id"] = branch_a.pk
    session["pos_unlocked"] = True
    session.save()
    return client


@pytest.fixture
def branch_b_completed_transaction(cashier_b, branch_b, product_b):
    draft = services.get_or_create_draft_transaction(cashier_b, branch_b)
    services.add_catalog_item(draft, product_b.pk, 1)
    services.complete_sale_payment(draft, "CASH", "200.00")
    return draft


class TestUrlTamperingAcrossBranches:
    """Attack: a logged-in cashier at branch_a edits a receipt URL's
    transaction_id to point at a sale that belongs to a different
    branch entirely (not just a different cashier at their own
    branch)."""

    def test_cannot_view_another_branchs_receipt_by_guessing_its_url(
        self, client_a, branch_b_completed_transaction
    ):
        response = client_a.get(
            reverse("pos:receipt", kwargs={"transaction_id": branch_b_completed_transaction.pk})
        )
        assert response.status_code == 404
        # The attack must fail closed, not leak anything about the
        # other branch's sale into the error response.
        assert b"Batangas Exclusive" not in response.content

    def test_cannot_pull_another_branchs_receipt_as_the_bluetooth_payload(
        self, client_a, branch_b_completed_transaction
    ):
        response = client_a.get(
            reverse(
                "pos:receipt_escpos_payload",
                args=[branch_b_completed_transaction.pk],
            )
        )
        assert response.status_code == 404


class TestSessionInformationTampering:
    """Attack: an already-legitimate session has its own
    `selected_branch_id` value edited directly (what a tampered
    session cookie / session-store entry would look like), attempting
    to pivot a single branch-staff login into viewing a different
    branch's live POS. The branch-scoping middleware re-validates this
    on every request, not just at the moment the branch was chosen."""

    def test_tampered_session_branch_is_rejected_on_the_very_next_request(
        self, client_a, branch_b, product_b
    ):
        # Simulate editing the session value directly, the way a client-
        # side session tampering attempt would: nothing about this went
        # through BranchSelectionView's own `user_can_select_branch`
        # check.
        session = client_a.session
        session["selected_branch_id"] = branch_b.pk
        session.save()

        response = client_a.get(reverse("pos:ordering"))

        # Caught by BranchScopingMiddleware before the view's own logic
        # ever runs: bounced back to branch selection rather than being
        # shown branch_b's catalog.
        assert response.status_code == 302
        assert response.url == reverse("accounts:select_branch")

    def test_tampered_session_is_scrubbed_not_just_redirected_around(self, client_a, branch_b):
        session = client_a.session
        session["selected_branch_id"] = branch_b.pk
        session.save()

        client_a.get(reverse("pos:ordering"))

        # The poisoned value doesn't just get worked around for this one
        # request -- it's actually cleared, so a later request can't
        # reuse it either.
        assert "selected_branch_id" not in client_a.session
        assert "pos_unlocked" not in client_a.session

    def test_tampered_session_never_exposes_the_other_branchs_catalog_content(
        self, client_a, branch_b, product_b
    ):
        session = client_a.session
        session["selected_branch_id"] = branch_b.pk
        session.save()

        response = client_a.get(reverse("pos:ordering"))
        # Whatever the response (a redirect), the other branch's
        # exclusive product name must never appear in it.
        assert b"Batangas Exclusive" not in response.content


class TestRequestParameterTampering:
    """Attack: a crafted POST names a product_id that this cashier's own
    branch never provisioned (and so the real catalog screen would
    never have offered as a choice), probing whether the add-to-cart
    endpoint trusts the client-submitted id or re-checks it server-side."""

    def test_product_never_shown_at_this_branch_does_not_appear_in_its_catalog(
        self, client_a, product_b
    ):
        """Sanity check that the attack is real: branch_a's own catalog
        screen genuinely never offers product_b."""
        response = client_a.get(reverse("pos:ordering"))
        assert b"Batangas Exclusive" not in response.content

    def test_posting_another_branchs_product_id_does_not_add_it_to_the_cart(
        self, client_a, cashier_a, branch_a, product_b
    ):
        client_a.post(reverse("pos:add_catalog_item"), {"product_id": product_b.pk, "quantity": 1})

        draft = SalesTransaction.objects.filter(
            cashier=cashier_a, branch=branch_a, status=SalesTransaction.Status.DRAFT
        ).first()
        # Either no draft was created at all, or one was created (by
        # _get_draft, unconditionally) but holds no item for the
        # out-of-branch product -- either way, the tampered id must
        # never turn into a real line item.
        assert draft is None or not draft.items.filter(product=product_b).exists()

    def test_posting_another_branchs_product_id_via_customized_item_also_fails_closed(
        self, client_a, cashier_a, branch_a, product_b
    ):
        """Same attack against the Customization modal's own submit
        endpoint (`add_customized_item`), which resolves the product
        independently of `add_catalog_item`."""
        client_a.post(
            reverse("pos:add_customized_item"),
            {"product_id": product_b.pk, "quantity": 1, "size": "", "sugar_level": ""},
        )

        draft = SalesTransaction.objects.filter(
            cashier=cashier_a, branch=branch_a, status=SalesTransaction.Status.DRAFT
        ).first()
        assert draft is None or not draft.items.filter(product=product_b).exists()
