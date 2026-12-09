"""
Tests for scripts/backfill_recent_operations_gap.py and
scripts/remove_recent_operations_gap_backfill.py (demonstration-readiness
request, 2026-12-09): fills a RECENT gap (unlike
scripts/generate_demo_history.py's pre-tracking-era gap) with sales and
production that DOES count in Sales & Revenue / the Dashboard, run
through the real service layer so inventory moves exactly as it would
for a real sale/production run, and is exactly reversible.
"""

from datetime import date, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import Branch, Role, User
from apps.analytics import services as analytics_services
from apps.inventory.models import Inventory, InventoryTransaction, Product
from apps.pos.models import SalesItem, SalesTransaction
from apps.production import services as production_services
from apps.production.models import ProductionRecord

pytestmark = pytest.mark.django_db

GAP_START = date(2026, 12, 1)
GAP_END = date(2026, 12, 5)


@pytest.fixture
def seeded_real_data():
    """Real sales + production history in the 60-day lookback window
    just before GAP_START, across one native branch and one KaHero-fed
    branch -- enough for backfill_recent_operations_gap.py to compute a
    real daily average from, and to exercise its deliberate inclusion of
    a KaHero branch for sales without touching its inventory."""
    role_commissary, _ = Role.objects.get_or_create(name=Role.COMMISSARY_STAFF)
    role_branch, _ = Role.objects.get_or_create(name=Role.BRANCH_STAFF)
    commissary = Branch.objects.create(name="Commissary", code="COMMISSARY", is_commissary=True)
    native_branch = Branch.objects.create(name="Lipa City", code="LIPA")
    kahero_branch = Branch.objects.create(name="Alangilan", code="ALANGILAN", is_kahero_branch=True)
    staff = User.objects.create_user(username="commissary1", password="x", role=role_commissary)
    cashier = User.objects.create_user(
        username="cashier1", password="x", role=role_branch, branch=native_branch
    )

    flour = Product.objects.create(
        name="Flour (kg)", price="55.00", product_type=Product.ProductType.MATERIAL
    )
    Inventory.objects.create(branch=commissary, product=flour, quantity_on_hand=10000)
    cake = Product.objects.create(
        name="Chocolate Cake", price="140.00", product_type=Product.ProductType.FINISHED_GOOD
    )
    Inventory.objects.create(branch=native_branch, product=cake, quantity_on_hand=500)
    Inventory.objects.create(branch=kahero_branch, product=cake, quantity_on_hand=500)

    lookback_anchor = timezone.make_aware(
        timezone.datetime(GAP_START.year, GAP_START.month, GAP_START.day)
    )
    for i in range(1, 11):
        rec = production_services.record_production(
            commissary_staff=staff,
            product_id=cake.pk,
            quantity_produced=20,
            ingredient_rows=[{"material_id": flour.pk, "quantity_used": 5}],
        )
        ProductionRecord.objects.filter(pk=rec.pk).update(
            created_at=lookback_anchor - timedelta(days=5 * i)
        )

        for branch in (native_branch, kahero_branch):
            txn = SalesTransaction.objects.create(
                branch=branch,
                cashier=cashier,
                status=SalesTransaction.Status.COMPLETED,
                payment_method="CASH",
            )
            SalesItem.objects.create(transaction=txn, product=cake, unit_price="140.00", quantity=3)
            txn.refresh_from_db()
            txn.amount_tendered = txn.grand_total
            txn.save()
            ts = lookback_anchor - timedelta(days=5 * i)
            SalesTransaction.objects.filter(pk=txn.pk).update(created_at=ts, completed_at=ts)

    return native_branch, kahero_branch, commissary, cake, flour


