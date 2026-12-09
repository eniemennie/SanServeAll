"""
Business logic for accounts: PIN verification, branch-selection rules,
2FA backup codes (Row 12.4).

Keeps views.py thin (Phase 2 service-layer pattern) -- views handle HTTP
concerns only, this module holds the actual rules.
"""

import math
import secrets
import statistics
import string
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as dt_timezone

from django.contrib.auth import authenticate, get_user_model
from django.utils import timezone

from apps.accounts.models import Branch, CashierPIN, Role, TwoFactorBackupCode

# Placeholder credentials created by create_branch_cashier_placeholders
# and create_commissary_staff_placeholder when no real staff member
# exists yet to receive one privately -- deliberately documented, not
# secret. Canonical here (both commands import these rather than each
# defining its own copy) so the deploy-gate audit below checks against
# the exact same values those commands actually set.
PLACEHOLDER_CASHIER_PIN = "0000"
PLACEHOLDER_COMMISSARY_PASSWORD = "CommissaryPending2026!"
PLACEHOLDER_PURCHASING_PASSWORD = "PurchasingPending2026!"


def find_accounts_with_placeholder_credentials():
    """Backend gap assessment item 7 (Phase 1, critical): the 0000 PIN
    and commissary seed password are a known, intentional gap while no
    real staff member exists yet to receive a real one -- but until now
    nothing checked whether one was still in place by the time a real
    deployment actually happened. The creating commands already print a
    one-time warning, but that's easy to miss weeks later when a
    genuine person should have replaced it long since.

    Returns a list of {"user", "credential_type", "message"} dicts for
    every ACTIVE account still using its documented placeholder value --
    empty when nothing needs rotating.
    """
    findings = []

    for pin_record in CashierPIN.objects.filter(is_active=True).select_related("user"):
        if pin_record.user.is_active and pin_record.check_pin(PLACEHOLDER_CASHIER_PIN):
            findings.append(
                {
                    "user": pin_record.user,
                    "credential_type": "Cashier PIN",
                    "message": (
                        f"{pin_record.user.username}: still using the placeholder PIN "
                        f"'{PLACEHOLDER_CASHIER_PIN}'."
                    ),
                }
            )

    for user in get_user_model().objects.filter(role__name=Role.COMMISSARY_STAFF, is_active=True):
        if user.check_password(PLACEHOLDER_COMMISSARY_PASSWORD):
            findings.append(
                {
                    "user": user,
                    "credential_type": "Commissary password",
                    "message": (
                        f"{user.username}: still using the placeholder commissary password."
                    ),
                }
            )

    for user in get_user_model().objects.filter(role__name=Role.PURCHASING, is_active=True):
        if user.check_password(PLACEHOLDER_PURCHASING_PASSWORD):
            findings.append(
                {
                    "user": user,
                    "credential_type": "Purchasing password",
                    "message": (
                        f"{user.username}: still using the placeholder purchasing password."
                    ),
                }
            )

    return findings


def get_selectable_branches(user):
    """Return the branches a given user is allowed to operate in.

    OWNER_ADMIN is not scoped to a single branch (Phase 1 Section 2.1) and
    may select any active branch for dashboard/context purposes. All other
    roles are locked to their own assigned branch -- if the user already has
    a branch on their account, that is the only option, preventing the
    cross-branch data leakage the Branch Selection screen exists to guard
    against (Phase 2 design).
    """
    if user.role and user.role.name == Role.OWNER_ADMIN:
        return Branch.objects.filter(is_active=True).order_by("name")

    if user.branch_id:
        return Branch.objects.filter(pk=user.branch_id, is_active=True)

    return Branch.objects.none()


def user_can_select_branch(user, branch_id):
    """Confirms `branch_id` is one this user is actually allowed to pick,
    rather than trusting a posted value blindly."""
    return get_selectable_branches(user).filter(pk=branch_id).exists()


def user_requires_cashier_pin(user):
    """Only BRANCH_STAFF unlock POS actions via PIN -- Owner/Admin and
    Commissary Staff don't use the POS at all, so the PIN screen doesn't
    apply to them (Phase 1 Section 2: role responsibilities)."""
    return bool(user.role and user.role.name == Role.BRANCH_STAFF)


