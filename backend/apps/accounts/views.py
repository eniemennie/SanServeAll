"""
Views for accounts: Login/Start Screen, Branch Selection, Cashier PIN
Authentication (Phase 1 Figs. 3-9, 3-10, 3-11), Admin Login and 2FA
(Fig. 3-18, Row 16/17).

Password authentication itself is handled by Django's built-in LoginView/
LogoutView (PBKDF2 hashing, session handling, CSRF -- Phase 3 decision to
not reinvent this). The custom views here layer the branch-scoping,
cashier-PIN, and 2FA flow on top of an already-authenticated session.
"""

import base64
import io
import json

import qrcode
from django.contrib.auth import login as auth_login
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django_otp import login as otp_login
from django_otp.decorators import otp_required
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.models import Branch, Role, User
from apps.inventory.models import Product
from apps.accounts.permissions import role_required
from apps.accounts.services import (
    AccountManagementError,
    authenticate_with_lockout,
    create_staff_account,
    generate_backup_codes,
    get_manageable_accounts,
    get_selectable_branches,
    get_selectable_cashiers,
    reset_cashier_pin,
    update_staff_account,
    user_can_select_branch,
    user_requires_cashier_pin,
    verify_and_consume_backup_code,
    verify_cashier_pin_with_lockout,
)
from apps.analytics import services as analytics_services
from apps.forecasting import services as forecasting_services
from apps.forecasting.models import AIInsight
from apps.inventory import services as inventory_services
from apps.production import services as production_services


class SanServeAllLoginView(auth_views.LoginView):
    """Login/Start Screen (Fig. 3-9). Redirects to branch selection on
    success rather than a fixed URL, since where a user lands next depends
    on their role."""

    template_name = "accounts/login.html"

    def get_success_url(self):
        return "/accounts/select-branch/"


class SanServeAllLogoutView(auth_views.LogoutView):
    """Shared by all three roles -- Owner/Admin and Commissary Staff reach
    it from admin_base.html's topbar, Cashier from the POS screen's own
    logout button (Row 20) -- since Django's auth_logout() (called by the
    parent class before this redirect) already flushes the session and
    clears the authenticated user regardless of which role it was, with
    no role-specific logic needed here.

    Sends everyone back to the public landing page/role picker rather
    than straight to any one login screen, so logging out always lands
    on the same neutral starting point a first-time visitor sees, no
    matter which of the three login flows they came in through. Also
    clears the PIN-unlock flag, so a new login always starts from a
    locked POS state rather than inheriting a stale unlock.
    """

    next_page = "core:landing"

    def dispatch(self, request, *args, **kwargs):
        request.session.pop("pos_unlocked", None)
        request.session.pop("selected_branch_id", None)
        return super().dispatch(request, *args, **kwargs)


class SelectCashierView(View):
    """Select Cashier screen (Row 3 redesign, Figs. 3-9/3-10 replaced by
    the reference UI's tap-to-select model). Deliberately public -- no
    login required to view this list, matching a shared, physically-
    secured POS terminal where the device itself is the trust boundary,
    not each visit to this screen."""

    template_name = "accounts/select_cashier.html"

    def get(self, request):
        cashiers = get_selectable_cashiers()
        return render(request, self.template_name, {"cashiers": cashiers})


class CashierLockView(View):
    """Cashier Lock (PIN) screen for the tap-to-select flow -- the PIN
    here is the SOLE credential (Row 3 redesign), not a second factor on
    an already-authenticated session like the original CashierPinView
    below. A successful PIN both authenticates the user (calls Django's
    own login()) and unlocks the POS in one step."""

    template_name = "accounts/cashier_lock.html"

    def get(self, request, user_id):
        cashier = get_object_or_404(get_selectable_cashiers(), pk=user_id)
        return render(request, self.template_name, {"cashier": cashier})

    def post(self, request, user_id):
        cashier = get_object_or_404(get_selectable_cashiers(), pk=user_id)
        raw_pin = request.POST.get("pin", "")

        success, error = verify_cashier_pin_with_lockout(cashier, raw_pin)
        if success:
            auth_login(request, cashier, backend="django.contrib.auth.backends.ModelBackend")
            request.session["selected_branch_id"] = cashier.branch_id
            request.session["pos_unlocked"] = True
            return redirect("pos:ordering")

        return render(request, self.template_name, {"cashier": cashier, "error": error})


