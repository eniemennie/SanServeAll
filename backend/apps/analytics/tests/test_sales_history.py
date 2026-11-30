"""
Tests for the Sales History view (backend gap assessment: "add a
filterable sales-history view (branch/cashier/date)").
"""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Branch, Role, User
from apps.analytics import services
from apps.inventory.models import Product
from apps.pos.models import SalesItem, SalesTransaction
from conftest import verify_otp_for_client

pytestmark = pytest.mark.django_db


@pytest.fixture
def branches():
    return {
        "batangas": Branch.objects.create(name="Batangas City", code="BATANGAS"),
        "lipa": Branch.objects.create(name="Lipa City", code="LIPA"),
    }


@pytest.fixture
def cashiers(branches):
    role = Role.objects.create(name=Role.BRANCH_STAFF)
    return {
        "alex": User.objects.create_user(
            username="alex", password="x", role=role, branch=branches["batangas"]
        ),
        "bea": User.objects.create_user(
            username="bea", password="x", role=role, branch=branches["lipa"]
        ),
    }


@pytest.fixture
def owner():
    role = Role.objects.create(name=Role.OWNER_ADMIN)
    return User.objects.create_user(username="owner1", password="testpass123", role=role)


@pytest.fixture
def owner_client(client, owner):
    client.force_login(owner)
    verify_otp_for_client(client, owner)
    return client


@pytest.fixture
def latte():
    return Product.objects.create(name="Spanish Latte", price="125.00")


def _sale(branch, cashier, product, status=SalesTransaction.Status.COMPLETED, when=None):
    transaction = SalesTransaction.objects.create(
        branch=branch,
        cashier=cashier,
        status=status,
        payment_method="CASH",
        completed_at=when or timezone.now(),
    )
    SalesItem.objects.create(
        transaction=transaction, product=product, unit_price="125.00", quantity=1
    )
    return transaction