class TestBackfillRecentOperationsGap:
    def test_generates_rows_scaled_from_real_averages_without_touching_real_data(
        self, seeded_real_data, tmp_path, monkeypatch
    ):
        import scripts.backfill_recent_operations_gap as backfill

        monkeypatch.setattr(backfill, "MANIFEST_PATH", tmp_path / "manifest.json")
        native_branch, kahero_branch, commissary, cake, flour = seeded_real_data

        backfill.run(dry_run=True, start=GAP_START, end=GAP_END)  # must not write anything
        assert not SalesTransaction.objects.filter(
            cashier__username=User.RECENT_GAP_BACKFILL_USERNAME
        ).exists()

        real_production_count = ProductionRecord.objects.count()
        real_sales_count = SalesTransaction.objects.count()

        backfill.run(dry_run=False, start=GAP_START, end=GAP_END)

        backfill_user = User.objects.get(username=User.RECENT_GAP_BACKFILL_USERNAME)
        sales = SalesTransaction.objects.filter(cashier=backfill_user)
        production = ProductionRecord.objects.filter(commissary_staff=backfill_user)

        assert sales.count() > 0
        assert production.count() > 0

        earliest_sale = sales.order_by("completed_at").first()
        latest_sale = sales.order_by("-completed_at").first()
        assert earliest_sale.completed_at.date() >= GAP_START
        assert latest_sale.completed_at.date() <= GAP_END

        # Real rows (10 production, 20 sales from the fixture) untouched.
        assert ProductionRecord.objects.exclude(commissary_staff=backfill_user).count() == (
            real_production_count
        )
        assert SalesTransaction.objects.exclude(cashier=backfill_user).count() == real_sales_count

        # Re-running doesn't duplicate the dedicated account.
        backfill.run(dry_run=False, start=GAP_START, end=GAP_END)
        assert User.objects.filter(username=User.RECENT_GAP_BACKFILL_USERNAME).count() == 1

    def test_counts_in_sales_revenue_unlike_the_pre_tracking_demo_data(
        self, seeded_real_data, tmp_path, monkeypatch
    ):
        """The whole point of this script, as opposed to
        generate_demo_history.py: these rows MUST show up in Sales &
        Revenue, not be excluded."""
        import scripts.backfill_recent_operations_gap as backfill

        monkeypatch.setattr(backfill, "MANIFEST_PATH", tmp_path / "manifest.json")
        native_branch, _kahero, _commissary, _cake, _flour = seeded_real_data

        backfill.run(dry_run=False, start=GAP_START, end=GAP_END)

        summary = analytics_services.get_sales_summary(
            branch=native_branch, date_from=GAP_START, date_to=GAP_END
        )
        assert summary["total_revenue"] > 0
        assert summary["total_transactions"] > 0

    def test_kahero_branch_sales_created_but_inventory_untouched(
        self, seeded_real_data, tmp_path, monkeypatch
    ):
        """Alangilan is deliberately included for sales (client decision,
        2026-12-09) but complete_sale_payment already skips its inventory
        deduction hook on its own -- this just confirms that existing
        architecture is what actually protects its stock here, with no
        special-casing needed in this script."""
        import scripts.backfill_recent_operations_gap as backfill

        monkeypatch.setattr(backfill, "MANIFEST_PATH", tmp_path / "manifest.json")
        _native, kahero_branch, _commissary, cake, _flour = seeded_real_data

        inventory_before = Inventory.objects.get(branch=kahero_branch, product=cake)
        qty_before = inventory_before.quantity_on_hand

        backfill.run(dry_run=False, start=GAP_START, end=GAP_END)

        backfill_user = User.objects.get(username=User.RECENT_GAP_BACKFILL_USERNAME)
        assert SalesTransaction.objects.filter(cashier=backfill_user, branch=kahero_branch).exists()

        inventory_before.refresh_from_db()
        assert inventory_before.quantity_on_hand == qty_before
        assert not InventoryTransaction.objects.filter(
            branch=kahero_branch, related_sales_item__transaction__cashier=backfill_user
        ).exists()


class TestRemoveRecentOperationsGapBackfill:
    def test_removal_undoes_generation_and_inventory_exactly(
        self, seeded_real_data, tmp_path, monkeypatch
    ):
        import scripts.backfill_recent_operations_gap as backfill
        import scripts.remove_recent_operations_gap_backfill as remove_backfill

        manifest_path = tmp_path / "manifest.json"
        monkeypatch.setattr(backfill, "MANIFEST_PATH", manifest_path)
        monkeypatch.setattr(remove_backfill, "MANIFEST_PATH", manifest_path)
        native_branch, _kahero, commissary, cake, flour = seeded_real_data

        real_production_count = ProductionRecord.objects.count()
        real_sales_count = SalesTransaction.objects.count()
        branch_inventory_before = Inventory.objects.get(
            branch=native_branch, product=cake
        ).quantity_on_hand
        material_inventory_before = Inventory.objects.get(
            branch=commissary, product=flour
        ).quantity_on_hand
        finished_good_inventory_before = Inventory.objects.get(
            branch=commissary, product=cake
        ).quantity_on_hand

        backfill.run(dry_run=False, start=GAP_START, end=GAP_END)
        assert ProductionRecord.objects.count() > real_production_count
        assert SalesTransaction.objects.count() > real_sales_count
        assert User.objects.filter(username=User.RECENT_GAP_BACKFILL_USERNAME).exists()

        remove_backfill.run()

        assert ProductionRecord.objects.count() == real_production_count
        assert SalesTransaction.objects.count() == real_sales_count
        assert not User.objects.filter(username=User.RECENT_GAP_BACKFILL_USERNAME).exists()
        assert not manifest_path.exists()

        assert (
            Inventory.objects.get(branch=native_branch, product=cake).quantity_on_hand
            == branch_inventory_before
        )
        assert (
            Inventory.objects.get(branch=commissary, product=flour).quantity_on_hand
            == material_inventory_before
        )
        assert (
            Inventory.objects.get(branch=commissary, product=cake).quantity_on_hand
            == finished_good_inventory_before
        )

    def test_no_manifest_is_a_no_op(self, tmp_path, monkeypatch):
        import scripts.remove_recent_operations_gap_backfill as remove_backfill

        monkeypatch.setattr(remove_backfill, "MANIFEST_PATH", tmp_path / "missing.json")
        remove_backfill.run()  # must not raise


class TestDisplayNameLabel:
    def test_backfill_account_is_quietly_labeled(self):
        role, _ = Role.objects.get_or_create(name=Role.OWNER_ADMIN)
        user = User.objects.create_user(
            username=User.RECENT_GAP_BACKFILL_USERNAME, role=role, first_name="irrelevant"
        )
        assert user.display_name == "Backfill"