class BranchSelectionView(LoginRequiredMixin, View):
    """Branch Selection Screen (Fig. 3-10).

    Branch-scoped users (Branch Staff, Commissary Staff) have exactly one
    selectable branch and are routed straight through without being shown
    a picker.

    Owner/Admin already has access to every branch and is no longer routed
    here as part of login (see TwoFactorVerifyView / the 2FA setup
    confirmation, which go straight to admin_dashboard instead) -- forcing
    a branch choice before even reaching the dashboard was unnecessary
    friction for a role that isn't scoped to one branch in the first
    place. This view and URL stay in place for Owner/Admin regardless:
    features that need a specific branch context on demand -- e.g.
    Inventory Monitoring's `_require_selected_branch` check -- still
    redirect here to ask for one, and that picker still needs to work for
    Owner/Admin when it does.
    """

    template_name = "accounts/branch_selection.html"

    def get(self, request):
        # Task #143: Purchasing isn't branch-scoped and Supplier screens
        # don't read request.selected_branch at all (same reasoning as
        # Owner/Admin skipping straight to admin_dashboard, above) -- so
        # there's nothing for this picker to do for that role. Checked
        # before get_selectable_branches, which has no Purchasing case of
        # its own and would otherwise return an empty queryset for a
        # branch-less Purchasing account.
        if request.user.role and request.user.role.name == Role.PURCHASING:
            return redirect("purchasing:supplier_management")

        branches = get_selectable_branches(request.user)

        if branches.count() == 1:
            return self._select_and_redirect(request, branches.first().pk)

        return render(request, self.template_name, {"branches": branches})

    def post(self, request):
        branch_id = request.POST.get("branch_id")
        if not branch_id or not user_can_select_branch(request.user, branch_id):
            branches = get_selectable_branches(request.user)
            return render(
                request,
                self.template_name,
                {"branches": branches, "error": "Please select a valid branch."},
            )
        return self._select_and_redirect(request, branch_id)

    def _select_and_redirect(self, request, branch_id):
        request.session["selected_branch_id"] = int(branch_id)
        if user_requires_cashier_pin(request.user):
            return redirect("accounts:cashier_pin")
        if request.user.role and request.user.role.name == Role.OWNER_ADMIN:
            return redirect("accounts:admin_dashboard")
        return redirect("production:dashboard")


class CashierPinView(LoginRequiredMixin, View):
    """Cashier PIN Authentication Screen (Fig. 3-11).

    A secondary, lightweight unlock on top of an already-logged-in session
    -- not a second login system. Sets a session flag scoped to the branch
    chosen on the previous screen; POS views (Week 4-5) will check this
    flag rather than re-prompting per action.
    """

    template_name = "accounts/pin_auth.html"

    def get(self, request):
        if "selected_branch_id" not in request.session:
            return redirect("accounts:select_branch")
        return render(request, self.template_name)

    def post(self, request):
        raw_pin = request.POST.get("pin", "")
        # Routed through the same lockout-protected check as the
        # tap-to-select Cashier Lock flow (CashierLockView) -- this screen
        # guards the exact same POS-unlock boundary with a 4-digit PIN, so
        # it needs the same brute-force protection, not a second,
        # unprotected path to the same secret.
        success, error = verify_cashier_pin_with_lockout(request.user, raw_pin)
        if success:
            request.session["pos_unlocked"] = True
            return redirect("pos:ordering")
        return render(
            request,
            self.template_name,
            {"error": error},
        )


def _base32_secret(device):
    """Returns the TOTP device's secret key formatted for manual entry into
    an authenticator app (Google Authenticator, Authy, etc.) -- most apps
    expect base32, while django-otp stores the raw key as bytes/hex."""
    return base64.b32encode(device.bin_key).decode("utf-8")