class TestGetSalesHistoryService:
    def test_only_completed_transactions_are_included(self, branches, cashiers, latte):
        completed = _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], cashiers["alex"], latte, status=SalesTransaction.Status.DRAFT)
        _sale(branches["batangas"], cashiers["alex"], latte, status=SalesTransaction.Status.VOIDED)

        results = list(services.get_sales_history())
        assert results == [completed]

    def test_filters_by_branch(self, branches, cashiers, latte):
        in_batangas = _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["lipa"], cashiers["bea"], latte)

        results = list(services.get_sales_history(branch=branches["batangas"]))
        assert results == [in_batangas]

    def test_filters_by_cashier(self, branches, cashiers, latte):
        alex_sale = _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["lipa"], cashiers["bea"], latte)

        results = list(services.get_sales_history(cashier_id=cashiers["alex"].pk))
        assert results == [alex_sale]

    def test_excludes_the_synthetic_backfill_bots_own_rows(self, branches, cashiers, latte):
        """Sales History is a per-transaction audit view -- presenting a
        forecast-only synthetic sale as an ordinary completed sale here
        would be actively misleading, not just an inflated total, so
        this excludes the bot's rows unconditionally (see
        services._exclude_synthetic_transactions)."""
        role = Role.objects.create(name=Role.OWNER_ADMIN)
        bot = User.objects.create_user(
            username=User.SYNTHETIC_BACKFILL_BOT_USERNAME, role=role, branch=None
        )
        real_sale = _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], bot, latte)

        results = list(services.get_sales_history())
        assert results == [real_sale]

    def test_excludes_the_demo_data_generators_own_rows(self, branches, cashiers, latte):
        """Same reasoning as test_excludes_the_synthetic_backfill_bots_own_rows
        above, for the other account _exclude_synthetic_transactions_by_cashier_id
        (2026-11-30's cashier_id-based rewrite of _exclude_synthetic_transactions)
        must also exclude: the demo-data generator (see
        services._resolve_synthetic_cashier_ids)."""
        role = Role.objects.create(name=Role.OWNER_ADMIN)
        demo_bot = User.objects.create_user(
            username=User.DEMO_DATA_GENERATOR_USERNAME, role=role, branch=None
        )
        real_sale = _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], demo_bot, latte)

        results = list(services.get_sales_history())
        assert results == [real_sale]

    def test_paginator_count_does_not_join_the_user_table_to_exclude_synthetic_rows(
        self, branches, cashiers, latte
    ):
        """Regression test (2026-11-30): get_sales_history's default,
        no-date-filter page load forces Django's paginator to call
        .count() over the entire completed-transaction history on every
        request (see apps/analytics/views.py::sales_history). The old
        exclusion (joining to accounts_user and comparing usernames row
        by row) made that COUNT() cost scale with a join across the
        whole table -- confirmed live at 270,000 completed transactions:
        234ms before this fix, 19.4ms after. This locks in the fix at
        the SQL-shape level: .count()'s own generated SQL -- select_related
        still joins accounts_user for the main listing query, which is
        fine (that join is only ever applied to one page's worth of
        rows), but .count() must never need it -- so accounts_user should
        never appear in .count()'s SQL, regardless of data volume."""
        _sale(branches["batangas"], cashiers["alex"], latte)
        results = services.get_sales_history()

        with CaptureQueriesContext(connection) as ctx:
            results.count()

        count_queries = [q["sql"] for q in ctx.captured_queries if "COUNT" in q["sql"].upper()]
        assert count_queries, "expected .count() to issue a COUNT query"
        assert all("accounts_user" not in sql for sql in count_queries)

    def test_includes_real_historical_import_rows(self, branches, latte):
        """Unlike the synthetic bot above, a historical_import_<branch>
        row is a real, migrated sale and belongs in Sales History."""
        role = Role.objects.create(name=Role.BRANCH_STAFF)
        importer = User.objects.create_user(
            username="historical_import_batangas",
            role=role,
            branch=branches["batangas"],
            is_active=False,
        )
        imported_sale = _sale(branches["batangas"], importer, latte)

        results = list(services.get_sales_history())
        assert results == [imported_sale]

    def test_filters_by_product(self, branches, cashiers, latte):
        """Panel revision (2026-11-15): "verify whether users can filter
        historical sales data based on the selected date range, branch,
        and product." A transaction is included if it has a SalesItem
        for that product, regardless of what else is on the sale."""
        mocha = Product.objects.create(name="Mocha Latte", price="130.00")
        latte_sale = _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], cashiers["alex"], mocha)

        results = list(services.get_sales_history(product_id=latte.pk))
        assert results == [latte_sale]

    def test_filters_by_date_range_inclusive(self, branches, cashiers, latte):
        # get_sales_history's date_from/date_to are calendar dates in the
        # business's own local time (settings.TIME_ZONE="Asia/Manila", see
        # its docstring), so the boundary here must be computed the same
        # way. timezone.now() returns a UTC-aware datetime; calling .date()
        # on it directly grabs the *UTC* calendar date, not the local one --
        # those only diverge during the UTC 16:00-23:59 window (Manila's
        # own midnight-to-08:00), which is exactly when this test started
        # flaking: "today" and "yesterday" as computed here silently
        # shifted a day earlier than what the service was actually
        # filtering by, so the real today_sale fell outside the (wrong)
        # requested range. localtime() converts to Asia/Manila first so
        # .date() matches the service's own local-date semantics regardless
        # of what time of day the suite runs.
        today = timezone.localtime(timezone.now())
        yesterday_sale = _sale(
            branches["batangas"], cashiers["alex"], latte, when=today - timedelta(days=1)
        )
        today_sale = _sale(branches["batangas"], cashiers["alex"], latte, when=today)
        _sale(branches["batangas"], cashiers["alex"], latte, when=today - timedelta(days=5))

        results = services.get_sales_history(
            date_from=(today - timedelta(days=1)).date(), date_to=today.date()
        )
        assert set(results) == {yesterday_sale, today_sale}


