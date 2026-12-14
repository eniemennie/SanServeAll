"""
Tests for scripts/seed_sample_operations_data.py's branch-scoping logic.

Focused narrowly on _native_branches(), not the full 90-day seeding
flow (expensive to run -- exercised manually, same convention as
scripts/generate_stress_test_data.py's own test module notes).

Regression (2026-12-13): EXCLUDED_BRANCH_CODES was {"TEST"}, which
never matched any branch's actual code in a real sandbox database
("Test Branch" is coded "TESTBR", not "TEST"; "Accuracy Report Test
Branch" is coded "ACCRPT"; a leftover _LoadTestBranch row had a blank
code). The exclusion silently did nothing, and a real run wrote
~1,300 fake sales transactions onto each of those three placeholder
branches before this was caught and rolled back via
remove_sample_operations_data.py's pk-floor-based undo.
"""

import pytest

from apps.accounts.models import Branch
from apps.inventory.models import Inventory, InventoryTransaction, Product
from apps.inventory.services import find_ledger_discrepancies

pytestmark = pytest.mark.django_db


class TestNativeBranches:
    def test_excludes_kahero_commissary_and_known_test_placeholder_branches(self):
        from scripts.seed_sample_operations_data import _native_branches

        batangas = Branch.objects.create(name="Batangas City", code="BATANGAS")
        lipa = Branch.objects.create(name="Lipa City", code="LIPA")
        Branch.objects.create(name="Alangilan", code="ALANGILAN", is_kahero_branch=True)
        Branch.objects.create(name="Commissary", code="COMMISSARY", is_commissary=True)
        Branch.objects.create(name="Test Branch", code="TESTBR")
        Branch.objects.create(name="Accuracy Report Test Branch", code="ACCRPT")
        Branch.objects.create(name="_LoadTestBranch", code="")

        native = _native_branches()
        native_ids = {b.pk for b in native}

        assert native_ids == {batangas.pk, lipa.pk}

    def test_a_blank_branch_code_is_excluded_even_if_not_listed_by_name(self):
        """Second line of defense: any branch with a blank code is
        excluded, not just the two codes named in EXCLUDED_BRANCH_CODES
        -- a real branch created by seed_demo_data.py always has a
        non-blank code, so a blank one is never a real operating
        location."""
        from scripts.seed_sample_operations_data import _native_branches

        Branch.objects.create(name="Some Leftover Branch", code="")

        assert _native_branches() == []


class TestEnsureStartingInventoryLogsAnOpeningBalance:
    """Regression (item #114's dashboard-vs-database verification,
    2026-12-14): find_ledger_discrepancies() flagged every single row
    ensure_starting_inventory() creates, each off by exactly its own
    seeded quantity_on_hand (400/200/5000) -- the opening balance was
    written directly with no matching InventoryTransaction, unlike every
    other write in this script. Confirms the fix: each created row now
    has a matching MANUAL_ADJUSTMENT transaction, and the ledger
    reconciles exactly."""

    @pytest.fixture
    def branches_and_products(self):
        batangas = Branch.objects.create(name="Batangas City", code="BATANGAS")
        lipa = Branch.objects.create(name="Lipa City", code="LIPA")
        commissary = Branch.objects.create(name="Commissary", code="COMMISSARY", is_commissary=True)
        cake = Product.objects.create(
            name="Chocolate Cake", price="140.00", product_type=Product.ProductType.FINISHED_GOOD
        )
        flour = Product.objects.create(
            name="Flour (kg)", price="55.00", product_type=Product.ProductType.MATERIAL
        )
        return {
            "batangas": batangas,
            "lipa": lipa,
            "commissary": commissary,
            "cake": cake,
            "flour": flour,
        }

    def test_ledger_reconciles_exactly_after_seeding(self, branches_and_products):
        from scripts.seed_sample_operations_data import ensure_starting_inventory

        ensure_starting_inventory(
            cashiers=[], commissary_branch=branches_and_products["commissary"]
        )

        assert find_ledger_discrepancies() == []

    def test_each_created_row_has_a_matching_opening_balance_transaction(
        self, branches_and_products
    ):
        from scripts.seed_sample_operations_data import ensure_starting_inventory

        ensure_starting_inventory(
            cashiers=[], commissary_branch=branches_and_products["commissary"]
        )

        batangas_cake = Inventory.objects.get(
            branch=branches_and_products["batangas"], product=branches_and_products["cake"]
        )
        assert batangas_cake.quantity_on_hand == 400
        tx = InventoryTransaction.objects.get(
            branch=branches_and_products["batangas"], product=branches_and_products["cake"]
        )
        assert tx.movement_type == InventoryTransaction.MovementType.MANUAL_ADJUSTMENT
        assert tx.quantity_change == 400

        commissary_flour = Inventory.objects.get(
            branch=branches_and_products["commissary"], product=branches_and_products["flour"]
        )
        assert commissary_flour.quantity_on_hand == 5000
        flour_tx = InventoryTransaction.objects.get(
            branch=branches_and_products["commissary"], product=branches_and_products["flour"]
        )
        assert flour_tx.quantity_change == 5000

    def test_does_not_duplicate_the_transaction_on_a_second_run(self, branches_and_products):
        """get_or_create only creates once -- the opening-balance
        transaction must only ever be logged on that first creation, not
        re-logged (and re-inflating the ledger) on a repeat run against
        an already-seeded database."""
        from scripts.seed_sample_operations_data import ensure_starting_inventory

        ensure_starting_inventory(
            cashiers=[], commissary_branch=branches_and_products["commissary"]
        )
        ensure_starting_inventory(
            cashiers=[], commissary_branch=branches_and_products["commissary"]
        )

        batangas_cake = Inventory.objects.get(
            branch=branches_and_products["batangas"], product=branches_and_products["cake"]
        )
        assert batangas_cake.quantity_on_hand == 400  # untouched by the second run
        assert (
            InventoryTransaction.objects.filter(
                branch=branches_and_products["batangas"], product=branches_and_products["cake"]
            ).count()
            == 1
        )
        assert find_ledger_discrepancies() == []
