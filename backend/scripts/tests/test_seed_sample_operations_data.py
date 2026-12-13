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
