"""
Tests for scripts/seed_alangilan_forecast_sample.py and
scripts/remove_alangilan_forecast_sample.py (items #67/#68, 2026-12-14):
the generator that closes Alangilan's per-product sales gap for the
three representative volume-tier products, and its exact-undo removal
script.
"""

import re
from datetime import datetime, time, timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import Branch, Role, User
from apps.forecasting.ml.data_prep import build_daily_sales_series, has_sufficient_history
from apps.inventory.models import Product
from apps.pos.models import SalesItem, SalesTransaction
from scripts import remove_alangilan_forecast_sample, seed_alangilan_forecast_sample as seed_mod

pytestmark = pytest.mark.django_db


REP_PRODUCT_NAMES = seed_mod.REPRESENTATIVE_PRODUCT_NAMES
WINDOW_START = seed_mod.WINDOW_START
WINDOW_END = seed_mod.WINDOW_END


def _aware(d, hour=12):
    return timezone.make_aware(datetime.combine(d, time(hour, 0)))


@pytest.fixture
def seeded_three_branches():
    """Batangas/Lipa with real historical-import revenue AND real
    per-product synthetic sales for the three representative products
    (standing in for seed_sample_operations_data.py's own 90-day seed);
    Alangilan with real historical-import revenue ONLY -- no per-product
    data at all, matching its real, pre-this-script state."""
    role_branch, _ = Role.objects.get_or_create(name=Role.BRANCH_STAFF)
    batangas = Branch.objects.create(name="Batangas City", code="BATANGAS")
    lipa = Branch.objects.create(name="Lipa City", code="LIPA")
    alangilan = Branch.objects.create(name="Alangilan", code="ALANGILAN", is_kahero_branch=True)

    products = {}
    for tier, name in REP_PRODUCT_NAMES.items():
        products[tier] = Product.objects.create(
            name=name,
            price="100.00",
            product_type=Product.ProductType.FINISHED_GOOD,
            is_active=True,
        )

    importers = {}
    for branch in (batangas, lipa, alangilan):
        importers[branch.code] = User.objects.create_user(
            username=f"historical_import_{branch.code.lower()}",
            role=role_branch,
            branch=branch,
            is_active=False,
        )

    # Real aggregate revenue rows (product=None), every day of the
    # window, at all three branches -- same shape as the real
    # import_branch_sales_history.py backfill. Alangilan's revenue is
    # deliberately set between Batangas's and Lipa's, same as the real
    # data this script was designed against.
    daily_revenue = {"BATANGAS": 9800, "LIPA": 4200, "ALANGILAN": 7600}
    current = WINDOW_START
    while current <= WINDOW_END:
        for branch in (batangas, lipa, alangilan):
            txn = SalesTransaction.objects.create(
                branch=branch,
                cashier=importers[branch.code],
                status=SalesTransaction.Status.COMPLETED,
                payment_method=SalesTransaction.PaymentMethod.CASH,
            )
            SalesItem.objects.create(
                transaction=txn,
                product=None,
                custom_name="Daily Sales (Imported)",
                unit_price=daily_revenue[branch.code],
                quantity=1,
            )
            when = _aware(current)
            SalesTransaction.objects.filter(pk=txn.pk).update(created_at=when, completed_at=when)
        current += timedelta(days=1)

    # Real per-product synthetic sales at Batangas/Lipa only -- one sale
    # every day of the window for every representative product, standing
    # in for seed_sample_operations_data.py's own output.
    native_cashier = User.objects.create_user(
        username="cashier_native", role=role_branch, branch=batangas
    )
    current = WINDOW_START
    while current <= WINDOW_END:
        for branch in (batangas, lipa):
            for product in products.values():
                txn = SalesTransaction.objects.create(
                    branch=branch,
                    cashier=native_cashier,
                    status=SalesTransaction.Status.COMPLETED,
                    payment_method=SalesTransaction.PaymentMethod.CASH,
                )
                SalesItem.objects.create(
                    transaction=txn, product=product, unit_price=product.price, quantity=2
                )
                when = _aware(current)
                SalesTransaction.objects.filter(pk=txn.pk).update(
                    created_at=when, completed_at=when
                )
        current += timedelta(days=1)

    return {
        "batangas": batangas,
        "lipa": lipa,
        "alangilan": alangilan,
        "products": products,
    }


@pytest.fixture(autouse=True)
def _isolated_manifest_path(tmp_path, monkeypatch):
    """Redirects MANIFEST_PATH to a per-test tmp_path file -- same
    convention scripts/tests/test_generate_demo_history.py already uses.
    Without this, every test in this module would read/write/delete the
    SAME real file on disk
    (scripts/alangilan_forecast_sample_manifest.json) that a real
    `python manage.py shell -c "...run(dry_run=False)"` invocation also
    uses, so a test run could silently delete a real manifest sitting in
    a developer's working tree (this bit once during this script's own
    development -- a live dev-database run's manifest was deleted by
    this test module's own removal test, because autouse wasn't applied
    yet and the path was never monkeypatched)."""
    manifest_path = tmp_path / "alangilan_forecast_sample_manifest.json"
    monkeypatch.setattr(seed_mod, "MANIFEST_PATH", manifest_path)
    monkeypatch.setattr(remove_alangilan_forecast_sample, "MANIFEST_PATH", manifest_path)