class TestGetCashiersWithSalesHistoryService:
    def test_only_includes_cashiers_who_have_a_completed_sale(self, branches, cashiers, latte):
        _sale(branches["batangas"], cashiers["alex"], latte)
        # bea has never completed a sale
        names = list(services.get_cashiers_with_sales_history().values_list("username", flat=True))
        assert names == ["alex"]

    def test_includes_a_now_inactive_cashier_who_has_a_past_sale(self, branches, cashiers, latte):
        _sale(branches["batangas"], cashiers["alex"], latte)
        cashiers["alex"].is_active = False
        cashiers["alex"].save()

        names = list(services.get_cashiers_with_sales_history().values_list("username", flat=True))
        assert names == ["alex"]

    def test_excludes_the_synthetic_backfill_bot(self, branches, cashiers, latte):
        """Client review (2026-11-10): the forecast-coverage backfill
        bot (scripts/backfill_thin_forecast_pairs.py) was showing up here
        as an ordinary, filterable "cashier" right alongside real staff
        -- misrepresenting forecast-only test data as a legitimate sales
        channel. It must never appear in this dropdown."""
        role = Role.objects.create(name=Role.OWNER_ADMIN)
        bot = User.objects.create_user(
            username=User.SYNTHETIC_BACKFILL_BOT_USERNAME, role=role, branch=None
        )
        _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], bot, latte)

        names = list(services.get_cashiers_with_sales_history().values_list("username", flat=True))
        assert names == ["alex"]

    def test_excludes_the_demo_data_generator(self, branches, cashiers, latte):
        """Same reasoning as test_excludes_the_synthetic_backfill_bot
        above, for the other account _exclude_synthetic_transactions_by_cashier_id
        must also exclude: the demo-data generator."""
        role = Role.objects.create(name=Role.OWNER_ADMIN)
        demo_bot = User.objects.create_user(
            username=User.DEMO_DATA_GENERATOR_USERNAME, role=role, branch=None
        )
        _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], demo_bot, latte)

        names = list(services.get_cashiers_with_sales_history().values_list("username", flat=True))
        assert names == ["alex"]

    def test_includes_a_historical_import_account(self, branches, latte):
        """The real, migrated-history placeholder accounts (apps.core's
        import_branch_sales_history) ARE real sales, and must stay
        filterable -- unlike the synthetic bot above."""
        role = Role.objects.create(name=Role.BRANCH_STAFF)
        importer = User.objects.create_user(
            username="historical_import_batangas",
            role=role,
            branch=branches["batangas"],
            is_active=False,
        )
        _sale(branches["batangas"], importer, latte)

        names = list(services.get_cashiers_with_sales_history().values_list("username", flat=True))
        assert names == ["historical_import_batangas"]


class TestGetProductsWithSalesHistoryService:
    def test_only_includes_products_with_a_completed_sale(self, branches, cashiers, latte):
        mocha = Product.objects.create(name="Mocha Latte", price="130.00")
        _sale(branches["batangas"], cashiers["alex"], latte)
        # mocha has never been sold

        names = list(services.get_products_with_sales_history().values_list("name", flat=True))
        assert names == [latte.name]
        assert mocha.name not in names

    def test_excludes_products_only_sold_by_the_synthetic_backfill_bot(
        self, branches, cashiers, latte
    ):
        """Mirrors TestGetCashiersWithSalesHistoryService's own guard: a
        product that only ever "sold" through the forecast-coverage
        backfill bot has nothing real to show here, so it must not be
        offered as a filter either."""
        role = Role.objects.create(name=Role.OWNER_ADMIN)
        bot = User.objects.create_user(
            username=User.SYNTHETIC_BACKFILL_BOT_USERNAME, role=role, branch=None
        )
        mocha = Product.objects.create(name="Mocha Latte", price="130.00")
        _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], bot, mocha)

        names = list(services.get_products_with_sales_history().values_list("name", flat=True))
        assert names == [latte.name]


