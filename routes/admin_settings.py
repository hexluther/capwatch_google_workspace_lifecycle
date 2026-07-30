from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app
from flask_login import login_required, current_user

from utils.admin_logging import log_system_change
from utils.permissions import require_superadmin
from utils.system_settings import (
    SETTING_GROUPS,
    get_all_settings,
    save_settings,
    apply_settings_to_runtime,
    validate_settings,
    _parse_env_value,
    managed_setting_keys,
)

admin_settings_bp = Blueprint(
    "admin_settings", __name__, url_prefix="/admin/settings"
)


@admin_settings_bp.route("/", methods=["GET"])
@login_required
@require_superadmin
def system_settings():
    values = get_all_settings()
    return render_template(
        "admin_system_settings.html",
        groups=SETTING_GROUPS,
        values=values,
    )


@admin_settings_bp.route("/", methods=["POST"])
@login_required
@require_superadmin
def save_system_settings():
    submitted = {}
    for key in managed_setting_keys():
        submitted[key] = request.form.get(key, "")

    parsed = {key: _parse_env_value(key, submitted.get(key, "")) for key in managed_setting_keys()}
    errors = validate_settings(parsed)
    if errors:
        for err in errors:
            flash(err, "error")
        return redirect(url_for("admin_settings.system_settings"))

    try:
        save_settings(submitted)
        apply_settings_to_runtime(current_app)
        log_system_change(
            current_user.email,
            "system_settings_update",
            {"keys": list(managed_setting_keys())},
        )
        flash("System settings saved.", "success")
    except ValueError as exc:
        flash(str(exc), "error")

    return redirect(url_for("admin_settings.system_settings"))
