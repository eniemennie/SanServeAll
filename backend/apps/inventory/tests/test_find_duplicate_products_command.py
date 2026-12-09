"""
Tests for the find_duplicate_products management command (Revision #48,
adviser's final review: Product Name Standardization). Read-only audit
of products already in the catalog that share a name once case and
extra whitespace are ignored -- the cleanup pass for data that predates
create_product's own duplicate-rejection check.
"""

import io

import pytest
from django.core.management import call_command

from apps.inventory.models import Product

pytestmark = pytest.mark.django_db


class TestFindDuplicateProductsCommand:
    def test_reports_success_and_exits_cleanly_when_no_duplicates(self):
        Product.objects.create(name="Spanish Latte", price="120.00")
        Product.objects.create(name="Iced Americano", price="90.00")

        out = io.StringIO()
        call_command("find_duplicate_products", stdout=out)
        assert "no duplicate" in out.getvalue().lower()

    def test_reports_each_duplicate_group_and_exits_with_a_nonzero_status(self):
        Product.objects.create(name="Spanish Latte", price="120.00")
        Product.objects.create(name="spanish latte", price="120.00")

        out = io.StringIO()
        with pytest.raises(SystemExit) as exc_info:
            call_command("find_duplicate_products", stdout=out)

        assert exc_info.value.code == 1
        output = out.getvalue()
        assert "1 duplicate product name group" in output
        assert "Spanish Latte" in output
        assert "spanish latte" in output