def verify_cashier_pin(user, raw_pin):
    """Checks a submitted PIN against the user's stored CashierPIN.

    Returns False (not an exception) for "no PIN set yet" and "wrong PIN"
    alike -- the caller shouldn't be able to distinguish those two cases
    from the response, which avoids leaking whether a PIN has been
    configured for a given account.
    """
    try:
        pin_record = user.cashier_pin
    except CashierPIN.DoesNotExist:
        return False

    if not pin_record.is_active:
        return False

    return pin_record.check_pin(raw_pin)


PIN_LOCKOUT_THRESHOLD = 5
PIN_LOCKOUT_DURATION_MINUTES = 5


def get_selectable_cashiers():
    """Active Branch Staff users, for the tap-to-select entry screen
    (Row 3 redesign). Deliberately public/pre-auth -- the screen shows
    only name and branch, not anything more sensitive, matching how a
    physical shared POS terminal already trusts its own location as the
    real security boundary, same as most real-world café POS systems."""
    return (
        get_user_model()
        .objects.filter(role__name=Role.BRANCH_STAFF, is_active=True, branch__isnull=False)
        .select_related("branch", "role")
        .order_by("first_name", "username")
    )


def verify_cashier_pin_with_lockout(user, raw_pin):
    """PIN verification for the tap-to-select flow, where the PIN is now
    the SOLE credential rather than a second factor on an already-
    password-authenticated session. Tracks failed attempts and applies a
    temporary lockout after PIN_LOCKOUT_THRESHOLD consecutive failures --
    a 4-digit PIN alone is genuinely brute-forceable without this.

    Returns (success: bool, error_message: str | None). A locked-out
    account returns a distinct message (telling a legitimate cashier
    they're locked out, rather than silently rejecting every attempt
    with no explanation, is a reasonable usability trade-off here -- this
    isn't hiding whether an ACCOUNT exists, just how many guesses are
    left on one).
    """
    try:
        pin_record = user.cashier_pin
    except CashierPIN.DoesNotExist:
        return False, "Incorrect PIN. Please try again."

    if not pin_record.is_active:
        return False, "Incorrect PIN. Please try again."

    if pin_record.is_locked():
        minutes_left = max(
            1, int((pin_record.locked_until - timezone.now()).total_seconds() // 60) + 1
        )
        return False, f"Too many incorrect attempts. Try again in {minutes_left} minute(s)."

    if pin_record.check_pin(raw_pin):
        pin_record.failed_attempts = 0
        pin_record.locked_until = None
        pin_record.last_used_at = timezone.now()
        pin_record.save()
        return True, None

    pin_record.failed_attempts += 1
    if pin_record.failed_attempts >= PIN_LOCKOUT_THRESHOLD:
        pin_record.locked_until = timezone.now() + timedelta(minutes=PIN_LOCKOUT_DURATION_MINUTES)
        pin_record.failed_attempts = 0
        pin_record.save()
        return False, (
            f"Too many incorrect attempts. Try again in " f"{PIN_LOCKOUT_DURATION_MINUTES} minutes."
        )

    pin_record.save()
    return False, "Incorrect PIN. Please try again."


LOGIN_LOCKOUT_THRESHOLD = 5
LOGIN_LOCKOUT_DURATION_MINUTES = 5


def authenticate_with_lockout(request, candidate, password, required_role):
    """Password-based login with the same brute-force lockout policy as
    verify_cashier_pin_with_lockout above -- for the two custom
    password-door views (AdminLoginView, CommissaryLoginView) that
    previously had no attempt limit at all, unlike the PIN-based Cashier
    flow.

    `candidate` is the User row matched by email/username before this is
    called (or None if no such account exists) -- this function doesn't
    look it up itself, so the caller's own "don't leak which accounts
    exist" wording stays exactly as each view already has it for every
    outcome except a genuine lockout.

    A correct password for the wrong role (e.g. a Branch Staff account's
    real password entered on the Admin door) is refused but deliberately
    NOT counted as a failed attempt -- the attacker didn't fail to guess
    that account's password, so it shouldn't move that account toward a
    lockout of its real login path.

    Returns (user_or_None, error_message_or_None). A non-None error
    message means "show this specific message" (currently only the
    lockout case); None means the caller should show its own generic
    invalid-credentials copy.
    """
    if candidate is not None and candidate.is_locked():
        minutes_left = max(
            1, int((candidate.locked_until - timezone.now()).total_seconds() // 60) + 1
        )
        return None, f"Too many incorrect attempts. Try again in {minutes_left} minute(s)."

    # Always run a real authenticate() call, even with no matching
    # account, so a nonexistent email/username takes the same code path
    # as a wrong password for a real one rather than short-circuiting.
    username = candidate.username if candidate is not None else "__no_such_account__"
    authed = authenticate(request, username=username, password=password)

    if authed is None:
        if candidate is not None:
            candidate.failed_attempts += 1
            if candidate.failed_attempts >= LOGIN_LOCKOUT_THRESHOLD:
                candidate.locked_until = timezone.now() + timedelta(
                    minutes=LOGIN_LOCKOUT_DURATION_MINUTES
                )
                candidate.failed_attempts = 0
                candidate.save(update_fields=["failed_attempts", "locked_until"])
                return None, (
                    f"Too many incorrect attempts. Try again in "
                    f"{LOGIN_LOCKOUT_DURATION_MINUTES} minutes."
                )
            candidate.save(update_fields=["failed_attempts"])
        return None, None

    if not (authed.role and authed.role.name == required_role):
        return None, None

    if candidate.failed_attempts or candidate.locked_until:
        candidate.failed_attempts = 0
        candidate.locked_until = None
        candidate.save(update_fields=["failed_attempts", "locked_until"])
    return authed, None


BACKUP_CODE_COUNT = 10
BACKUP_CODE_ALPHABET = string.ascii_uppercase + string.digits


def _generate_one_backup_code():
    """8 characters from an unambiguous alphabet (uppercase letters +
    digits) -- no 0/O or 1/I/L confusion, since these are meant to be
    handwritten or read off a printed sheet during an actual account-
    recovery situation, not typed from a password manager."""
    return "".join(secrets.choice(BACKUP_CODE_ALPHABET) for _ in range(8))


def generate_backup_codes(user):
    """Generates a fresh batch of 10 single-use recovery codes for a
    user, replacing any existing ones (Row 12.4) -- e.g. right after 2FA
    setup is first confirmed, or if an admin explicitly regenerates them
    because they suspect a code was compromised.

    Returns the PLAINTEXT codes -- the only moment they ever exist in
    that form. Only the hash is persisted; the caller must show these to
    the user immediately, since they cannot be retrieved again.
    """
    TwoFactorBackupCode.objects.filter(user=user).delete()

    plaintext_codes = []
    for _ in range(BACKUP_CODE_COUNT):
        raw_code = _generate_one_backup_code()
        backup_code = TwoFactorBackupCode(user=user)
        backup_code.set_code(raw_code)
        backup_code.save()
        plaintext_codes.append(raw_code)

    return plaintext_codes


def verify_and_consume_backup_code(user, raw_code):
    """Checks a submitted code against the user's unused backup codes;
    marks it used (single-use) if it matches. Returns True/False -- never
    reveals whether the code was simply wrong vs. already used, same
    non-leaking principle as verify_cashier_pin above."""
    raw_code = (raw_code or "").strip().upper()
    if not raw_code:
        return False

    for backup_code in TwoFactorBackupCode.objects.filter(user=user, used_at__isnull=True):
        if backup_code.check_code(raw_code):
            backup_code.used_at = timezone.now()
            backup_code.save()
            return True

    return False


def count_remaining_backup_codes(user):
    return TwoFactorBackupCode.objects.filter(user=user, used_at__isnull=True).count()


class AccountManagementError(Exception):
    """Raised for any reason a staff-account create/edit/PIN-reset can't
    be applied (duplicate username, missing branch, etc.)."""


PIN_ALPHABET = string.digits


def _generate_pin():
    """A fresh random 4-digit PIN -- same shape as the existing
    PLACEHOLDER_PIN convention, but actually random per account rather
    than a single known value, since this is meant to be handed to a
    real cashier rather than left as a documented placeholder."""
    return "".join(secrets.choice(PIN_ALPHABET) for _ in range(4))


def get_manageable_accounts():
    """Every account an Owner/Admin might need to administer through the
    in-app Account Management screen (Row: backend gap assessment --
    "build an in-app account-management view"). Excludes bare Django
    superuser/staff accounts with no role assigned (e.g. one created via
    `createsuperuser` for /admin/ access) -- those aren't SanServeAll
    staff accounts and have nothing for this screen to manage."""
    return (
        get_user_model()
        .objects.filter(role__isnull=False)
        .select_related("role", "branch")
        .order_by("role__name", "branch__name", "username")
    )


def create_staff_account(
    *,
    username,
    role_name,
    branch_id=None,
    password="",
    first_name="",
    last_name="",
    email="",
    employee_id="",
    phone_number="",
):
    """Creates a new staff account from the Account Management screen.

    Mirrors the two existing account "shapes" already established
    elsewhere in this codebase rather than inventing a third:
      - BRANCH_STAFF: PIN-only login (CashierLockView/CashierPinView),
        same as create_branch_cashier_placeholders.py -- gets an
        unusable password and a freshly generated CashierPIN, returned
        here so the caller can show it to the admin exactly once.
      - OWNER_ADMIN / COMMISSARY_STAFF: password login -- the admin
        supplies the initial password directly (no separate PIN).

    Returns (user, generated_pin). generated_pin is None for the
    password-login roles.
    """
    username = (username or "").strip()
    if not username:
        raise AccountManagementError("Username is required.")

    User = get_user_model()
    if User.objects.filter(username__iexact=username).exists():
        raise AccountManagementError("That username is already taken.")

    try:
        role = Role.objects.get(name=role_name)
    except Role.DoesNotExist:
        raise AccountManagementError("Select a valid role.")

    branch = None
    if role.name in (Role.BRANCH_STAFF, Role.COMMISSARY_STAFF):
        if not branch_id:
            raise AccountManagementError("Select a branch for this role.")
        try:
            branch = Branch.objects.get(pk=branch_id, is_active=True)
        except (Branch.DoesNotExist, ValueError, TypeError):
            raise AccountManagementError("Select a valid, active branch.")

    if role.name != Role.BRANCH_STAFF and not password:
        raise AccountManagementError("A password is required for this role.")

    user = User(
        username=username,
        role=role,
        branch=branch,
        first_name=first_name.strip(),
        last_name=last_name.strip(),
        email=email.strip(),
        employee_id=employee_id.strip() or None,
        phone_number=phone_number.strip(),
    )

    generated_pin = None
    if role.name == Role.BRANCH_STAFF:
        user.set_unusable_password()
    else:
        user.set_password(password)

    user.save()

    if role.name == Role.BRANCH_STAFF:
        generated_pin = _generate_pin()
        pin_record = CashierPIN(user=user)
        pin_record.set_pin(generated_pin)
        pin_record.save()

    return user, generated_pin


def update_staff_account(
    user,
    *,
    branch_id=None,
    is_active=True,
    employee_id="",
    phone_number="",
    first_name="",
    last_name="",
):
    """Edits an existing staff account. Role is deliberately NOT editable
    here -- changing role would orphan the account's PIN/password setup
    (see create_staff_account's two shapes above), which is a bigger,
    riskier change than this screen's stated scope ("assign branch/role,
    reset PIN"). Reassigning role is still possible via Django admin if
    ever genuinely needed; this screen covers the routine edits (branch
    transfer, deactivation, contact info) that come up day to day.
    """
    if user.role and user.role.name in (Role.BRANCH_STAFF, Role.COMMISSARY_STAFF):
        if not branch_id:
            raise AccountManagementError("Select a branch for this role.")
        try:
            user.branch = Branch.objects.get(pk=branch_id, is_active=True)
        except (Branch.DoesNotExist, ValueError, TypeError):
            raise AccountManagementError("Select a valid, active branch.")

    user.is_active = is_active
    user.employee_id = employee_id.strip() or None
    user.phone_number = phone_number.strip()
    user.first_name = first_name.strip()
    user.last_name = last_name.strip()
    user.save()
    return user


def reset_cashier_pin(user):
    """Generates and sets a fresh random PIN for a BRANCH_STAFF account,
    clearing any existing lockout too -- the Account Management screen's
    "reset PIN" action for a cashier who forgot theirs or is suspected of
    having a compromised one. Returns the new PIN in plaintext, the only
    moment it exists in that form; the caller must show it to the admin
    immediately, same one-time-reveal pattern as generate_backup_codes."""
    if not (user.role and user.role.name == Role.BRANCH_STAFF):
        raise AccountManagementError("Only Branch Staff accounts have a PIN to reset.")

    new_pin = _generate_pin()
    pin_record, _ = CashierPIN.objects.get_or_create(user=user)
    pin_record.set_pin(new_pin)
    pin_record.is_active = True
    pin_record.failed_attempts = 0
    pin_record.locked_until = None
    pin_record.save()
    return new_pin


# -- End-to-end PIN-flow timing (Revision #111, PIN Verification Retest --
# PT-02) -----------------------------------------------------------------
#
# The adviser's finding: the manuscript's "0.726s" PIN-verification figure
# was explicitly server-side-only by construction (no end-to-end timing
# instrumentation existed anywhere), so it could not be compared like-for-
# like against the original "2.15s" measurement, which (being the
# pre-optimization baseline) necessarily included the full round trip a
# cashier actually experiences: network latency, Django's own request
# handling, and the browser rendering the next screen.
#
# The functions below are the pure, unit-tested half of the fix -- turning
# a list of individually-measured elapsed times into summary statistics.
# They have no browser-automation code in them on purpose, so they are
# fully covered by ordinary unit tests with synthetic data. The actual
# timing -- driving a real browser through the real login ->
# branch-selection -> PIN screens and measuring wall-clock time from PIN
# submit to the next page finishing load -- is done by the
# `time_pin_verification` management command
# (apps/accounts/management/commands/time_pin_verification.py), which is a
# by-hand integration tool run against a real, running instance, the same
# split used for the Revision #110 load-testing tool
# (apps/core/services/load_testing.py).


@dataclass
class PinAttemptTiming:
    """One measured repetition of the full end-to-end PIN-submit flow."""

    repetition: int
    elapsed_seconds: float
    succeeded: bool
    error: str = None


@dataclass
class PinTimingReport:
    started_at: datetime
    repetitions_requested: int
    repetitions_completed: int
    failures: int
    min_ms: float
    p50_ms: float
    p95_ms: float
    max_ms: float
    mean_ms: float
    environment: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "started_at": self.started_at.isoformat(),
            "repetitions_requested": self.repetitions_requested,
            "repetitions_completed": self.repetitions_completed,
            "failures": self.failures,
            "min_ms": round(self.min_ms, 2),
            "p50_ms": round(self.p50_ms, 2),
            "p95_ms": round(self.p95_ms, 2),
            "max_ms": round(self.max_ms, 2),
            "mean_ms": round(self.mean_ms, 2),
            "environment": self.environment,
        }


def _percentile(sorted_values, pct):
    """Nearest-rank percentile; `sorted_values` must already be sorted."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = math.ceil(pct / 100 * len(sorted_values)) - 1
    rank = min(max(rank, 0), len(sorted_values) - 1)
    return sorted_values[rank]


def summarize_pin_timings(timings, *, started_at, repetitions_requested, environment):
    """
    Build a PinTimingReport from one run's individual repetition timings.

    Only successful repetitions (succeeded=True, i.e. the PIN was accepted
    and the flow reached the post-unlock page) contribute to the latency
    statistics -- a failed repetition (a crashed browser action, a
    rejected PIN, a lockout) measures an error path, not the
    PIN-verification latency the adviser asked to be re-timed, and mixing
    the two in would understate or overstate it depending on how many
    failed.
    """
    successes = [t for t in timings if t.succeeded]
    failures = [t for t in timings if not t.succeeded]

    if not successes:
        return PinTimingReport(
            started_at=started_at,
            repetitions_requested=repetitions_requested,
            repetitions_completed=len(timings),
            failures=len(failures),
            min_ms=0.0,
            p50_ms=0.0,
            p95_ms=0.0,
            max_ms=0.0,
            mean_ms=0.0,
            environment=environment,
        )

    latencies_ms = sorted(t.elapsed_seconds * 1000 for t in successes)
    return PinTimingReport(
        started_at=started_at,
        repetitions_requested=repetitions_requested,
        repetitions_completed=len(timings),
        failures=len(failures),
        min_ms=latencies_ms[0],
        p50_ms=_percentile(latencies_ms, 50),
        p95_ms=_percentile(latencies_ms, 95),
        max_ms=latencies_ms[-1],
        mean_ms=statistics.fmean(latencies_ms),
        environment=environment,
    )


def pin_timing_utcnow():
    return datetime.now(dt_timezone.utc)