@login_required
def two_factor_qr_code(request):
    """Renders the current unconfirmed TOTP device's provisioning URI
    (Row 12.4) as a PNG QR code -- scanning this is far less error-prone
    than manually typing a 32-character base32 secret, though the manual
    key is still shown as a fallback for devices that can't scan."""
    device = TOTPDevice.objects.filter(user=request.user, confirmed=False).first()
    if device is None:
        return HttpResponse(status=404)

    qr = qrcode.QRCode(box_size=8, border=2)
    qr.add_data(device.config_url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return HttpResponse(buffer.getvalue(), content_type="image/png")


class AdminLoginView(View):
    """Admin Login Interface (Fig. 3-18).

    Deliberately separate from the staff Login/Start Screen: authenticates
    by email rather than username, and only succeeds for accounts with the
    OWNER_ADMIN role -- entering correct credentials for a non-admin
    account here is treated the same as a wrong password, rather than
    leaking which accounts exist or what role they hold.
    """

    template_name = "accounts/admin_login.html"

    def get(self, request):
        return render(request, self.template_name)

    def post(self, request):
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")

        candidate = User.objects.filter(email__iexact=email).first()
        user, lockout_error = authenticate_with_lockout(
            request, candidate, password, Role.OWNER_ADMIN
        )

        if user is None:
            return render(
                request,
                self.template_name,
                {"error": lockout_error or "Invalid email or password."},
            )

        auth_login(request, user)

        if TOTPDevice.objects.filter(user=user, confirmed=True).exists():
            return redirect("accounts:admin_2fa_verify")
        return redirect("accounts:admin_2fa_setup")


class CommissaryLoginView(View):
    """Commissary Staff Login (landing page role selector, Row 19).

    Visually a sibling of AdminLoginView -- same jc-auth-* shell, card and
    form styling -- but authenticates by username/password like the plain
    staff Login/Start Screen, since Commissary Staff accounts have no
    distinct email-first flow the way Owner/Admin's 2FA path needs. Only
    succeeds for COMMISSARY_STAFF accounts; a correct password for any
    other role is treated the same as a wrong one here, mirroring how
    AdminLoginView guards its own entry point, so this page can't be used
    as a second way into another role's account.

    On success, hands off to the existing BranchSelectionView rather than
    redirecting straight to production:dashboard -- that view is already
    the single place role-based post-login routing happens (Row 14/15),
    and a Commissary Staff account always resolves there to
    production:dashboard, so access permissions and the redirect target
    both stay governed by that one existing code path instead of being
    duplicated here.
    """

    template_name = "accounts/commissary_login.html"

    def get(self, request):
        return render(request, self.template_name)

    def post(self, request):
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        candidate = User.objects.filter(username__iexact=username).first()
        user, lockout_error = authenticate_with_lockout(
            request, candidate, password, Role.COMMISSARY_STAFF
        )

        if user is None:
            return render(
                request,
                self.template_name,
                {"error": lockout_error or "Invalid username or password."},
            )

        auth_login(request, user)
        return redirect("accounts:select_branch")


class PurchasingLoginView(View):
    """Purchasing Staff Login (landing page role selector, Row 19).

    Task #143 created the PURCHASING role and its post-login destination
    (BranchSelectionView redirects it straight to
    purchasing:supplier_management, the same way it does for Owner/Admin)
    but never gave the role a way to reach that door from the UI -- the
    landing page only offered Cashier/Admin/Commissary, and the one view
    that would accept Purchasing credentials (the generic accounts:login)
    was never linked from anywhere. This closes that gap the same way
    CommissaryLoginView closed it for Commissary Staff: its own
    jc-auth-* themed page, authenticating by username/password (Purchasing
    accounts have no email-first/2FA flow the way Owner/Admin's does),
    gated to PURCHASING accounts only -- a correct password for any other
    role is treated the same as a wrong one here, so this can't be used
    as a second way into another role's account.
    """

    template_name = "accounts/purchasing_login.html"

    def get(self, request):
        return render(request, self.template_name)

    def post(self, request):
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        candidate = User.objects.filter(username__iexact=username).first()
        user, lockout_error = authenticate_with_lockout(
            request, candidate, password, Role.PURCHASING
        )

        if user is None:
            return render(
                request,
                self.template_name,
                {"error": lockout_error or "Invalid username or password."},
            )

        auth_login(request, user)
        return redirect("accounts:select_branch")


class TwoFactorSetupView(LoginRequiredMixin, View):
    """2FA enrollment (Row 17, finalized Row 12.4). Shown the first time
    an Owner/Admin logs in with no confirmed authenticator device yet.
    Generates (or reuses) an UNCONFIRMED device, shows a scannable QR
    code (plus the manual-entry secret as a fallback), and only marks it
    confirmed once the admin proves they actually captured it correctly
    by submitting a currently-valid code back -- at which point a batch
    of one-time backup codes is generated and shown exactly once."""

    template_name = "accounts/two_factor_setup.html"

    def get(self, request):
        device, _ = TOTPDevice.objects.get_or_create(
            user=request.user, confirmed=False, defaults={"name": "default"}
        )
        return render(
            request,
            self.template_name,
            {"secret": _base32_secret(device), "config_url": device.config_url},
        )

    def post(self, request):
        device = TOTPDevice.objects.filter(user=request.user, confirmed=False).first()
        token = request.POST.get("token", "")

        if device is not None and device.verify_token(token):
            device.confirmed = True
            device.save()
            otp_login(request, device)
            backup_codes = generate_backup_codes(request.user)
            return render(
                request, "accounts/two_factor_backup_codes.html", {"backup_codes": backup_codes}
            )

        error_context = {"error": "Incorrect code. Please try again."}
        if device is not None:
            error_context.update(
                {"secret": _base32_secret(device), "config_url": device.config_url}
            )
        return render(request, self.template_name, error_context)


class TwoFactorVerifyView(LoginRequiredMixin, View):
    """2FA verification for an Owner/Admin who already has a confirmed
    device -- the normal repeat-login path, as opposed to first-time
    setup. Accepts either a live TOTP token or a one-time backup code
    (Row 12.4), so a lost authenticator device doesn't lock an Owner/
    Admin out of their own account."""

    template_name = "accounts/two_factor_verify.html"

    def get(self, request):
        return render(request, self.template_name)

    def post(self, request):
        token = request.POST.get("token", "")
        for device in TOTPDevice.objects.filter(user=request.user, confirmed=True):
            if device.verify_token(token):
                otp_login(request, device)
                return redirect("accounts:admin_dashboard")

        if verify_and_consume_backup_code(request.user, token):
            device = TOTPDevice.objects.filter(user=request.user, confirmed=True).first()
            if device is not None:
                otp_login(request, device)
            return redirect("accounts:admin_dashboard")

        return render(
            request,
            self.template_name,
            {"error": "Incorrect code. Please try again."},
        )


@otp_required(login_url="accounts:admin_login")
def regenerate_backup_codes(request):
    """Lets an already-2FA-verified Owner/Admin invalidate their old
    backup codes and generate a fresh set (Row 12.4) -- e.g. after using
    several, or if they suspect an old code sheet was compromised.
    Requires an ALREADY verified session (not just a role check) since
    generating a fresh set of recovery credentials is itself a sensitive
    action."""
    if request.method == "POST":
        backup_codes = generate_backup_codes(request.user)
        return render(
            request, "accounts/two_factor_backup_codes.html", {"backup_codes": backup_codes}
        )
    return render(request, "accounts/two_factor_regenerate_confirm.html")


@role_required(Role.OWNER_ADMIN)
@otp_required(login_url="accounts:admin_login")
def admin_dashboard(request):
    """Dashboard Home (Fig. 3-19/3-28): Branch Performance, KPI cards,
    Sales Analytics + Top Products, Resource Monitoring (raw materials),
    Low Stock Orders Tracking, and the AI-Powered Insights feed.
    Protected by BOTH role (only OWNER_ADMIN) and OTP verification (must
    have completed 2FA this session) -- demonstrates the full enforcement
    chain built in the Admin Shell batch: Admin Login -> 2FA -> here
    (Branch Selection is no longer part of this chain -- see
    TwoFactorVerifyView).

    Renamed from admin_dashboard_placeholder now that it renders real
    content rather than a placeholder; the URL name (accounts:admin_
    dashboard) is unchanged, so nothing else needed updating for the
    rename beyond urls.py's own view reference.

    KPI revenue toggles (?additional=/?exclude_discounts=/?exclude_vat=)
    default to matching the reference screenshot's own default toggle
    states: Include Additional Sales ON, Exclude Discounts OFF, Exclude
    VAT OFF.

    Branch Performance Overview is only meaningful when comparing
    branches against each other -- once a specific branch is selected,
    every other section on this page already shows that branch's own
    numbers, so the template hides this section rather than repeating a
    multi-branch comparison the admin didn't ask to see. Still computed
    unconditionally here (cheap -- a handful of branches) so it's ready
    the moment "All Branches" is selected again.

    Resource Monitoring and Low Stock Orders Tracking are raw-materials
    sections, deliberately NOT scoped to the selected branch: raw
    materials only ever have Inventory rows at the commissary (Week 8's
    design, same reasoning already applied to Production Output above
    and to the Resource Management dashboard, Fig. 3-26) -- a branch
    filter here would silently show empty results for Batangas/Lipa/
    Alangilan every time, masking real restocking alerts rather than
    scoping them usefully.
    """
    branch_id = request.GET.get("branch")
    selected_branch = Branch.objects.filter(pk=branch_id).first() if branch_id else None
    commissary_branch = Branch.objects.filter(is_commissary=True, is_active=True).first()

    include_additional_sales = request.GET.get("additional", "1") == "1"
    exclude_discounts = request.GET.get("exclude_discounts") == "1"
    exclude_vat = request.GET.get("exclude_vat") == "1"

    summary = analytics_services.get_sales_summary_with_toggles(
        branch=selected_branch,
        include_additional_sales=include_additional_sales,
        exclude_discounts=exclude_discounts,
        exclude_vat=exclude_vat,
    )
    branch_performance = analytics_services.get_branch_performance(
        include_additional_sales=include_additional_sales,
        exclude_discounts=exclude_discounts,
        exclude_vat=exclude_vat,
    )
    top_products = list(analytics_services.get_top_products(branch=selected_branch))
    total_units_sold = analytics_services.get_total_units_sold(branch=selected_branch)
    forecast_label = forecasting_services.get_demand_forecast_label(branch=selected_branch)
    resource_status = inventory_services.get_resource_status_summary(branch=selected_branch)
    # Client review (2026-11-09): widened from Product.ProductType.MATERIAL
    # alone to Product.MATERIAL_TYPES (Raw Material + Packaging Material),
    # now that Packaging is its own product_type instead of a MATERIAL row
    # tagged category=PACKAGING -- this panel should still surface a
    # packaging shortage the same way it already surfaces a food-material
    # one.
    material_resource_status = (
        inventory_services.get_resource_status_summary(
            branch=commissary_branch, product_type=Product.MATERIAL_TYPES
        )
        if commissary_branch
        else None
    )
    material_low_stock_alerts = forecasting_services.get_resource_management_dashboard_data()[
        "material_alerts"
    ]
    production_output = production_services.get_total_output()
    insights = forecasting_services.annotate_insight_staleness(
        AIInsight.objects.filter(branch=selected_branch)
        if selected_branch
        else AIInsight.objects.all()[:5]
    )
    critical_alerts = forecasting_services.get_critical_alerts(selected_branch)
    slow_moving = forecasting_services.get_slow_moving_products(selected_branch)
    peak_hour = forecasting_services.get_peak_hour(selected_branch)
    anomalies = forecasting_services.detect_unusual_patterns(selected_branch)

    if selected_branch:
        trend = analytics_services.get_weekly_sales_trend(branch=selected_branch)
        trend_chart = {
            "week_labels": [t["week_label"] for t in trend],
            "series": [
                {
                    "branch_name": selected_branch.name,
                    "revenue": [t["revenue"] for t in trend],
                }
            ],
        }
    else:
        trend_chart = analytics_services.get_weekly_sales_trend_by_branch()

    # Each shown product's share of total_units_sold, not of the top-N
    # subset alone -- so an honest "Others" slice can absorb whatever the
    # ranked list leaves out, and the shown percentages still add up to
    # (approximately, after rounding) 100% of what was actually sold.
    top_products_chart_data = []
    shown_units = 0
    if total_units_sold > 0:
        for p in top_products:
            pct = round((p["units_sold"] / total_units_sold) * 100)
            shown_units += p["units_sold"]
            top_products_chart_data.append(
                {"name": p["product__name"], "units": p["units_sold"], "pct": pct}
            )
        others_units = total_units_sold - shown_units
        if others_units > 0:
            top_products_chart_data.append(
                {
                    "name": "Others",
                    "units": others_units,
                    "pct": round((others_units / total_units_sold) * 100),
                }
            )

    return render(
        request,
        "accounts/admin_dashboard.html",
        {
            "active_nav": "dashboard",
            "branches": Branch.objects.filter(is_active=True, is_commissary=False),
            "selected_branch": selected_branch,
            "summary": summary,
            "branch_performance": branch_performance,
            "top_products": top_products,
            "forecast_label": forecast_label,
            "resource_status": resource_status,
            "material_resource_status": material_resource_status,
            "material_low_stock_alerts": material_low_stock_alerts,
            "production_output": production_output,
            "insights": insights,
            "critical_alerts": critical_alerts,
            "slow_moving": slow_moving,
            "peak_hour": peak_hour,
            "anomalies": anomalies,
            "trend_chart_json": json.dumps(trend_chart),
            "top_products_json": json.dumps(top_products_chart_data),
            "include_additional_sales": include_additional_sales,
            "exclude_discounts": exclude_discounts,
            "exclude_vat": exclude_vat,
        },
    )


@role_required(Role.OWNER_ADMIN)
@otp_required(login_url="accounts:admin_login")
def account_management(request):
    """Account Management (backend gap assessment finding: no in-app way
    to create/edit a staff account, assign branch/role, or reset a PIN --
    today this is only possible via a one-off management command
    (create_branch_cashier_placeholders) or the raw Django admin).
    Protected by both role AND OTP verification, same as admin_dashboard
    -- creating accounts and generating PINs is at least as sensitive as
    anything else gated that way.

    Handles listing + creating here; editing an existing account and
    resetting its PIN are handled by account_edit below, since those
    need a target user already in hand.
    """
    error = None
    generated_pin = None
    created_username = None

    if request.method == "POST":
        try:
            user, generated_pin = create_staff_account(
                username=request.POST.get("username", ""),
                role_name=request.POST.get("role", ""),
                branch_id=request.POST.get("branch") or None,
                password=request.POST.get("password", ""),
                first_name=request.POST.get("first_name", ""),
                last_name=request.POST.get("last_name", ""),
                email=request.POST.get("email", ""),
                employee_id=request.POST.get("employee_id", ""),
                phone_number=request.POST.get("phone_number", ""),
            )
            created_username = user.username
        except AccountManagementError as exc:
            error = str(exc)

    return render(
        request,
        "accounts/account_management.html",
        {
            "active_nav": "accounts",
            "accounts": get_manageable_accounts(),
            "branches": Branch.objects.filter(is_active=True).order_by("name"),
            "role_choices": Role.ROLE_CHOICES,
            "error": error,
            "generated_pin": generated_pin,
            "created_username": created_username,
        },
    )


@role_required(Role.OWNER_ADMIN)
@otp_required(login_url="accounts:admin_login")
def account_edit(request, user_id):
    """Edit an existing staff account (branch, active status, contact
    info) and/or reset its PIN, distinguished by the submitted form's
    `action` field so both actions live on one page without a redirect
    losing the just-generated PIN. Role is deliberately NOT editable
    here -- see update_staff_account's docstring for why."""
    target = get_object_or_404(User, pk=user_id, role__isnull=False)
    error = None
    generated_pin = None

    if request.method == "POST":
        if request.POST.get("action") == "reset_pin":
            try:
                generated_pin = reset_cashier_pin(target)
            except AccountManagementError as exc:
                error = str(exc)
        else:
            try:
                update_staff_account(
                    target,
                    branch_id=request.POST.get("branch") or None,
                    is_active=request.POST.get("is_active") == "on",
                    employee_id=request.POST.get("employee_id", ""),
                    phone_number=request.POST.get("phone_number", ""),
                    first_name=request.POST.get("first_name", ""),
                    last_name=request.POST.get("last_name", ""),
                )
                return redirect("accounts:account_management")
            except AccountManagementError as exc:
                error = str(exc)

    return render(
        request,
        "accounts/account_edit.html",
        {
            "active_nav": "accounts",
            "target": target,
            "branches": Branch.objects.filter(is_active=True).order_by("name"),
            "error": error,
            "generated_pin": generated_pin,
        },
    )