class TestAlangilanHasNoPerProductDataBeforeSeeding:
    def test_alangilan_has_zero_product_linked_sales_items(self, seeded_three_branches):
        alangilan = seeded_three_branches["alangilan"]
        assert (
            SalesItem.objects.filter(transaction__branch=alangilan, product__isnull=False).count()
            == 0
        )


class TestDryRunMakesNoChanges:
    def test_dry_run_creates_no_rows_and_no_bot_account(self, seeded_three_branches):
        before_txn = SalesTransaction.objects.count()
        before_item = SalesItem.objects.count()

        seed_mod.run(dry_run=True)

        assert SalesTransaction.objects.count() == before_txn
        assert SalesItem.objects.count() == before_item
        assert not User.objects.filter(username=User.ALANGILAN_FORECAST_SAMPLE_USERNAME).exists()
        assert not seed_mod.MANIFEST_PATH.exists()


class TestLiveRunScopeAndEffect:
    def test_only_creates_rows_at_alangilan_for_the_bot_account(self, seeded_three_branches):
        alangilan = seeded_three_branches["alangilan"]
        batangas = seeded_three_branches["batangas"]
        lipa = seeded_three_branches["lipa"]
        before_batangas = SalesTransaction.objects.filter(branch=batangas).count()
        before_lipa = SalesTransaction.objects.filter(branch=lipa).count()

        seed_mod.run(dry_run=False)

        bot = User.objects.get(username=User.ALANGILAN_FORECAST_SAMPLE_USERNAME)
        created = SalesTransaction.objects.filter(cashier=bot)
        assert created.exists()
        assert all(txn.branch_id == alangilan.pk for txn in created)
        # Nothing was added to the two native branches by this script.
        assert SalesTransaction.objects.filter(branch=batangas).count() == before_batangas
        assert SalesTransaction.objects.filter(branch=lipa).count() == before_lipa

    def test_never_touches_the_real_historical_import_rows(self, seeded_three_branches):
        alangilan = seeded_three_branches["alangilan"]
        real_before = list(
            SalesItem.objects.filter(
                transaction__branch=alangilan,
                transaction__cashier__username="historical_import_alangilan",
            ).values_list("pk", "quantity", "unit_price")
        )

        seed_mod.run(dry_run=False)

        real_after = list(
            SalesItem.objects.filter(
                transaction__branch=alangilan,
                transaction__cashier__username="historical_import_alangilan",
            ).values_list("pk", "quantity", "unit_price")
        )
        assert real_before == real_after

    def test_representative_products_become_forecast_eligible_at_alangilan(
        self, seeded_three_branches
    ):
        alangilan = seeded_three_branches["alangilan"]
        products = seeded_three_branches["products"]

        seed_mod.run(dry_run=False)

        for product in products.values():
            series = build_daily_sales_series(alangilan, product, days_history=365)
            assert has_sufficient_history(
                series
            ), f"{product.name} still has insufficient history at Alangilan after seeding"

    def test_writes_a_removal_manifest(self, seeded_three_branches):
        seed_mod.run(dry_run=False)
        assert seed_mod.MANIFEST_PATH.exists()


class TestIdempotency:
    def test_second_run_skips_without_duplicating(self, seeded_three_branches):
        seed_mod.run(dry_run=False)
        after_first = SalesTransaction.objects.count()

        seed_mod.run(dry_run=False)
        after_second = SalesTransaction.objects.count()

        assert after_first == after_second


class TestMissingRepresentativeProduct:
    def test_raises_a_clear_error_if_a_representative_product_is_missing(
        self, seeded_three_branches
    ):
        # Renamed rather than deleted -- SalesItem.product is a PROTECT
        # FK, so the real-world case this guards against (the catalog
        # changed and the name no longer matches) is better modeled by
        # renaming than by trying to delete a referenced row.
        Product.objects.filter(name=REP_PRODUCT_NAMES["low"]).update(
            name="Some Other Product Entirely"
        )
        with pytest.raises(RuntimeError, match=re.escape(REP_PRODUCT_NAMES["low"])):
            seed_mod.run(dry_run=True)


class TestRemoval:
    def test_removal_restores_exact_pre_seed_state(self, seeded_three_branches):
        before_txn_count = SalesTransaction.objects.count()
        before_item_count = SalesItem.objects.count()

        seed_mod.run(dry_run=False)
        assert SalesTransaction.objects.count() > before_txn_count

        remove_alangilan_forecast_sample.run()

        assert SalesTransaction.objects.count() == before_txn_count
        assert SalesItem.objects.count() == before_item_count
        assert not User.objects.filter(username=User.ALANGILAN_FORECAST_SAMPLE_USERNAME).exists()
        assert not seed_mod.MANIFEST_PATH.exists()

    def test_removal_with_no_manifest_is_a_safe_no_op(self):
        assert not seed_mod.MANIFEST_PATH.exists()
        remove_alangilan_forecast_sample.run()  # should not raise