class TestSalesHistoryView:
    def test_owner_can_view_the_page(self, owner_client, branches, cashiers, latte):
        _sale(branches["batangas"], cashiers["alex"], latte)
        response = owner_client.get(reverse("analytics:sales_history"))
        assert response.status_code == 200
        assert b"Batangas City" in response.content

    def test_discount_column_shows_category_and_percentage(
        self, owner_client, branches, cashiers, latte
    ):
        """Task #144 (client review, 2026-11-04): before this fix, the
        admin's Sales History table showed only the final grand_total
        with no indication a discount had been applied at all, let
        alone its percentage -- an admin reviewing transaction records
        had no way to see which sales were discounted or by how much."""
        discounted = _sale(branches["batangas"], cashiers["alex"], latte)
        discounted.transaction_discount_category = "SC2"
        discounted.transaction_discount_type = "PERCENT"
        discounted.transaction_discount_amount = "20"
        discounted.save()
        _sale(branches["lipa"], cashiers["bea"], latte)  # undiscounted, for contrast

        response = owner_client.get(reverse("analytics:sales_history"))
        content = response.content.decode()
        assert "SC2" in content
        assert "20%" in content

    def test_discount_column_shows_dash_when_no_discount(
        self, owner_client, branches, cashiers, latte
    ):
        _sale(branches["batangas"], cashiers["alex"], latte)
        response = owner_client.get(reverse("analytics:sales_history"))
        assert "&mdash;" in response.content.decode()

    def test_non_owner_is_denied(self, client, cashiers):
        client.force_login(cashiers["alex"])
        response = client.get(reverse("analytics:sales_history"))
        assert response.status_code == 403

    def test_branch_filter_narrows_results(self, owner_client, branches, cashiers, latte):
        in_lipa = _sale(branches["lipa"], cashiers["bea"], latte)
        _sale(branches["batangas"], cashiers["alex"], latte)

        response = owner_client.get(
            reverse("analytics:sales_history"), {"branch": branches["lipa"].pk}
        )
        assert response.status_code == 200
        assert list(response.context["transactions"]) == [in_lipa]

    def test_product_filter_narrows_results(self, owner_client, branches, cashiers, latte):
        mocha = Product.objects.create(name="Mocha Latte", price="130.00")
        latte_sale = _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], cashiers["alex"], mocha)

        response = owner_client.get(reverse("analytics:sales_history"), {"product": latte.pk})
        assert response.status_code == 200
        assert list(response.context["transactions"]) == [latte_sale]

    def test_invalid_date_shows_error_and_no_results(self, owner_client, branches, cashiers, latte):
        _sale(branches["batangas"], cashiers["alex"], latte)
        response = owner_client.get(reverse("analytics:sales_history"), {"date_from": "not-a-date"})
        assert response.status_code == 200
        assert b"YYYY-MM-DD" in response.content
        assert list(response.context["transactions"]) == []

    def test_from_date_after_to_date_shows_error(self, owner_client):
        response = owner_client.get(
            reverse("analytics:sales_history"),
            {"date_from": "2026-02-01", "date_to": "2026-01-01"},
        )
        assert response.status_code == 200
        assert b"on or before" in response.content

    def test_synthetic_backfill_bot_never_appears_on_the_page(
        self, owner_client, branches, cashiers, latte
    ):
        """Regression guard for the client review (2026-11-10) finding:
        the bot's long raw first_name ("Synthetic Backfill Bot
        (forecast-only, not a real staff account)") must never render
        anywhere on this page -- not in a row, and not as a normal
        option in the Cashier dropdown."""
        role, _ = Role.objects.get_or_create(name=Role.OWNER_ADMIN)
        bot = User.objects.create_user(
            username=User.SYNTHETIC_BACKFILL_BOT_USERNAME,
            first_name="Synthetic Backfill Bot (forecast-only, not a real staff account)",
            role=role,
            branch=None,
        )
        _sale(branches["batangas"], cashiers["alex"], latte)
        _sale(branches["batangas"], bot, latte)

        response = owner_client.get(reverse("analytics:sales_history"))
        content = response.content.decode()
        assert "Synthetic Backfill Bot" not in content
        assert bot not in response.context["cashiers"]

    def test_historical_import_cashier_shows_a_friendly_label_not_the_raw_username(
        self, owner_client, branches, latte
    ):
        """The Cashier column and the Cashier filter dropdown must show
        "Imported", not the raw "historical_import_batangas" login-style
        username -- see User.display_name."""
        role = Role.objects.create(name=Role.BRANCH_STAFF)
        importer = User.objects.create_user(
            username="historical_import_batangas",
            role=role,
            branch=branches["batangas"],
            is_active=False,
        )
        _sale(branches["batangas"], importer, latte)

        response = owner_client.get(reverse("analytics:sales_history"))
        content = response.content.decode()
        assert "historical_import_batangas" not in content
        assert "Imported" in content
