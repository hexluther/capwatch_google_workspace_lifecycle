# routes/admin.py

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, current_app
from flask_login import login_required
from os import getenv, getcwd
from datetime import datetime

from utils.db import get_db
from utils.mail import send_admin_notice, send_token_link, send_admin_reset_notice, send_reset_aware_notifications, send_inactive_notice, send_reactivate_notice
from data.sync import sync_all, _build_email_lookup
from data.confirm_accounts import confirm_selected_accounts
from data.provision_accounts import provision_accounts
from utils.tokens import get_or_create_token
from utils.database import get_credentials_by_capid
from utils.capwatch import load_capwatch_data, load_app_csv_files
from utils.admin_logging import log_admin_session, log_bulk_operation, log_system_change, log_failed_operation, log_activity
from utils.permissions import require_superadmin, require_full_admin, require_admin_or_superadmin, require_admin_or_helper, require_wgcc_or_superadmin
from utils.sync_cooldown import can_perform_sync, get_sync_status_message

# Mail helpers & constants
from utils.mail import TOKEN_LIFESPAN_DAYS
from utils.mail import send_provision_email  # for sending credentials
from utils.env_config import get_workspace_domain

admin_bp = Blueprint("admin", __name__)


def _live_capwatch_status(capid, members_by_capid):
    """
    Interpret current Member.txt row for a CAPID (same active-wing idea as sync / matched).
    Used for admin lists where pending_members fields can be stale after upsert preserves rows.
    """
    key = str(capid).strip() if capid is not None else ""
    m = members_by_capid.get(key)
    if not m:
        return {
            "ok_for_wing": False,
            "summary": "Not in CAPWATCH",
            "unit_live": None,
            "type_live": None,
            "mbr_status_live": None,
        }
    typ = (m.get("Type") or "").strip()
    ms = (m.get("MbrStatus") or "").strip()
    unit = (m.get("Unit") or "").strip()
    if typ == "CADET":
        summary = "Cadet (not this workflow)"
    elif typ not in ("SENIOR", "FIFTY YEAR"):
        summary = f"Type: {typ or '?'}"
    elif ms != "ACTIVE":
        summary = f"MbrStatus: {ms or '?'}"
    elif unit == "000":
        summary = "Unit 000"
    elif unit == "999":
        summary = "Unit 999"
    else:
        summary = "Active in wing"
    ok = typ in ("SENIOR", "FIFTY YEAR") and ms == "ACTIVE" and unit not in ("000", "999")
    return {
        "ok_for_wing": ok,
        "summary": summary,
        "unit_live": unit or None,
        "type_live": typ or None,
        "mbr_status_live": ms or None,
    }


@admin_bp.route("/")
@login_required
@require_admin_or_helper
def dashboard():
    """
    Render the main Admin Dashboard menu with statistics.
    """
    from flask_login import current_user
    from utils.google_workspace import get_workspace_users
    
    db = get_db()
    
    # Calculate statistics
    stats = {}
    
    # Total matched accounts (from match_results)
    # Filter to only count matches that are currently valid in CAPWATCH
    # (matching the logic used in /admin/matched page for consistency)
    capwatch_dir = getenv("CAPWATCH_DIR")
    members, contacts = load_capwatch_data(capwatch_dir)
    
    # Build valid members set (same criteria as matched page)
    valid_capids = {
        m["CAPID"]
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
           and m.get("MbrStatus") == "ACTIVE"
           and m.get("Unit") not in ("999", "000")
    }
    
    # Count only matched accounts that are also valid in CAPWATCH
    raw_matches = list(db.match_results.find({}, {"capid": 1}))
    stats['matched_count'] = sum(1 for r in raw_matches if r.get("capid") in valid_capids)
    
    # Total workspace users
    workspace_users = []
    try:
        workspace_users = get_workspace_users()
        stats['workspace_users_count'] = len(workspace_users)
    except Exception as e:
        current_app.logger.warning(f"Failed to fetch workspace users for stats: {e}")
        stats['workspace_users_count'] = 0
    
    # Total managed by script (matched + all in pending_members)
    stats['pending_members_total'] = db.pending_members.count_documents({})
    stats['total_managed'] = stats['matched_count'] + stats['pending_members_total']
    
    # Calculate discrepancy the same way as the discrepancy page (check each workspace user)
    # Get all CAPIDs and emails the script knows about
    known_capids = set()
    for match in db.match_results.find({}, {"capid": 1}):
        capid = match.get("capid")
        if capid:
            known_capids.add(str(capid))
    for pending in db.pending_members.find({}, {"CAPID": 1}):
        capid = pending.get("CAPID")
        if capid:
            known_capids.add(str(capid))
    
    known_emails = set()
    for match in db.match_results.find({}, {"primary_email": 1, "email": 1}):
        email = match.get("primary_email") or match.get("email")
        if email:
            known_emails.add(email.lower())
    for pending in db.pending_members.find({}, {"workspace_email": 1, "contact_email": 1, "Email": 1, "email": 1}):
        for field in ["workspace_email", "contact_email", "Email", "email"]:
            email = pending.get(field)
            if email:
                known_emails.add(str(email).lower())
    
    # Get reserved accounts (don't count as discrepancy)
    reserved_accounts = {doc["primary_email"] for doc in db.reserved_accounts.find({}, {"primary_email": 1})}
    
    # Count unmanaged workspace users
    unmanaged_count = 0
    for user in workspace_users:
        primary_email = user.get("primaryEmail", "").lower()
        is_managed = False
        
        # Check by email
        if primary_email in known_emails:
            is_managed = True
        
        # Check by CAPID
        custom_schemas = user.get("customSchemas", {})
        cap_schema = custom_schemas.get("CAP", {})
        capid = cap_schema.get("CAPID")
        if capid:
            capid_str = str(capid).strip()
            if capid_str in known_capids:
                is_managed = True
        
        # Don't count reserved accounts as discrepancy
        if not is_managed and primary_email not in reserved_accounts:
            unmanaged_count += 1
    
    stats['discrepancy'] = unmanaged_count
    
    # Workflow stats
    stats['pending_login_count'] = db.pending_members.count_documents({"status": "PENDING_LOGIN"})
    stats['never_logged_in_count'] = db.pending_members.count_documents({"status": "PROVISIONED_NO_LOGIN"})
    stats['discovered_accounts_count'] = db.pending_members.count_documents({"status": "DISCOVERED_ACCOUNT_NO_LOGIN"})
    stats['unmatched_count'] = db.pending_members.count_documents({"status": {"$exists": False}})
    
    # Pending Members: All users in pending_members EXCEPT never-logged-in users (those still in active workflow)
    stats['pending_members_count'] = db.pending_members.count_documents({
        "status": {"$nin": ["PROVISIONED_NO_LOGIN", "DISCOVERED_ACCOUNT_NO_LOGIN"]}
    })
    
    # Get CAPWATCH download date
    try:
        from utils.capwatch_monitor import get_download_date_from_file
        capwatch_date = get_download_date_from_file()
        if capwatch_date:
            stats['capwatch_date'] = capwatch_date.strftime("%m-%d-%Y %H:%M:%S")
        else:
            stats['capwatch_date'] = "N/A"
    except Exception as e:
        current_app.logger.warning(f"Failed to get CAPWATCH date: {e}")
        stats['capwatch_date'] = "N/A"
    
    # Failed/Stuck
    stats['failed_stuck_count'] = db.pending_members.count_documents({
        "status": {"$in": ["PROVISION_FAILED", "TOS_EMAIL_FAILED", "MANUAL_REVIEW_NEEDED"]}
    })
    
    # TOS reminders sent
    stats['tos_reminders_count'] = db.pending_members.count_documents({
        "tos_reminder_count": {"$gt": 0}
    })
    
    # Get USERNAME_METHOD for display
    from utils.email_generation import get_username_method
    import os
    username_method = get_username_method()
    workspace_domain = get_workspace_domain()
    
    return render_template("admin_dashboard.html", stats=stats, username_method=username_method, workspace_domain=workspace_domain)


# ---- WGCC Add Cadet (Wing Commander or Super Admin only) ----

@admin_bp.route("/wgcc_add_cadet", methods=["GET"])
@login_required
@require_wgcc_or_superadmin
def wgcc_add_cadet():
    """WGCC Add Cadet page: search cadets, select domain, send TOS + parent consent."""
    return render_template("admin_wgcc_add_cadet.html")


@admin_bp.route("/wgcc_add_cadet/search", methods=["POST"])
@login_required
@require_wgcc_or_superadmin
def wgcc_add_cadet_search():
    """Search cadets by name or CAPID (Member.txt Type=CADET)."""
    capwatch_dir = getenv("CAPWATCH_DIR", "").strip()
    if not capwatch_dir:
        return jsonify({"error": "CAPWATCH_DIR not configured", "results": []}), 200
    from utils.wgcc_cadet import search_cadets
    q = (request.get_json() or {}).get("q", "") or request.form.get("q", "")
    results = search_cadets(capwatch_dir, q, limit=50)
    return jsonify({"results": results})


@admin_bp.route("/wgcc_add_cadet/validate", methods=["POST"])
@login_required
@require_wgcc_or_superadmin
def wgcc_add_cadet_validate():
    """Validate cadet: age >= 13 and at least one CADET PARENT EMAIL. Returns ok or error message."""
    data = request.get_json() or {}
    capid = (data.get("capid") or "").strip()
    if not capid:
        return jsonify({"ok": False, "error": "CAPID required"}), 400
    capwatch_dir = getenv("CAPWATCH_DIR", "").strip()
    if not capwatch_dir:
        return jsonify({"ok": False, "error": "CAPWATCH_DIR not configured"}), 400
    from utils.wgcc_cadet import get_cadet_contacts
    info = get_cadet_contacts(capwatch_dir, capid)
    if not info.get("member"):
        return jsonify({"ok": False, "error": "Cadet not found in CAPWATCH"}), 200
    if not info.get("age_ok"):
        return jsonify({
            "ok": False,
            "error": "Cadet must be at least 13 years old (COPPA). No account can be created.",
            "age_years": info.get("age_years"),
        }), 200
    if not info.get("parent_emails"):
        return jsonify({
            "ok": False,
            "error": "No parent/guardian email on file (Type: CADET PARENT EMAIL). Cannot proceed without parental consent.",
        }), 200
    return jsonify({
        "ok": True,
        "member": info["member"],
        "cadet_emails": info["cadet_emails"],
        "parent_emails": info["parent_emails"],
    })


@admin_bp.route("/wgcc_add_cadet/domains", methods=["GET"])
@login_required
@require_wgcc_or_superadmin
def wgcc_add_cadet_domains():
    """Return list of valid workspace domains from Google Workspace API."""
    from utils.google_workspace import get_workspace_domains
    domains = get_workspace_domains()
    return jsonify({"domains": domains})


@admin_bp.route("/wgcc_add_cadet/submit", methods=["POST"])
@login_required
@require_wgcc_or_superadmin
def wgcc_add_cadet_submit():
    """Create cadet pending_members record, tokens, send cadet TOS invite and parent consent emails to all parents."""
    data = request.get_json() or {}
    capid = (data.get("capid") or "").strip()
    selected_domain = (data.get("selected_domain") or "").strip()
    notes = (data.get("notes") or "").strip()
    parent_notes = (data.get("parent_notes") or "").strip()
    if not capid or not selected_domain:
        return jsonify({"ok": False, "error": "CAPID and domain are required"}), 400

    capwatch_dir = getenv("CAPWATCH_DIR", "").strip()
    if not capwatch_dir:
        return jsonify({"ok": False, "error": "CAPWATCH_DIR not configured"}), 400
    from utils.wgcc_cadet import get_cadet_contacts
    info = get_cadet_contacts(capwatch_dir, capid)
    if not info.get("member"):
        return jsonify({"ok": False, "error": "Cadet not found"}), 400
    if not info.get("age_ok") or not info.get("parent_emails"):
        return jsonify({"ok": False, "error": "Validation failed (age or parent email)"}), 400

    from utils.tokens import generate_token
    from utils.tokens import mark_token_used
    from utils.mail import send_cadet_tos_invite, send_parent_consent
    from utils.template_store import get_template

    db = get_db()
    # Check if already in pending_members with a cadet flow
    existing = db.pending_members.find_one({"CAPID": capid})
    if existing and existing.get("status") in ("TOS_SENT", "TOS_ACCEPTED", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"):
        return jsonify({"ok": False, "error": "This cadet already has an active TOS or account flow."}), 400

    member = info["member"]
    cadet_emails = info["cadet_emails"]
    parent_emails = list(dict.fromkeys(info["parent_emails"]))

    if not cadet_emails:
        return jsonify({"ok": False, "error": "No contact email on file for the cadet."}), 400

    cadet_email = cadet_emails[0]

    # Create cadet TOS token
    cadet_token = generate_token(capid, "cadet_tos")
    # Create one parent_consent token per parent (same CAPID for grouping; we'll invalidate siblings when one completes)
    parent_tokens = []
    for _ in parent_emails:
        parent_tokens.append(generate_token(capid, "parent_consent"))

    # Insert pending_members record (cadet flow)
    from utils.capwatch import load_chaplain_capids
    chaplain_capids = load_chaplain_capids(capwatch_dir)

    now = datetime.utcnow()
    doc = {
        "CAPID": capid,
        "NameFirst": member.get("NameFirst", ""),
        "NameLast": member.get("NameLast", ""),
        "Rank": member.get("Rank", ""),
        "Unit": member.get("Unit", ""),
        "status": "TOS_SENT",
        "tos_sent_at": now,
        "is_cadet": True,
        "is_chaplain": capid in chaplain_capids,
        "selected_domain": selected_domain,
        "parent_consent_received_at": None,
        "cadet_tos_accepted_at": None,
        "parent_consent_tokens": parent_tokens,
        "wgcc_notes": notes,
        "wgcc_parent_notes": parent_notes,
        "matched_at": now,
    }
    db.pending_members.update_one(
        {"CAPID": capid},
        {"$set": doc},
        upsert=True,
    )

    # Send cadet TOS invite (cadet_tos_template + cadet_tos_invite template for email body)
    try:
        send_cadet_tos_invite(
            capid=capid,
            first_name=member.get("NameFirst", ""),
            last_name=member.get("NameLast", ""),
            rank=member.get("Rank", ""),
            email=cadet_email,
            token=cadet_token,
            selected_domain=selected_domain,
            notes=notes,
        )
    except Exception as e:
        current_app.logger.exception("WGCC Add Cadet: send cadet TOS invite failed")
        db.pending_members.update_one({"CAPID": capid}, {"$set": {"status": "TOS_EMAIL_FAILED", "last_error": str(e)}})
        return jsonify({"ok": False, "error": f"Failed to send cadet TOS email: {e}"}), 500

    # Send parent consent to each parent (each has its own token)
    for idx, parent_email in enumerate(parent_emails):
        try:
            send_parent_consent(
                capid=capid,
                cadet_name=f"{member.get('NameFirst', '')} {member.get('NameLast', '')}".strip(),
                parent_email=parent_email,
                token=parent_tokens[idx],
                selected_domain=selected_domain,
                notes=parent_notes,
            )
        except Exception as e:
            current_app.logger.warning("WGCC Add Cadet: send parent consent to %s failed: %s", parent_email, e)
            # Continue sending to other parents

    return jsonify({
        "ok": True,
        "message": "Cadet TOS and parent consent emails sent.",
        "cadet_email": cadet_email,
        "parent_emails": parent_emails,
    })


@admin_bp.route("/sync_json")
@login_required
@require_admin_or_superadmin
def sync_json():
    """
    AJAX-driven on-demand refresh of Workspace & CAPWATCH match data.
    Returns JSON when complete. Enforces 12-hour cooldown between syncs.
    """
    from flask_login import current_user
    
    # Check if user is superadmin - superadmins bypass cooldown
    email = current_user.email.lower() if current_user.email else ""
    superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
    is_superadmin = email in superadmin_emails
    
    # Check sync cooldown (only for non-superadmins)
    if not is_superadmin:
        can_sync, last_sync, next_allowed = can_perform_sync()
        if not can_sync:
            return jsonify({
                "status": "error", 
                "message": get_sync_status_message()
            }), 429  # Too Many Requests
    
    try:
        # Log sync initiation to debug log
        from utils.debug_logger import get_debug_logger
        debug_logger = get_debug_logger()
        debug_logger.info("=" * 80)
        debug_logger.info("=== MANUAL SYNC INITIATED BY USER ===")
        debug_logger.info(f"User: {current_user.email} (ID: {current_user.id})")
        debug_logger.info(f"Timestamp: {datetime.utcnow().isoformat()}")
        debug_logger.info("=" * 80)
        
        log_system_change(current_user.id, "sync_operation", {"type": "manual_sync"})
        sync_all()
        
        # Log manual sync to activity log
        try:
            from utils.capwatch_monitor import get_download_date_from_file
            download_date = get_download_date_from_file()
            log_activity(
                current_user.id,
                "sync",
                f"Manual CAPWATCH sync completed" + (f" - Download date: {download_date}" if download_date else ""),
                {"type": "manual_sync", "download_date": download_date} if download_date else {"type": "manual_sync"}
            )
        except Exception as log_error:
            current_app.logger.error(f"[sync_json] Error logging activity: {log_error}")
        
        debug_logger.info("=" * 80)
        debug_logger.info("=== MANUAL SYNC COMPLETED SUCCESSFULLY ===")
        debug_logger.info(f"Completed at: {datetime.utcnow().isoformat()}")
        debug_logger.info("=" * 80)
        
        return jsonify({"status": "ok", "message": "Sync completed successfully"})
    except Exception as e:
        from utils.debug_logger import get_debug_logger
        debug_logger = get_debug_logger()
        debug_logger.error("=" * 80)
        debug_logger.error("=== MANUAL SYNC FAILED ===")
        debug_logger.error(f"User: {current_user.email} (ID: {current_user.id})")
        debug_logger.error(f"Error: {str(e)}", exc_info=True)
        debug_logger.error(f"Failed at: {datetime.utcnow().isoformat()}")
        debug_logger.error("=" * 80)
        
        current_app.logger.error(f"Sync failed: {str(e)}", exc_info=True)
        return jsonify({
            "status": "error", 
            "message": f"Sync failed: {str(e)}"
        }), 500

@admin_bp.route("/sync_status")
@login_required
@require_admin_or_superadmin
def sync_status():
    """Get sync status without triggering a sync"""
    can_sync, last_sync, next_allowed = can_perform_sync()
    if can_sync:
        return jsonify({"status": "available", "message": "Sync available"})
    else:
        return jsonify({
            "status": "error", 
            "message": get_sync_status_message()
        }), 429

@admin_bp.route("/sync_debug")
@login_required
@require_admin_or_superadmin
def sync_debug():
    """Debug endpoint to check what sync_json returns"""
    try:
        from flask_login import current_user
        log_system_change(current_user.id, "sync_operation", {"type": "manual_sync"})
        sync_all()
        return "Sync completed successfully - check logs"
    except Exception as e:
        return f"Sync failed: {str(e)}", 500

@admin_bp.route("/unmatched")
@login_required
@require_admin_or_helper
def review_unmatched():
    """
    Displays all unmatched (pending) users not yet confirmed.
    """
    db = get_db()
    users = list(db.pending_members.find(
        {
            "confirmed": {"$ne": True},
            "status": {"$exists": False}  # Only show users without a status field (truly unmatched)
        },
        {'_id': 0}
    ))

    # sorting logic
    sort_by = request.args.get("sort_by", "CAPID")
    order = request.args.get("order", "asc")
    reverse = (order == "desc")
    
    print(f"[DEBUG] Sorting by {sort_by}, order={order}, reverse={reverse}")
    print(f"[DEBUG] Users count: {len(users)}")
    if users:
        print(f"[DEBUG] Sample CAPID: {users[0].get('CAPID', 'NO_CAPID')}")
    
    valid_keys = {"CAPID", "Rank", "NameLast", "NameFirst", "Unit", "MatchCode", "matched_at", "first_seen_unmatched"}
    if sort_by in valid_keys:
        if sort_by == "CAPID":
            users.sort(key=lambda u: int(u["CAPID"]) if str(u.get("CAPID", "")).isdigit() else 0, reverse=reverse)
        elif sort_by == "first_seen_unmatched":
            # Sort by persistent first-seen timestamp; place missing last
            from datetime import datetime
            users.sort(key=lambda u: u.get("first_seen_unmatched") or datetime.min, reverse=reverse)
        elif sort_by == "matched_at":
            # Sort by datetime if present; place missing dates last
            from datetime import datetime
            users.sort(key=lambda u: u.get("matched_at") or datetime.min, reverse=reverse)
        else:
            users.sort(key=lambda u: u.get(sort_by, ""), reverse=reverse)
    
    if users:
        print(f"[DEBUG] After sort - first CAPID: {users[0].get('CAPID')}")
    
    next_order = "desc" if order == "asc" else "asc"

    return render_template(
        "admin_unmatched.html",
        users=users,
        sort_by=sort_by,
        order=order,
        next_order=next_order,
        is_admin_helper=False,
        count=len(users)
    )

@admin_bp.route("/pending")
@login_required
@require_admin_or_helper
def review_pending():
    """
    Displays only those pending-members which have been confirmed.
    """
    db = get_db()
    track = request.args.get("track", "all")  # all | automated | manual
    pending = list(db.pending_members.find(
        {
            "status": {"$exists": True, "$nin": ["PROVISIONED_NO_LOGIN", "matched"]}  # Exclude PROVISIONED_NO_LOGIN and matched (they have their own pages)
        },
        {'_id': 0}
    ))

    # Filter by provisioning track
    if track == "automated":
        pending = [u for u in pending if u.get("automated_provisioning")]
    elif track == "manual":
        pending = [u for u in pending if not u.get("automated_provisioning")]

    # sorting logic
    sort_by = request.args.get("sort_by", "status")
    order = request.args.get("order", "asc")
    reverse = (order == "desc")
    valid_keys = {"CAPID", "Rank", "NameLast", "NameFirst", "Unit", "MatchCode", "status", "matched_at"}
    if sort_by in valid_keys:
        if sort_by == "CAPID":
            pending.sort(key=lambda u: int(u["CAPID"]) if str(u.get("CAPID", "")).isdigit() else 0, reverse=reverse)
        elif sort_by == "matched_at":
            # Handle datetime sorting - use None for missing dates to sort them last
            pending.sort(key=lambda u: u.get("matched_at") or datetime.min, reverse=reverse)
        else:
            pending.sort(key=lambda u: u.get(sort_by, ""), reverse=reverse)
    
    next_order = "desc" if order == "asc" else "asc"

    return render_template(
        "admin_pending.html",
        pending=pending,
        sort_by=sort_by,
        order=order,
        next_order=next_order,
        track=track,
        count=len(pending)
    )

@admin_bp.route("/matched")
@login_required
@require_admin_or_helper
def review_matched():
    """
    Displays CAPIDs already matched into Workspace, with their match type.
    """
    capwatch_dir = getenv("CAPWATCH_DIR")
    members, contacts = load_capwatch_data(capwatch_dir)
    nickname_map, reserved_set = load_app_csv_files()

    valid = {
        m["CAPID"]: m
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
           and m.get("MbrStatus") == "ACTIVE"
           and m.get("Unit") not in ("999", "000")
    }

    db = get_db()
    raw_matches = list(db.match_results.find({}, {'_id': 0}))

    # Build CAPID -> workspace email mapping
    # Fetch workspace users to get their CAPIDs and emails
    capid_to_email = {}
    try:
        from utils.google_workspace import get_workspace_users
        workspace_users = get_workspace_users()
        for user in workspace_users:
            primary_email = user.get("primaryEmail", "")
            if not primary_email:
                continue
            # Extract CAPID from custom schema
            capid = (
                user.get("customSchemas", {})
                .get("CAP", {})
                .get("CAPID")
            )
            if capid:
                capid_to_email[str(capid)] = primary_email
    except Exception as e:
        current_app.logger.warning(f"Failed to fetch workspace users for email mapping: {e}")

    matched = []
    for r in raw_matches:
        capid = r["capid"]
        code = r["match_code"]
        m = valid.get(capid)
        if not m:
            continue
        matched.append({
            "CAPID":     capid,
            "Rank":      m.get("Rank", ""),
            "NameLast":  m.get("NameLast", ""),
            "NameFirst": m.get("NameFirst", ""),
            "Unit":      m.get("Unit", ""),
            "WorkspaceEmail": capid_to_email.get(str(capid), ""),
            "MatchCode": code
        })

    # sorting logic
    sort_by = request.args.get("sort_by", "CAPID")
    order = request.args.get("order", "asc")
    reverse = (order == "desc")
    valid_keys = {"CAPID", "Rank", "NameLast", "NameFirst", "Unit", "WorkspaceEmail", "MatchCode"}
    if sort_by in valid_keys:
        if sort_by == "CAPID":
            matched.sort(key=lambda u: int(u["CAPID"]) if u["CAPID"].isdigit() else 0, reverse=reverse)
        else:
            matched.sort(key=lambda u: u.get(sort_by, ""), reverse=reverse)
    next_order = "desc" if order == "asc" else "asc"

    return render_template(
        "admin_matched.html",
        matched=matched,
        sort_by=sort_by,
        order=order,
        next_order=next_order,
        count=len(matched)
    )

@admin_bp.route("/review")
@login_required
@require_admin_or_helper
def review_legacy_redirect():
    """
    Legacy shim: redirect /admin/review → /admin/unmatched
    """
    return redirect(url_for("admin.review_unmatched"))

@admin_bp.route("/confirm", methods=["POST"])
@login_required
@require_superadmin
def confirm_accounts():
    """
    Marks selected CAPIDs as confirmed for TOS invites.
    """
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]  # Remove None values
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.review_pending"))
    
    new, skipped = confirm_selected_accounts(selected_capids)
    flash(f"Confirmed {new} new records; {skipped} skipped.", "success")
    return redirect(url_for("admin.review_pending"))

@admin_bp.route("/automated_provisioning", methods=["POST"])
@login_required
@require_full_admin
def automated_provisioning():
    """Start automated provisioning workflow for selected accounts."""
    from flask_login import current_user
    from data.sync import _build_email_lookup
    from utils.tokens import get_or_create_token
    from utils.mail import send_token_link
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success, log_database_operation
    
    debug_logger = get_debug_logger()
    
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]  # Remove None values
    
    if not selected_capids:
        debug_logger.warning("No valid CAPIDs selected for automated provisioning")
        flash("No valid CAPIDs selected for automated provisioning.", "warning")
        return redirect(url_for("admin.review_unmatched"))
    
    debug_logger.info(f"=== AUTOMATED PROVISIONING STARTED ===")
    debug_logger.info(f"ADMIN_USER: {current_user.id}")
    debug_logger.info(f"SELECTED_CAPIDS: {selected_capids}")
    debug_logger.info(f"TOTAL_SELECTED: {len(selected_capids)}")
    
    # Log bulk operation
    log_bulk_operation(current_user.id, "automated_provisioning", selected_capids, {"count": len(selected_capids)})
    
    db = get_db()
    debug_logger.info(f"Database connection established: {db.name}")
    
    # Build email lookup with debugging
    log_provisioning_step("Building email lookup", total_capids=len(selected_capids))
    try:
        email_lookup = _build_email_lookup()
        debug_logger.info(f"Email lookup built successfully, found {len(email_lookup)} CAPIDs with email data")
    except Exception as e:
        log_provisioning_error("Building email lookup", "ALL", e)
        raise
    
    processed_count = 0
    failed_count = 0
    
    # Process users in smaller batches to avoid timeouts
    batch_size = 5  # Smaller batch size
    debug_logger.info(f"Processing in batches of {batch_size}")
    
    for i in range(0, len(selected_capids), batch_size):
        batch = selected_capids[i:i + batch_size]
        debug_logger.info(f"Processing batch {i//batch_size + 1}: {batch}")
        
        for capid in batch:
            debug_logger.info(f"=== PROCESSING CAPID {capid} ===")
            
            try:
                # IMMEDIATELY mark user as in progress to move them to pending view
                log_provisioning_step("Setting PROVISIONING_INITIATED status", capid=capid)
                
                update_query = {
                    "status": "PROVISIONING_INITIATED",
                    "automated_provisioning": True,
                    "provision_started_at": datetime.utcnow()
                }
                
                result = db.pending_members.update_one(
                    {"CAPID": capid},
                    {"$set": update_query}
                )
                
                log_database_operation(
                    "update_one", "pending_members", 
                    query={"CAPID": capid}, 
                    update={"$set": update_query}, 
                    result=f"matched={result.matched_count}, modified={result.modified_count}"
                )
                
                if result.matched_count == 0:
                    log_provisioning_error("Database update", capid, "User not found in pending_members")
                    failed_count += 1
                    continue
                
                # Get user data
                log_provisioning_step("Fetching user data", capid=capid)
                user = db.pending_members.find_one({"CAPID": capid})
                
                if not user:
                    log_provisioning_error("User lookup", capid, "User not found after update")
                    failed_count += 1
                    continue
                
                debug_logger.info(f"User data retrieved: {user}")
                
                # Get contact email
                log_provisioning_step("Getting contact email", capid=capid)
                email = user.get("Email") or user.get("email")
                debug_logger.info(f"Direct email from user data: {email}")
                
                if not email:
                    log_provisioning_step("Looking up email in CAPWATCH data", capid=capid)
                    candidates = email_lookup.get(capid, [])
                    debug_logger.info(f"Email candidates from lookup: {candidates}")
                    
                    if candidates:
                        email = candidates[0]
                        debug_logger.info(f"Selected email from candidates: {email}")
                
                if not email:
                    log_provisioning_error("Email lookup", capid, "No email address found")
                    
                    error_update = {
                        "status": "TOS_EMAIL_FAILED",
                        "last_error": "No email address found"
                    }
                    
                    db.pending_members.update_one(
                        {"CAPID": capid},
                        {"$set": error_update}
                    )
                    
                    log_database_operation(
                        "update_one", "pending_members",
                        query={"CAPID": capid},
                        update={"$set": error_update}
                    )
                    
                    failed_count += 1
                    continue
                
                # Create TOS token and send email
                log_provisioning_step("Creating TOS token", capid=capid, email=email)
                try:
                    token = get_or_create_token(capid, "TOS")
                    debug_logger.info(f"TOS token created: {token[:20]}...")
                except Exception as e:
                    log_provisioning_error("Token creation", capid, e, email=email)
                    raise
                
                log_provisioning_step("Sending TOS email", capid=capid, email=email, token=token[:20])
                try:
                    send_token_link(
                        capid=capid,
                        first_name=user.get("NameFirst", ""),
                        last_name=user.get("NameLast", ""),
                        token=token,
                        email=email
                    )
                    log_provisioning_success("TOS email sent", capid, email=email)
                except Exception as e:
                    log_provisioning_error("TOS email sending", capid, e, email=email)
                    raise
                
                # Update to pending TOS status
                log_provisioning_step("Setting TOS_SENT status", capid=capid)
                
                final_update = {
                    "status": "TOS_SENT",
                    "confirmed": True,
                    "tos_sent_at": datetime.utcnow(),
                    "contact_email": email,
                    "last_error": None
                }
                
                result = db.pending_members.update_one(
                    {"CAPID": capid},
                    {"$set": final_update}
                )
                
                log_database_operation(
                    "update_one", "pending_members",
                    query={"CAPID": capid},
                    update={"$set": final_update},
                    result=f"matched={result.matched_count}, modified={result.modified_count}"
                )
                
                log_provisioning_success("Automated provisioning completed", capid, email=email)
                processed_count += 1
                
            except Exception as e:
                log_provisioning_error("Automated provisioning", capid, e, email=email if 'email' in locals() else None)
                current_app.logger.error(f"[automated_provisioning] Failed for CAPID {capid}: {e}", exc_info=True)
                
                error_update = {
                    "status": "PROVISION_FAILED",
                    "last_error": str(e)
                }
                
                db.pending_members.update_one(
                    {"CAPID": capid},
                    {"$set": error_update}
                )
                
                log_database_operation(
                    "update_one", "pending_members",
                    query={"CAPID": capid},
                    update={"$set": error_update}
                )
                
                failed_count += 1
    
    debug_logger.info(f"=== AUTOMATED PROVISIONING COMPLETED ===")
    debug_logger.info(f"PROCESSED: {processed_count}")
    debug_logger.info(f"FAILED: {failed_count}")
    debug_logger.info(f"TOTAL: {len(selected_capids)}")
    
    if processed_count > 0:
        flash(f"Successfully started automated provisioning for {processed_count} user(s).", "success")
    if failed_count > 0:
        flash(f"Failed to process {failed_count} user(s). Check pending list for details.", "warning")
    
    return redirect(url_for("admin.review_unmatched"))


@admin_bp.route("/reset_failed_users", methods=["POST"])
@login_required
@require_admin_or_superadmin
def reset_failed_users():
    """Reset users with PROVISION_FAILED status back to UNMATCHED"""
    from flask_login import current_user
    from utils.debug_logger import get_debug_logger, log_database_operation
    
    debug_logger = get_debug_logger()
    debug_logger.info("=== RESET FAILED USERS STARTED ===")
    
    db = get_db()
    
    # Find all users with PROVISION_FAILED status
    failed_users = list(db.pending_members.find({"status": "PROVISION_FAILED"}))
    
    debug_logger.info(f"Found {len(failed_users)} users with PROVISION_FAILED status")
    
    if not failed_users:
        debug_logger.info("No users with PROVISION_FAILED status found")
        flash("No users with PROVISION_FAILED status found.", "info")
        return redirect(url_for("admin.review_pending"))
    
    # Reset them to unmatched status
    capids = [user["CAPID"] for user in failed_users]
    debug_logger.info(f"Resetting CAPIDs: {capids}")
    
    result = db.pending_members.update_many(
        {"CAPID": {"$in": capids}},
        {"$unset": {
            "status": "",
            "last_error": "",
            "provision_started_at": "",
            "automated_provisioning": ""
        }}
    )
    
    debug_logger.info(f"Reset operation result: matched={result.matched_count}, modified={result.modified_count}")
    
    log_database_operation(
        "update_many", "pending_members",
        query={"CAPID": {"$in": capids}},
        update={"$unset": {"status": "", "last_error": "", "provision_started_at": "", "automated_provisioning": ""}},
        result=f"matched={result.matched_count}, modified={result.modified_count}"
    )
    
    # Log the bulk operation
    log_bulk_operation(current_user.id, "reset_failed_users", capids, {
        "count": len(capids),
        "message": f"Reset {result.modified_count} failed users to UNMATCHED status"
    })
    
    flash(f"Reset {result.modified_count} users from PROVISION_FAILED back to UNMATCHED. They will now appear in the unmatched list for retry.", "success")
    debug_logger.info("=== RESET FAILED USERS COMPLETED ===")
    return redirect(url_for("admin.review_pending"))

@admin_bp.route("/automated_provisioning_individual", methods=["POST"])
@login_required
@require_full_admin
def automated_provisioning_individual():
    """Start automated provisioning for a single account (Admin Helpers allowed)."""
    from flask_login import current_user
    db = get_db()
    
    capid = request.form.get("capid")
    if not capid:
        flash("No CAPID provided.", "warning")
        return redirect(url_for("admin.review_unmatched"))
    
    # Find the user
    user = db.pending_members.find_one({"CAPID": capid})
    if not user:
        flash(f"User with CAPID {capid} not found.", "warning")
        return redirect(url_for("admin.review_unmatched"))
    
    # Check current status - don't proceed if already TOS_SENT or beyond
    current_status = user.get("status", "UNMATCHED")
    if current_status in ["TOS_SENT", "TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]:
        flash(f"User {capid} already has status '{current_status}' - cannot start automated provisioning.", "warning")
        return redirect(url_for("admin.review_unmatched"))
    if current_status != "UNMATCHED":
        flash(f"User {capid} is already in status {current_status}.", "warning")
        return redirect(url_for("admin.review_unmatched"))
    
    # Set to automated provisioning track (atomic update - only if status allows)
    result = db.pending_members.update_one(
        {
            "CAPID": capid,
            "status": {"$nin": ["TOS_SENT", "TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]}
        },
        {"$set": {
            "status": "TOS_SENT",
            "automated_provisioning": True,
            "confirmed": True,
            "tos_sent_at": datetime.utcnow()
        }}
    )
    
    if result.modified_count > 0:
        # Log the action
        log_activity(current_user.id, "individual_automated_provisioning", {
            "capid": capid,
            "user_role": "Admin Helper" if current_user.email.lower() in current_app.config.get("ADMIN_HELPER_EMAILS", []) else "Admin"
        })
        
        # Send TOS invitation
        try:
            from utils.tokens import get_or_create_token
            from utils.mail import send_token_link
            
            token = get_or_create_token(capid, "TOS")
            first_name = user.get("NameFirst", "")
            last_name = user.get("NameLast", "")
            
            # Try to get contact email
            contact_email = user.get("Email") or user.get("contact_email")
            if not contact_email:
                # Fallback to CAPWATCH data
                from data.sync import _build_email_lookup
                email_lookup = _build_email_lookup()
                candidates = email_lookup.get(capid, [])
                contact_email = candidates[0] if candidates else None
            
            if contact_email:
                send_token_link(capid, first_name, last_name, token, contact_email)
                db.pending_members.update_one(
                    {"CAPID": capid},
                    {"$set": {"contact_email": contact_email}},
                )
                flash(f"Started automated provisioning for {first_name} {last_name} (CAPID: {capid}). TOS invitation sent.", "success")
            else:
                flash(f"Started automated provisioning for CAPID {capid}, but no contact email found. Please check manually.", "warning")
                
        except ValueError as e:
            # This is the guard from send_token_link - user already has TOS_SENT or beyond
            current_app.logger.warning(f"[automated_provisioning] CAPID={capid} - {e}")
            flash(f"CAPID {capid}: {e}", "warning")
        except Exception as e:
            current_app.logger.error(f"Failed to send TOS for individual automated provisioning {capid}: {e}")
            flash(f"Started automated provisioning for CAPID {capid}, but failed to send TOS invitation.", "warning")
    elif result.matched_count == 0:
        flash(f"CAPID {capid} status changed during processing - cannot start automated provisioning.", "warning")
    else:
        flash(f"Failed to update status for CAPID {capid}.", "error")
    
    return redirect(url_for("admin.review_unmatched"))

@admin_bp.route("/resend_tos", methods=["POST"])
@login_required
@require_full_admin
def resend_tos():
    """Resend TOS to expired, failed, or already-sent users."""
    db = get_db()
    
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]  # Remove None values
    
    if not selected_capids:
        flash("No valid CAPIDs selected for TOS resend.", "warning")
        return redirect(url_for("admin.review_pending"))
    
    sent = 0
    failed = 0
    
    email_lookup = _build_email_lookup()
    
    for capid in selected_capids:
        try:
            user = db.pending_members.find_one({"CAPID": capid})
            if not user:
                failed += 1
                continue
            
            # Check if user is in an appropriate state for TOS resend
            status = user.get("status")
            if status not in ["TOS_EXPIRED", "TOS_EMAIL_FAILED", "TOS_SENT"]:
                current_app.logger.warning(f"[resend_tos] CAPID {capid} has status {status}, skipping")
                failed += 1
                continue
            
            # Get contact email
            email = user.get("contact_email") or user.get("Email") or user.get("email")
            if not email:
                candidates = email_lookup.get(capid, [])
                if candidates:
                    email = candidates[0]
            
            if not email:
                current_app.logger.warning(f"[resend_tos] No email for CAPID {capid}")
                failed += 1
                continue
            
            # Create new TOS token
            token = get_or_create_token(capid, "TOS")
            
            # Send TOS invitation
            try:
                send_token_link(
                    capid=capid,
                    first_name=user.get("NameFirst", ""),
                    last_name=user.get("NameLast", ""),
                    token=token,
                    email=email,
                    allow_resend=True  # Allow resending to TOS_SENT users
                )
            except ValueError as e:
                # This is the guard from send_token_link - status changed during processing
                current_app.logger.warning(f"[resend_tos] CAPID={capid} - {e}")
                flash(f"CAPID {capid}: {e}", "warning")
                failed += 1
                continue
            except Exception as e:
                current_app.logger.error(f"[resend_tos] CAPID={capid} send failed", exc_info=e)
                flash(f"Failed sending TOS to {capid}: {e}", "danger")
                failed += 1
                continue
            
            # Update status back to TOS_SENT (atomic update - only if still in expired/failed/sent state)
            automated = user.get("automated_provisioning", False)
            result = db.pending_members.update_one(
                {
                    "CAPID": capid,
                    "status": {"$in": ["TOS_EXPIRED", "TOS_EMAIL_FAILED", "TOS_SENT"]}
                },
                {"$set": {
                    "status": "TOS_SENT",
                    "tos_sent_at": datetime.utcnow(),
                    "contact_email": email,
                    "last_error": None  # Clear any previous error
                }}
            )
            
            sent += 1
            current_app.logger.info(f"[resend_tos] Resent TOS to CAPID {capid} (automated: {automated})")
            
        except Exception as e:
            current_app.logger.error(f"[resend_tos] Failed for CAPID {capid}", exc_info=e)
            # Set error status
            db.pending_members.update_one(
                {"CAPID": capid},
                {"$set": {
                    "status": "TOS_EMAIL_FAILED",
                    "last_error": str(e)
                }}
            )
            failed += 1
    
    if sent > 0:
        flash(f"Resent TOS to {sent} user(s).", "success")
    if failed > 0:
        flash(f"Failed to resend TOS to {failed} user(s).", "warning")
    
    return redirect(url_for("admin.review_pending"))

@admin_bp.route("/send_tokens", methods=["POST"])
@login_required
@require_full_admin
def send_tokens():
    """
    Sends out TOS onboarding links to confirmed users, **only** marking status
    after a successful send.  Falls back to CAPWATCH contacts if no Email in Mongo.
    """
    db = get_db()
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]  # Remove None values
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.review_pending"))
    
    sent = 0

    # Build a quick fallback map from CAPWATCH contacts
    email_lookup = _build_email_lookup()

    for capid in selected_capids:
        user = db.pending_members.find_one({"CAPID": capid})
        if not user:
            continue

        # Try stored Email first
        email = user.get("Email") or user.get("email")

        # Otherwise fall back to CAPWATCH primary contact
        if not email:
            candidates = email_lookup.get(capid, [])
            if candidates:
                email = candidates[0]

        if not email:
            flash(f"No email address on file for CAPID {capid}; skipped.", "danger")
            continue

        # Create or fetch a TOS token
        token = get_or_create_token(capid, "TOS")

        # Check status before sending (informational for admin)
        current_status = user.get("status")
        if current_status in ["TOS_SENT", "TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]:
            flash(f"CAPID {capid} already has status '{current_status}' - skipping to prevent duplicate email. Use 'Resend TOS' if needed.", "warning")
            continue
        
        try:
            send_token_link(
                capid=capid,
                first_name=user.get("NameFirst", ""),
                last_name=user.get("NameLast", ""),
                token=token,
                email=email
            )
        except ValueError as e:
            # This is the guard from send_token_link - user already has TOS_SENT or beyond
            current_app.logger.warning(f"[send_tokens] CAPID={capid} - {e}")
            flash(f"CAPID {capid}: {e}", "warning")
            continue
        except Exception as e:
            current_app.logger.error(f"[send_tokens] CAPID={capid} send failed", exc_info=e)
            flash(f"Failed sending TOS to {capid}: {e}", "danger")
            continue

        # Only update on success (but don't overwrite TOS_ACCEPTED or in-progress statuses)
        if current_status not in ["TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]:
            db.pending_members.update_one(
                {"CAPID": capid},
                {"$set": {
                    "status":         "TOS_SENT",
                    "tos_sent_at":    datetime.utcnow(),
                    "contact_email":  email,
                }}
            )
        sent += 1

    flash(f"Sent Terms of Service to {sent} user(s).", "success")
    return redirect(url_for("admin.review_pending"))

@admin_bp.route("/provision", methods=["POST"])
@login_required
@require_full_admin
def provision():
    """
    Provisions only the selected TOS_ACCEPTED accounts and emails credentials.
    On any email failure, reverts that user's status back to TOS_ACCEPTED.
    """
    from flask_login import current_user
    db = get_db()
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]  # Remove None values
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.review_pending"))
    
    current_app.logger.info(f"[provision] Selected CAPIDs: {selected_capids}")
    
    # Log bulk operation
    log_bulk_operation(current_user.id, "manual_provision", selected_capids, {"count": len(selected_capids)})

    try:
        provisioned = provision_accounts(selected_capids)
    except Exception as e:
        current_app.logger.error("[provision] provisioning failed", exc_info=e)
        flash(f"Failed provisioning: {e}", "danger")
        return redirect(url_for("admin.review_pending"))

    emailed = 0

    # For each newly provisioned account, email credentials to their original contact
    for u in provisioned:
        capid         = u["CAPID"]
        contact_email = u.get("contact_email")
        password      = u.get("Password", "")
        token         = get_or_create_token(capid, "PROVISION")
        provision_link = url_for('credentials_token.credentials_token', token=token, _external=True)

        try:
            send_provision_email(
                capid=capid,
                link=provision_link,
                recipient_email=contact_email,
                workspace_email=u.get("Email") or u.get("workspace_email"),
                password=password
            )
            emailed += 1
            
            # Send admin notice after successful provisioning
            try:
                # Get current datetime for provisioning timestamp
                from datetime import datetime
                provisioned_datetime = datetime.utcnow().isoformat()
                
                send_admin_notice(
                    capid=capid,
                    first_name=u.get("NameFirst", ""),
                    last_name=u.get("NameLast", ""),
                    rank=u.get("Rank", ""),
                    nick_name=u.get("Nickname", ""),
                    provisioned_email=u.get("Email") or u.get("workspace_email"),
                    members_unit=u.get("Unit", ""),
                    provisioned_datetime=provisioned_datetime,
                    temp_password=password
                )
            except Exception as admin_notice_error:
                current_app.logger.error(f"[provision] Failed sending admin notice for {capid}", exc_info=admin_notice_error)
        except Exception as e:
            current_app.logger.error(f"[provision] Failed emailing credentials to {capid}", exc_info=e)
            flash(f"Failed emailing credentials to {capid}: {e}", "danger")
            # roll back status
            db.pending_members.update_one(
                {"CAPID": capid},
                {"$set": {"status": "TOS_ACCEPTED"}}
            )

    flash(f"Provisioned {len(provisioned)} account(s); emailed credentials to {emailed}.", "success")
    return redirect(url_for("admin.review_pending"))


@admin_bp.route("/resend_credentials_bulk", methods=["POST"])
@login_required
@require_full_admin
def resend_credentials_bulk():
    """
    Resend credentials to users with PENDING_LOGIN status.
    """
    from flask_login import current_user
    db = get_db()
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]  # Remove None values
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.review_pending"))
    
    current_app.logger.info(f"[resend_credentials_bulk] Selected CAPIDs: {selected_capids}")
    
    # Log bulk operation
    log_bulk_operation(current_user.id, "resend_credentials", selected_capids, {"count": len(selected_capids)})
    
    # Build email lookup for contact emails
    email_lookup = _build_email_lookup()
    emailed = 0
    
    for capid in selected_capids:
        user = db.pending_members.find_one({"CAPID": capid, "status": "PENDING_LOGIN"})
        if not user:
            continue
            
        # Get contact email from MongoDB
        contact_email = user.get("contact_email") or user.get("Email") or user.get("email")
        if not contact_email:
            candidates = email_lookup.get(capid, [])
            if candidates:
                contact_email = candidates[0]
                
        if not contact_email:
            flash(f"No contact email for CAPID {capid}; skipped.", "danger")
            continue
            
        # Get credentials from MongoDB
        workspace_email = user.get("workspace_email") or user.get("Email")
        from utils.secrets_crypto import decrypt_secret
        workspace_password = decrypt_secret(user.get("workspace_password") or user.get("Password") or "")
        
        if not workspace_email or not workspace_password:
            flash(f"No credentials found for CAPID {capid}; skipped.", "danger")
            continue
            
        password = workspace_password
        token = get_or_create_token(capid, "PROVISION")
        provision_link = url_for('credentials_token.credentials_token', token=token, _external=True)
        
        try:
            send_provision_email(
                capid=capid,
                link=provision_link,
                recipient_email=contact_email,
                workspace_email=workspace_email,
                password=password
            )
            emailed += 1
        except Exception as e:
            current_app.logger.error(f"[resend_credentials_bulk] Failed emailing to {capid}", exc_info=e)
            flash(f"Failed emailing credentials to {capid}: {e}", "danger")
    
    flash(f"Resent credentials to {emailed} user(s).", "success")
    return redirect(url_for("admin.review_pending"))


@admin_bp.route("/credentials/<capid>")
@login_required
@require_full_admin
def view_credentials(capid):
    """
    Displays stored credentials for a given CAPID.
    """
    creds = get_credentials_by_capid(capid)
    if not creds:
        flash("No credentials found for that CAPID.", "warning")
        return redirect(url_for("admin.review_unmatched"))
    return render_template("admin_credentials.html", user=creds)

@admin_bp.route("/resend_credentials/<capid>", methods=["POST"])
@login_required
@require_full_admin
def resend_credentials(capid):
    """
    Re-sends the provisioning credentials link to a user.
    """
    token = get_or_create_token(capid, "PROVISION")
    provision_link = url_for('user.provision', token=token, _external=True)
    user = get_db().pending_members.find_one({"CAPID": capid})
    contact_email = user.get("contact_email") if user else None
    send_provision_email(capid, provision_link, email=contact_email)
    flash(f"Credentials link resent for CAPID {capid}.", "success")
    return redirect(url_for("admin.review_matched"))

@admin_bp.route("/discovered_accounts")
@login_required
@require_admin_or_helper
def review_discovered_accounts():
    """
    Displays accounts discovered during sync that were not created by the script.
    These are accounts that exist in Google Workspace with CAPID but were created manually.
    """
    db = get_db()
    sort_by = request.args.get("sort_by", "CAPID")
    order = request.args.get("order", "asc")
    sort_dir = 1 if order == "asc" else -1
    users = list(db.pending_members.find({"status": "DISCOVERED_ACCOUNT_NO_LOGIN"}))
    
    # Handle datetime sorting properly
    if sort_by == "provisioned_at":
        users.sort(key=lambda u: u.get("provisioned_at") or datetime.min, reverse=(order=="desc"))
    else:
        users.sort(key=lambda x: x.get(sort_by, "") or "", reverse=(order=="desc"))
    
    return render_template(
        "admin_discovered_accounts.html",
        users=users,
        sort_by=sort_by,
        order=order,
        next_order="desc" if order=="asc" else "asc",
        count=len(users)
    )

@admin_bp.route("/never_logged_in")
@login_required
@require_admin_or_helper
def review_never_logged_in():
    """
    Displays accounts that were created by the script but never logged in (grace period expired).
    Excludes discovered accounts (they have their own page).
    """
    db = get_db()
    sort_by = request.args.get("sort_by", "CAPID")
    order = request.args.get("order", "asc")
    track = request.args.get("track", "all")  # all | automated | manual
    membership = request.args.get("membership", "all")  # all | attention
    cap_dir = getenv("CAPWATCH_DIR") or getcwd()
    members, _ = load_capwatch_data(cap_dir)
    members_by_capid = {str(m.get("CAPID", "")).strip(): m for m in members if m.get("CAPID") is not None}

    users = list(db.pending_members.find({"status": "PROVISIONED_NO_LOGIN"}))
    for u in users:
        u["live"] = _live_capwatch_status(u.get("CAPID"), members_by_capid)
    attention_count = sum(1 for u in users if not u["live"]["ok_for_wing"])
    if track == "automated":
        users = [u for u in users if u.get("automated_provisioning")]
    elif track == "manual":
        users = [u for u in users if not u.get("automated_provisioning")]
    if membership == "attention":
        users = [u for u in users if not u["live"]["ok_for_wing"]]
    # Handle datetime sorting properly
    if sort_by == "provisioned_at":
        # Handle datetime sorting - use None for missing dates to sort them last
        users.sort(key=lambda u: u.get("provisioned_at") or datetime.min, reverse=(order=="desc"))
    elif sort_by == "capwatch":
        users.sort(
            key=lambda u: (u["live"]["ok_for_wing"], u["live"]["summary"] or "", u["live"]["unit_live"] or ""),
            reverse=(order == "desc"),
        )
    else:
        users.sort(key=lambda x: x.get(sort_by, "") or "", reverse=(order=="desc"))
    # Check if user is an admin helper or super admin
    from flask_login import current_user
    email = current_user.email.lower() if current_user.email else ""
    admin_helper_emails = current_app.config.get("ADMIN_HELPER_EMAILS", [])
    is_admin_helper = email in admin_helper_emails
    
    # Check if super admin (config already stores lowercase list from __init__.py)
    superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
    is_superadmin = email in superadmin_emails
    
    return render_template(
        "admin_never_logged_in.html",
        users=users,
        sort_by=sort_by,
        order=order,
        next_order="desc" if order=="asc" else "asc",
        track=track,
        membership=membership,
        attention_count=attention_count,
        count=len(users),
        is_admin_helper=is_admin_helper,
        is_superadmin=is_superadmin
    )

@admin_bp.route("/scrub_accounts", methods=["POST"])
@login_required
@require_superadmin
def scrub_accounts():
    """
    Scrub selected accounts completely - delete from Google Workspace and all database collections.
    Super-Admin only. This resets accounts to be treated as new members on next sync.
    """
    from utils.debug_logger import get_debug_logger
    from flask_login import current_user
    from utils.admin_logging import log_activity
    from utils.google_workspace import get_directory_service
    from googleapiclient.errors import HttpError
    
    debug_logger = get_debug_logger()
    debug_logger.info("=== SCRUB ACCOUNTS STARTED ===")
    
    db = get_db()
    
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.review_never_logged_in"))
    
    debug_logger.info(f"Selected CAPIDs for scrubbing: {selected_capids}")
    debug_logger.info(f"Total selected: {len(selected_capids)}")
    
    admin_email = current_user.email if current_user and current_user.email else "unknown"
    
    scrubbed_count = 0
    errors = []
    
    service = get_directory_service()
    
    for capid in selected_capids:
        debug_logger.info(f"=== SCRUBBING CAPID {capid} ===")
        
        try:
            # Get user info before deleting
            user = db.pending_members.find_one({"CAPID": capid})
            if not user:
                debug_logger.warning(f"CAPID {capid} not found in pending_members")
                errors.append(f"CAPID {capid}: Not found in database")
                continue
            
            workspace_email = user.get("workspace_email")
            first_name = user.get("NameFirst", "")
            last_name = user.get("NameLast", "")
            
            # Step 1: Double-check that user has NEVER logged in (safety check)
            if workspace_email:
                try:
                    debug_logger.info(f"Verifying login status for {workspace_email} before deletion")
                    ws_user = service.users().get(userKey=workspace_email, projection="full").execute()
                    last_login = ws_user.get("lastLoginTime")
                    
                    # Check if user has ever logged in
                    # lastLoginTime is None or "1970-01-01T00:00:00.000Z" means never logged in
                    has_logged_in = last_login and last_login != "1970-01-01T00:00:00.000Z"
                    
                    if has_logged_in:
                        debug_logger.warning(f"CAPID {capid} ({workspace_email}) has logged in - SKIPPING deletion for safety")
                        errors.append(f"CAPID {capid} ({first_name} {last_name}): Account has been logged into - deletion blocked for safety")
                        continue
                    else:
                        debug_logger.info(f"Verified: CAPID {capid} ({workspace_email}) has never logged in - safe to delete")
                except HttpError as e:
                    if e.resp.status == 404:
                        debug_logger.info(f"Google Workspace account {workspace_email} not found (already deleted) - safe to proceed")
                    else:
                        debug_logger.error(f"Error checking login status for {workspace_email}: {e}")
                        errors.append(f"CAPID {capid}: Failed to verify login status - {str(e)}")
                        continue
            else:
                debug_logger.info(f"No workspace_email for CAPID {capid}, skipping login verification")
            
            # Step 2: Delete from Google Workspace (if account exists)
            if workspace_email:
                try:
                    debug_logger.info(f"Deleting Google Workspace account: {workspace_email}")
                    service.users().delete(userKey=workspace_email).execute()
                    debug_logger.info(f"Successfully deleted Google Workspace account: {workspace_email}")
                except HttpError as e:
                    if e.resp.status == 404:
                        debug_logger.info(f"Google Workspace account {workspace_email} not found (already deleted)")
                    else:
                        debug_logger.error(f"Error deleting Google Workspace account {workspace_email}: {e}")
                        errors.append(f"CAPID {capid}: Failed to delete workspace account - {str(e)}")
                        continue
            else:
                debug_logger.info(f"No workspace_email for CAPID {capid}, skipping Google Workspace deletion")
            
            # Step 3: Delete from pending_members
            result = db.pending_members.delete_one({"CAPID": capid})
            debug_logger.info(f"Deleted from pending_members: {result.deleted_count} document(s)")
            
            # Step 4: Delete from match_results
            result = db.match_results.delete_one({"capid": capid})
            debug_logger.info(f"Deleted from match_results: {result.deleted_count} document(s)")
            
            # Step 5: Delete from workspace_users cache (if exists)
            if workspace_email:
                result = db.workspace_users.delete_one({"primaryEmail": workspace_email})
                debug_logger.info(f"Deleted from workspace_users cache: {result.deleted_count} document(s)")
            
            # Step 6: Delete from ou_moves (if exists)
            result = db.ou_moves.delete_many({"capid": capid})
            debug_logger.info(f"Deleted from ou_moves: {result.deleted_count} document(s)")
            
            # Step 7: Delete from name_changes (if exists)
            result = db.name_changes.delete_many({"CAPID": capid})
            debug_logger.info(f"Deleted from name_changes: {result.deleted_count} document(s)")
            
            # Log the scrub action
            log_activity(
                admin_email,
                "scrub_account",
                f"Scrubbed account for {first_name} {last_name} (CAPID {capid})",
                {"capid": capid, "workspace_email": workspace_email, "name": f"{first_name} {last_name}"}
            )
            
            scrubbed_count += 1
            debug_logger.info(f"Successfully scrubbed CAPID {capid}")
            
        except Exception as e:
            debug_logger.error(f"Error scrubbing CAPID {capid}: {e}", exc_info=True)
            errors.append(f"CAPID {capid}: {str(e)}")
    
    # Show results
    if scrubbed_count > 0:
        flash(f"Successfully scrubbed {scrubbed_count} account(s). They will appear as new members on next sync.", "success")
    
    if errors:
        flash(f"Errors occurred: {'; '.join(errors)}", "error")
    
    debug_logger.info(f"=== SCRUB ACCOUNTS COMPLETED: {scrubbed_count} scrubbed, {len(errors)} errors ===")
    
    return redirect(url_for("admin.review_never_logged_in"))


@admin_bp.route("/resend_reset_credentials_bulk", methods=["POST"])
@login_required
@require_full_admin
def resend_reset_credentials_bulk():
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success, log_database_operation, log_email_operation
    from flask_login import current_user
    
    debug_logger = get_debug_logger()
    
    debug_logger.info("=== RESEND/RESET CREDENTIALS BULK STARTED ===")
    
    db = get_db()
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]  # Remove None values
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.review_never_logged_in"))
    
    # Check if user is an admin helper - if so, only allow ONE member at a time
    email = current_user.email.lower() if current_user.email else ""
    admin_helper_emails = current_app.config.get("ADMIN_HELPER_EMAILS", [])
    is_helper = email in admin_helper_emails
    
    if is_helper and len(selected_capids) > 1:
        flash("Admin Helpers can only reset credentials for one member at a time.", "error")
        return redirect(url_for("admin.review_never_logged_in"))
    
    debug_logger.info(f"Selected CAPIDs: {selected_capids}")
    debug_logger.info(f"Total selected: {len(selected_capids)}")
    
    emailed = 0
    for capid in selected_capids:
        debug_logger.info(f"=== PROCESSING CAPID {capid} ===")
        
        user = db.pending_members.find_one({"CAPID": capid, "status": "PROVISIONED_NO_LOGIN"})
        if not user:
            debug_logger.warning(f"User {capid} not found or not in PROVISIONED_NO_LOGIN status")
            continue
            
        debug_logger.info(f"User found: {user.get('NameFirst', 'N/A')} {user.get('NameLast', 'N/A')}")
        
        workspace_email = user.get("workspace_email")
        contact_email = user.get("contact_email")
        from utils.secrets_crypto import decrypt_secret, encrypt_secret
        password = decrypt_secret(user.get("workspace_password") or "")
        
        debug_logger.info(f"Current credentials - workspace_email: {workspace_email}, contact_email: {contact_email}, password: {'[SET]' if password else '[NOT SET]'}")
        # Fallback for contact email - try CAPWATCH lookup
        if not contact_email:
            from data.sync import _build_email_lookup
            import os
            email_lookup = _build_email_lookup()
            capwatch_emails = email_lookup.get(capid, [])
            workspace_domain = get_workspace_domain()
            for email_addr in capwatch_emails:
                if not email_addr.endswith(f'@{workspace_domain}'):
                    contact_email = email_addr
                    break
            if not contact_email:
                contact_email = workspace_email  # Last resort fallback
        
        # If password is missing, reset it via Google Workspace
        if not password:
            debug_logger.info(f"Password missing, resetting via Google Workspace API")
            log_provisioning_step("Resetting password via Google Workspace", capid=capid, workspace_email=workspace_email)
            
            from utils.google_workspace import reset_user_password
            try:
                new_password = reset_user_password(workspace_email)
                if new_password:
                    password = new_password
                    debug_logger.info(f"Password reset successful: {'[SET]' if password else '[NOT SET]'}")
                    
                    db.pending_members.update_one({"CAPID": capid}, {"$set": {"workspace_password": encrypt_secret(password)}})
                    log_database_operation(
                        "update_one", "pending_members",
                        query={"CAPID": capid},
                        update={"$set": {"workspace_password": "[SET]"}},
                        result="Password updated"
                    )
                    log_provisioning_success("Password reset", capid, workspace_email=workspace_email)
                else:
                    log_provisioning_error("Password reset", capid, "Google API returned no password", workspace_email=workspace_email)
                    flash(f"Failed to reset password for {workspace_email}", "danger")
                    continue
            except Exception as e:
                log_provisioning_error("Password reset", capid, e, workspace_email=workspace_email)
                current_app.logger.error(f"[resend_reset_credentials_bulk] Failed resetting password for {workspace_email}", exc_info=e)
                flash(f"Failed to reset password for {capid}: {e}", "danger")
                continue
        else:
            debug_logger.info(f"Using existing password: {'[SET]' if password else '[NOT SET]'}")
        
        # Send provision email
        try:
            from utils.mail import send_provision_email, send_admin_notice
            from utils.tokens import get_or_create_token
            from datetime import datetime
            
            debug_logger.info(f"Creating provision token and sending credentials email")
            log_provisioning_step("Creating provision token", capid=capid)
            
            # Generate token for credentials link
            # Use standard PROVISION token carrying CAPID only; credentials are read from Mongo
            token = get_or_create_token(capid, "PROVISION")
            credentials_link = url_for('credentials_token.credentials_token', token=token, _external=True)
            
            debug_logger.info(f"Provision token created: {token[:20]}...")
            debug_logger.info(f"Credentials link: {credentials_link}")
            
            log_provisioning_step("Sending credentials email", capid=capid, recipient=contact_email, workspace_email=workspace_email)
            
            send_provision_email(
                capid=capid,
                link=credentials_link,
                recipient_email=contact_email,
                workspace_email=workspace_email,
                password=password,
                is_reset=True  # This is a reset for never-logged-in users
            )
            
            log_email_operation("send_provision_email", recipient=contact_email, result="success")
            debug_logger.info(f"Credentials email sent successfully to {contact_email}")
            
            # Send admin notification for password reset
            try:

                # Get member data for admin notice
                member_data = db.pending_members.find_one({"CAPID": capid}) or {}
                send_admin_reset_notice(
                    capid=capid,
                    first_name=member_data.get("NameFirst", ""),
                    last_name=member_data.get("NameLast", ""),
                    rank=member_data.get("Rank", ""),
                    workspace_email=workspace_email,
                    contact_email=contact_email,
                    reset_by=current_user.id,
                    temp_password=password,
                    is_resend=True  # This is a resend for never-logged-in users
                )
                
                # Send reset-aware notifications
                user_name = f"{member_data.get('NameFirst', '')} {member_data.get('NameLast', '')}".strip()
                send_reset_aware_notifications(
                    capid=capid,
                    admin_email=current_user.id,
                    user_name=user_name,
                    workspace_email=workspace_email,
                    contact_email=contact_email,
                    reset_type="Never Logged-In Reset"
                )
            except Exception as admin_e:
                current_app.logger.error(f"[resend_reset_credentials_bulk] Failed to send admin notice for CAPID {capid}: {admin_e}")
                # Don't fail the whole operation if admin notice fails
            
            # On successful send, update status to PENDING_LOGIN and record when credentials were sent
            db.pending_members.update_one(
                {"CAPID": capid}, 
                {"$set": {"status": "PENDING_LOGIN", "contact_email": contact_email, "credentials_sent_at": datetime.utcnow()}}
            )
            
            # Log the credential reset
            from flask_login import current_user
            db.credential_reset_logs.insert_one({
                "capid": capid,
                "name": f"{user.get('NameFirst', '')} {user.get('NameLast', '')}".strip(),
                "workspace_email": workspace_email,
                "contact_email": contact_email,
                "reset_by": current_user.id,  # Admin email
                "reset_date": datetime.utcnow(),
                "source": "never_logged_in"
            })
            
            log_provisioning_success("Credentials reset completed", capid, contact_email=contact_email, workspace_email=workspace_email)
            emailed += 1
            
        except Exception as e:
            log_provisioning_error("Credentials email sending", capid, e, contact_email=contact_email)
            current_app.logger.error(f"[resend_reset_credentials_bulk] Failed emailing to {capid}", exc_info=e)
            flash(f"Failed emailing credentials to {capid}: {e}", "danger")
    # Log activity instead of flash message
    debug_logger.info(f"=== RESEND/RESET CREDENTIALS BULK COMPLETED ===")
    debug_logger.info(f"Total emails sent: {emailed}")
    debug_logger.info(f"Total CAPIDs processed: {len(selected_capids)}")
    
    if emailed > 0:
        log_activity(
            admin_email=current_user.id,
            activity_type="credential_reset",
            description=f"Reset credentials for {emailed} user(s) from Never Logged-In screen",
            details={"count": emailed, "source": "never_logged_in"}
        )
        debug_logger.info(f"Activity logged for {emailed} successful resets")
    else:
        debug_logger.warning("No emails were sent - check for errors above")
    
    return redirect(url_for("admin.review_never_logged_in"))


@admin_bp.route("/reset_discovered_credentials", methods=["POST"])
@login_required
@require_full_admin
def reset_discovered_credentials():
    """
    Reset credentials for discovered accounts (DISCOVERED_ACCOUNT_NO_LOGIN).
    These are accounts that existed before the script managed them.
    After reset, changes status to PENDING_LOGIN to bring them into the normal workflow.
    """
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success
    from flask_login import current_user
    from utils.google_workspace import reset_user_password
    from utils.mail import send_provision_email
    from utils.tokens import get_or_create_token
    from datetime import datetime
    
    debug_logger = get_debug_logger()
    print("\n" + "="*80)
    print("[RESET DISCOVERED] === RESET DISCOVERED CREDENTIALS STARTED ===")
    print(f"[RESET DISCOVERED] Triggered by: {current_user.id}")
    debug_logger.info("=== RESET DISCOVERED CREDENTIALS STARTED ===")
    
    db = get_db()
    
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    print(f"[RESET DISCOVERED] Raw CAPIDs from form: {raw_capids}")
    debug_logger.info(f"Raw CAPIDs from form: {raw_capids}")
    
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]
    
    print(f"[RESET DISCOVERED] Sanitized CAPIDs: {selected_capids}")
    debug_logger.info(f"Selected CAPIDs: {selected_capids}")
    
    if not selected_capids:
        print("[RESET DISCOVERED] ✗ No CAPIDs selected - redirecting")
        debug_logger.warning("No CAPIDs selected - aborting")
        return redirect(url_for("admin.review_pending"))
    
    # Check if user is an admin helper - only ONE at a time
    email = current_user.email.lower() if current_user.email else ""
    admin_helper_emails = current_app.config.get("ADMIN_HELPER_EMAILS", [])
    is_helper = email in admin_helper_emails
    
    print(f"[RESET DISCOVERED] User is helper: {is_helper}, Selected count: {len(selected_capids)}")
    
    if is_helper and len(selected_capids) > 1:
        print("[RESET DISCOVERED] ✗ Helper attempted multiple - redirecting")
        debug_logger.warning("Helper attempted to reset multiple accounts - denied")
        return redirect(url_for("admin.review_pending"))
    
    print(f"[RESET DISCOVERED] Total selected: {len(selected_capids)}")
    debug_logger.info(f"Total selected: {len(selected_capids)}")
    
    emailed = 0
    failed = 0
    
    for capid in selected_capids:
        print(f"\n[RESET DISCOVERED] === PROCESSING CAPID {capid} ===")
        debug_logger.info(f"=== PROCESSING DISCOVERED ACCOUNT CAPID {capid} ===")
        
        user = db.pending_members.find_one({"CAPID": capid, "status": "DISCOVERED_ACCOUNT_NO_LOGIN"})
        print(f"[RESET DISCOVERED] Database lookup result: {user is not None}")
        
        if not user:
            print(f"[RESET DISCOVERED] ✗ User {capid} not found or not in DISCOVERED_ACCOUNT_NO_LOGIN status")
            debug_logger.warning(f"User {capid} not found or not in DISCOVERED_ACCOUNT_NO_LOGIN status")
            failed += 1
            continue
        
        workspace_email = user.get("workspace_email")
        contact_email = user.get("contact_email")
        
        print(f"[RESET DISCOVERED] Workspace Email: {workspace_email}")
        print(f"[RESET DISCOVERED] Contact Email: {contact_email}")
        
        if not workspace_email:
            print(f"[RESET DISCOVERED] ✗ No workspace email found for CAPID {capid}")
            debug_logger.error(f"CAPID {capid}: No workspace email found")
            failed += 1
            continue
        
        # Reset password in Google Workspace
        try:
            print(f"[RESET DISCOVERED] Step 1: Resetting password for {workspace_email}...")
            debug_logger.info(f"Resetting password for {workspace_email}...")
            log_provisioning_step("Resetting password for discovered account", capid=capid, workspace_email=workspace_email)
            
            new_password = reset_user_password(workspace_email)
            
            if not new_password:
                print(f"[RESET DISCOVERED] ✗ Password reset returned None for {workspace_email}")
                debug_logger.error(f"Failed to reset password for {workspace_email} - API returned None")
                failed += 1
                continue
            
            print(f"[RESET DISCOVERED] ✓ Password reset successful for {workspace_email}")
            print("[RESET DISCOVERED] New password set")
            debug_logger.info(f"Password reset successful for {workspace_email}")
            
            from utils.secrets_crypto import encrypt_secret
            # Update database with new password and change status to PENDING_LOGIN
            print(f"[RESET DISCOVERED] Step 2: Updating database...")
            current_time = datetime.utcnow()
            update_result = db.pending_members.update_one(
                {"CAPID": capid},
                {"$set": {
                    "workspace_password": encrypt_secret(new_password),
                    "status": "PENDING_LOGIN",
                    "matched_at": current_time,  # This is what the template reads for Status Date
                    "credentials_sent_at": current_time,
                    "discovered_account_reset_at": current_time
                }}
            )
            print(f"[RESET DISCOVERED] Database update result - Matched: {update_result.matched_count}, Modified: {update_result.modified_count}")
            print(f"[RESET DISCOVERED] Status date (matched_at) updated to: {current_time}")
            debug_logger.info(f"Database updated: status changed to PENDING_LOGIN with matched_at timestamp")
            
        except Exception as e:
            print(f"[RESET DISCOVERED] ✗ ERROR during password reset: {e}")
            debug_logger.error(f"Failed resetting password for {workspace_email}: {e}", exc_info=True)
            failed += 1
            continue
        
        # Send discovered account credentials email
        try:
            print(f"[RESET DISCOVERED] Step 3: Preparing to send email...")
            from utils.template_store import get_template
            from utils.template_render import render_stored_email
            from email.message import EmailMessage
            import os
            
            email_template = get_template('discovered_account_credentials')
            print(f"[RESET DISCOVERED] Template found: {email_template is not None}")
            
            if email_template:
                from utils.timezone import format_datetime
                template_vars = {
                    'rank': user.get('Rank', ''),
                    'first_name': user.get('NameFirst', ''),
                    'last_name': user.get('NameLast', ''),
                    'workspace_email': workspace_email,
                    'temp_password': new_password,
                    'capid': capid,
                    'reset_datetime': format_datetime(datetime.utcnow())
                }
                
                print(f"[RESET DISCOVERED] Template vars: rank={template_vars['rank']}, name={template_vars['first_name']} {template_vars['last_name']}")
                
                subject = render_stored_email(email_template['subject'], **template_vars)
                body_txt = render_stored_email(email_template['body'], **template_vars)
                body_html = "".join(
                    "<p>" + p.replace("\n", "<br>") + "</p>"
                    for p in body_txt.split("\n\n") if p
                )
                
                print(f"[RESET DISCOVERED] Email subject: {subject}")
                
                # Send email
                recipient = contact_email if contact_email else workspace_email
                service_account_subject = os.getenv("DELEGATED_USER")
                
                print(f"[RESET DISCOVERED] Creating email message...")
                print(f"[RESET DISCOVERED]   To: {recipient}")
                print(f"[RESET DISCOVERED]   From: {service_account_subject}")
                debug_logger.info(f"Sending discovered account credentials email to {recipient}")
                
                msg = EmailMessage()
                msg["To"] = recipient
                msg["From"] = service_account_subject
                msg["Subject"] = subject
                msg.set_content(body_txt)
                msg.add_alternative(body_html, subtype="html")
                
                print(f"[RESET DISCOVERED] Sending via Gmail API...")
                from utils.mail import _send_via_gmail
                _send_via_gmail(msg)
                
                print(f"[RESET DISCOVERED] ✓ Email sent successfully to {recipient}")
                debug_logger.info(f"Email sent successfully to {recipient}")
                
                # Log the credential reset
                print(f"[RESET DISCOVERED] Step 4: Logging credential reset...")
                db.credential_reset_logs.insert_one({
                    "capid": capid,
                    "name": f"{user.get('NameFirst', '')} {user.get('NameLast', '')}".strip(),
                    "workspace_email": workspace_email,
                    "contact_email": contact_email or workspace_email,
                    "reset_by": current_user.id,
                    "reset_date": datetime.utcnow(),
                    "source": "discovered_account",
                    "previous_status": "DISCOVERED_ACCOUNT_NO_LOGIN",
                    "new_status": "PENDING_LOGIN"
                })
                
                log_provisioning_success("Discovered account credentials reset", capid, contact_email=recipient, workspace_email=workspace_email)
                emailed += 1
                print(f"[RESET DISCOVERED] ✓ CAPID {capid} completed successfully")
            else:
                print(f"[RESET DISCOVERED] ✗ Template 'discovered_account_credentials' not found")
                debug_logger.error("Template 'discovered_account_credentials' not found")
                failed += 1
                
        except Exception as e:
            print(f"[RESET DISCOVERED] ✗ ERROR sending email to CAPID {capid}: {e}")
            debug_logger.error(f"Failed sending email to CAPID {capid}: {e}", exc_info=True)
            failed += 1
    
    print("\n" + "="*80)
    print("[RESET DISCOVERED] === RESET DISCOVERED CREDENTIALS COMPLETED ===")
    print(f"[RESET DISCOVERED] Summary:")
    print(f"[RESET DISCOVERED]   - Selected: {len(selected_capids)} CAPIDs")
    print(f"[RESET DISCOVERED]   - Successful: {emailed}")
    print(f"[RESET DISCOVERED]   - Failed: {failed}")
    print("="*80 + "\n")
    
    debug_logger.info("=== RESET DISCOVERED CREDENTIALS COMPLETED ===")
    debug_logger.info(f"Total emails sent: {emailed}, Failed: {failed}")
    
    if emailed > 0:
        print(f"[RESET DISCOVERED] Logging activity...")
        from utils.admin_logging import log_activity
        log_activity(
            admin_email=current_user.id,
            activity_type="discovered_account_reset",
            description=f"Reset credentials for {emailed} discovered account(s)",
            details={"count": emailed, "capids": selected_capids, "failed": failed}
        )
    
    print(f"[RESET DISCOVERED] Redirecting to pending list...")
    return redirect(url_for("admin.review_pending"))


@admin_bp.route("/reset_matched_credentials", methods=["POST"])
@login_required
@require_full_admin
def reset_matched_credentials():
    """Reset credentials for selected matched users."""
    from flask_login import current_user
    from utils.google_workspace import get_workspace_users, reset_user_password
    from utils.mail import send_provision_email, send_admin_reset_notice, send_reset_aware_notifications
    from utils.tokens import get_or_create_token
    from utils.db import get_db
    from data.sync import load_capwatch_data
    
    db = get_db()
    
    # Sanitize CAPID list
    from utils.sanitize import sanitize_capid
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]  # Remove None values
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.review_matched"))
    
    # Log bulk operation
    log_bulk_operation(current_user.id, "reset_matched_credentials", selected_capids, {"count": len(selected_capids)})
    
    # Get workspace users to find secondary emails
    workspace_users = get_workspace_users()
    user_lookup = {}
    for user in workspace_users:
        # Extract CAPID from custom schema
        capid = (
            user.get("customSchemas", {})
             .get("CAP", {})
             .get("CAPID")
        )
        if capid:
            user_lookup[str(capid)] = user  # Ensure string comparison
    
    emailed = 0
    for capid in selected_capids:
        current_app.logger.info(f"[reset_matched_credentials] Processing CAPID {capid}")
        workspace_user = user_lookup.get(capid)
        if not workspace_user:
            current_app.logger.warning(f"[reset_matched_credentials] Could not find workspace user for CAPID {capid}")
            flash(f"Could not find workspace user for CAPID {capid}", "warning")
            continue
            
        workspace_email = workspace_user["primaryEmail"]
        
        # Find secondary email for contact
        contact_email = ""
        for email_entry in workspace_user.get("emails", []):
            if email_entry.get("type") == "work":
                contact_email = email_entry.get("address", "")
                break
        
        # Fallback to CAPWATCH if no secondary email
        if not contact_email:
            from data.sync import _build_email_lookup
            import os
            email_lookup = _build_email_lookup()
            capwatch_emails = email_lookup.get(capid, [])
            workspace_domain = get_workspace_domain()
            for email_addr in capwatch_emails:
                if not email_addr.endswith(f'@{workspace_domain}'):
                    contact_email = email_addr
                    break
        
        if not contact_email:
            current_app.logger.warning(f"[reset_matched_credentials] No contact email found for CAPID {capid}")
            flash(f"No contact email found for CAPID {capid}", "warning")
            continue
        
        current_app.logger.info(f"[reset_matched_credentials] Found contact email {contact_email} for CAPID {capid}")
        
        # Reset password in Google Workspace
        try:
            current_app.logger.info(f"[reset_matched_credentials] Resetting password for {workspace_email}")
            new_password = reset_user_password(workspace_email)
            if not new_password:
                current_app.logger.error(f"[reset_matched_credentials] Failed to reset password for {workspace_email} - no password returned")
                flash(f"Failed to reset password for {workspace_email}", "danger")
                continue
            current_app.logger.info(f"[reset_matched_credentials] Successfully reset password for {workspace_email}")
        except Exception as e:
            current_app.logger.error(f"[reset_matched_credentials] Failed resetting password for {workspace_email}", exc_info=e)
            flash(f"Failed to reset password for {capid}: {e}", "danger")
            # Log failed operation
            log_failed_operation(current_user.id, "reset_matched_credentials", f"Failed resetting password for {workspace_email}: {e}")
            continue
        
        # Send credentials email
        try:
            # Generate token for credentials link
            current_app.logger.info(f"[reset_matched_credentials] Generating token for CAPID {capid}")
            token = get_or_create_token(capid, "PROVISION")
            credentials_link = url_for('credentials_token.credentials_token', token=token, _external=True)
            
            current_app.logger.info(f"[reset_matched_credentials] Sending provision email to {contact_email} for CAPID {capid}")
            send_provision_email(
                capid=capid,
                link=credentials_link,
                recipient_email=contact_email,
                workspace_email=workspace_email,
                password=new_password,
                is_reset=True  # This will change the email template to indicate it's a password reset
            )
            current_app.logger.info(f"[reset_matched_credentials] Successfully sent provision email for CAPID {capid}")
            
            # Send admin notification for password reset
            try:
                # For matched users, get data from CAPWATCH (source of truth)
                capwatch_dir = getenv("CAPWATCH_DIR")
                members, _ = load_capwatch_data(capwatch_dir)
                member_data = next((m for m in members if str(m.get("CAPID")) == str(capid)), None)
                
                if not member_data:
                    current_app.logger.warning(f"[reset_matched_credentials] CAPID {capid} not found in CAPWATCH data")
                    member_data = {}
                
                send_admin_reset_notice(
                    capid=capid,
                    first_name=member_data.get("NameFirst", ""),
                    last_name=member_data.get("NameLast", ""),
                    rank=member_data.get("Rank", ""),
                    workspace_email=workspace_email,
                    contact_email=contact_email,
                    reset_by=current_user.id,
                    temp_password=new_password
                )
                current_app.logger.info(f"[reset_matched_credentials] Admin reset notice sent for CAPID {capid}")
                
                # Send reset-aware notifications
                user_name = workspace_user.get('name', {})
                full_name = f"{user_name.get('givenName', '')} {user_name.get('familyName', '')}".strip()
                send_reset_aware_notifications(
                    capid=capid,
                    admin_email=current_user.id,
                    user_name=full_name,
                    workspace_email=workspace_email,
                    contact_email=contact_email,
                    reset_type="Matched Account Reset"
                )
            except Exception as admin_e:
                current_app.logger.error(f"[reset_matched_credentials] Failed to send admin notice for CAPID {capid}: {admin_e}")
                # Don't fail the whole operation if admin notice fails
            
            # Log the credential reset
            from flask_login import current_user
            from datetime import datetime
            db.credential_reset_logs.insert_one({
                "capid": capid,
                "name": f"{workspace_user.get('name', {}).get('givenName', '')} {workspace_user.get('name', {}).get('familyName', '')}".strip(),
                "workspace_email": workspace_email,
                "contact_email": contact_email,
                "reset_by": current_user.id,  # Admin email
                "reset_date": datetime.utcnow(),
                "source": "matched"
            })
            
            emailed += 1
            
        except Exception as e:
            current_app.logger.error(f"[reset_matched_credentials] Failed emailing to {capid}", exc_info=e)
            flash(f"Failed emailing credentials to {capid}: {e}", "danger")
            # Log failed operation
            log_failed_operation(current_user.id, "reset_matched_credentials", f"Failed emailing to {capid}: {e}")
    
    # Log activity instead of flash message
    if emailed > 0:
        log_activity(
            admin_email=current_user.id,
            activity_type="credential_reset",
            description=f"Reset credentials for {emailed} user(s) from Matched Accounts screen",
            details={"count": emailed, "source": "matched_accounts"}
        )
    
    return redirect(url_for("admin.review_matched"))


def _can_edit_member_lists():
    from flask_login import current_user
    email = (current_user.email or "").lower()
    helpers = [e.strip().lower() for e in current_app.config.get("ADMIN_HELPER_EMAILS", []) if e.strip()]
    return email not in helpers


@admin_bp.route("/admin_logs")
@login_required
@require_admin_or_helper
def admin_logs():
    """Admin logs hub: audit links and member list configuration."""
    from utils.member_lists import (
        list_ignored_capids_docs,
        list_nickname_docs,
        list_reserved_email_docs,
    )
    return render_template(
        "admin_logs.html",
        ignored_capids=list_ignored_capids_docs(),
        nicknames=list_nickname_docs(),
        reserved_emails=list_reserved_email_docs(),
        can_edit_member_lists=_can_edit_member_lists(),
    )


@admin_bp.route("/member_lists/ignored", methods=["POST"])
@login_required
@require_admin_or_superadmin
def member_list_ignored():
    from flask_login import current_user
    from utils.sanitize import sanitize_string, sanitize_numeric
    from utils.member_lists import add_ignored_capid, remove_ignored_capid

    action = sanitize_string(request.form.get("action", ""), max_length=10)
    capid = sanitize_numeric(request.form.get("capid"), min_value=1)
    if not capid:
        return jsonify({"status": "error", "message": "Invalid CAPID"}), 400
    capid = str(capid)
    note = sanitize_string(request.form.get("note", ""), max_length=200)

    if action == "add":
        ok, err = add_ignored_capid(capid, note=note or None, added_by=current_user.id)
        if not ok:
            return jsonify({"status": "error", "message": err}), 400
        log_system_change(current_user.id, "member_list_ignore_add", {"capid": capid})
        return jsonify({"status": "ok", "message": f"CAPID {capid} added to ignore list"})
    if action == "remove":
        ok, err = remove_ignored_capid(capid)
        if not ok:
            return jsonify({"status": "error", "message": err}), 400
        log_system_change(current_user.id, "member_list_ignore_remove", {"capid": capid})
        return jsonify({"status": "ok", "message": f"CAPID {capid} removed from ignore list"})
    return jsonify({"status": "error", "message": "Invalid action"}), 400


@admin_bp.route("/member_lists/nickname", methods=["POST"])
@login_required
@require_admin_or_superadmin
def member_list_nickname():
    from flask_login import current_user
    from utils.sanitize import sanitize_string, sanitize_numeric
    from utils.member_lists import upsert_member_nickname, remove_member_nickname

    action = sanitize_string(request.form.get("action", ""), max_length=10)
    capid = sanitize_numeric(request.form.get("capid"), min_value=1)
    if not capid:
        return jsonify({"status": "error", "message": "Invalid CAPID"}), 400
    capid = str(capid)

    if action == "save":
        nickname = sanitize_string(request.form.get("nickname", ""), max_length=20)
        # sanitize_string escapes HTML; nicknames need raw letters - use form value carefully
        nickname = (request.form.get("nickname") or "").strip()[:20]
        ok, err = upsert_member_nickname(capid, nickname, updated_by=current_user.id)
        if not ok:
            return jsonify({"status": "error", "message": err}), 400
        log_system_change(current_user.id, "member_list_nickname_save", {"capid": capid, "nickname": nickname})
        return jsonify({"status": "ok", "message": f"Nickname saved for CAPID {capid}"})
    if action == "remove":
        ok, err = remove_member_nickname(capid)
        if not ok:
            return jsonify({"status": "error", "message": err}), 400
        log_system_change(current_user.id, "member_list_nickname_remove", {"capid": capid})
        return jsonify({"status": "ok", "message": f"Nickname override removed for CAPID {capid}"})
    return jsonify({"status": "error", "message": "Invalid action"}), 400


@admin_bp.route("/member_lists/reserved_email", methods=["POST"])
@login_required
@require_admin_or_superadmin
def member_list_reserved_email():
    from flask_login import current_user
    from utils.sanitize import sanitize_string, sanitize_email
    from utils.member_lists import add_reserved_match_email, remove_reserved_match_email

    action = sanitize_string(request.form.get("action", ""), max_length=10)
    email = sanitize_email(request.form.get("email"))
    if not email:
        return jsonify({"status": "error", "message": "Invalid email"}), 400
    note = sanitize_string(request.form.get("note", ""), max_length=200)

    if action == "add":
        ok, err = add_reserved_match_email(email, note=note or None, added_by=current_user.id)
        if not ok:
            return jsonify({"status": "error", "message": err}), 400
        log_system_change(current_user.id, "member_list_reserved_email_add", {"email": email})
        return jsonify({"status": "ok", "message": f"{email} added to reserved match list"})
    if action == "remove":
        ok, err = remove_reserved_match_email(email)
        if not ok:
            return jsonify({"status": "error", "message": err}), 400
        log_system_change(current_user.id, "member_list_reserved_email_remove", {"email": email})
        return jsonify({"status": "ok", "message": f"{email} removed from reserved match list"})
    return jsonify({"status": "error", "message": "Invalid action"}), 400

@admin_bp.route("/inactive_ou_users")
@login_required
@require_admin_or_helper
def inactive_ou_users():
    """List users currently in the Inactive OU and users that should be moved (viewable by all admins, actions Super-Admin only)."""
    from utils.google_workspace import get_workspace_users, get_ou_leaf_name
    from flask_login import current_user
    from data.sync import load_capwatch_data
    import os
    
    db = get_db()
    
    # Get user role
    email = current_user.email.lower() if current_user.email else ""
    if email in current_app.config.get("SUPERADMIN_EMAILS", []):
        user_role = "Super-Admin"
        is_superadmin = True
    elif email in current_app.config.get("ADMIN_HELPER_EMAILS", []):
        user_role = "Helper"
        is_superadmin = False
    else:
        user_role = "Admin"
        is_superadmin = False
    
    # Target inactive OUs (from .env)
    INACTIVE_OU = os.getenv("INACTIVE_OU", "")
    DECEASED_OU = os.getenv("DECEASED_OU", "")
    RETIRED_OU = os.getenv("RETIRED_OU", "")
    ROOT_OU = "/"
    
    # Load CAPWATCH data to check current member status
    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
    members, _ = load_capwatch_data(cap_dir)
    
    # Build a map of all members by CAPID (for type checking)
    all_members_by_capid = {
        str(m["CAPID"]): m
        for m in members
    }
    
    # Build sets of CAPIDs (only SENIOR and FIFTY YEAR - exclude CADET)
    capwatch_capids = {
        str(m["CAPID"]): m.get("Unit", "")
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
        and m.get("MbrStatus") == "ACTIVE"
        and m.get("Unit") != "000"
    }
    
    unit_000_capids = {
        str(m["CAPID"])
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
        and m.get("MbrStatus") == "ACTIVE"
        and m.get("Unit") == "000"
    }
    
    # Get all workspace users
    workspace_users = get_workspace_users()
    
    # Get all matched users
    matched_users = list(db.match_results.find({}))
    matched_capids = {str(m.get("capid", "")) for m in matched_users if m.get("capid")}
    
    # Build capid to email mapping
    capid_to_email = {}
    capid_to_workspace_user = {}
    for user in workspace_users:
        primary_email = user.get("primaryEmail", "")
        if not primary_email:
            continue
        capid = (
            user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        if capid:
            capid_to_email[str(capid)] = primary_email
            capid_to_workspace_user[str(capid)] = user
    
    inactive_users = []
    pending_moves = []
    
    # Check all matched users
    for capid in matched_capids:
        workspace_user = capid_to_workspace_user.get(capid)
        if not workspace_user:
            continue
        
        # Only process users with CAPID in custom schema
        user_capid = (
            workspace_user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        if not user_capid or str(user_capid) != capid:
            continue
        
        # Check if this member is a CADET - skip CADETs as they're not managed by this system
        member_data = all_members_by_capid.get(capid)
        if member_data:
            member_type = member_data.get("Type", "")
            if member_type == "CADET":
                # Skip CADET members - they're not managed by this onboarding system
                continue
        
        current_ou = workspace_user.get("orgUnitPath", "/")
        workspace_email = capid_to_email.get(capid)
        
        # Determine if user should be moved
        should_move = False
        reason = ""
        
        if capid in unit_000_capids:
            should_move = True
            reason = "Unit 000"
        elif capid not in capwatch_capids:
            should_move = True
            reason = "Not in CAPWATCH"
        
        # Get match record
        match_record = db.match_results.find_one({"capid": capid})
        
        user_info = {
            "capid": capid,
            "email": workspace_email,
            "name": f"{workspace_user.get('name', {}).get('givenName', '')} {workspace_user.get('name', {}).get('familyName', '')}".strip(),
            "reason": reason,
            "match_code": match_record.get("match_code", "") if match_record else "",
            "current_ou": current_ou,
            "current_ou_leaf": get_ou_leaf_name(current_ou)
        }
        
        if current_ou in [INACTIVE_OU, DECEASED_OU, RETIRED_OU]:
            # Already in inactive OU
            # Find the FIRST time they were moved to inactive (earliest moved_at date)
            move_record = db.ou_moves.find_one(
                {"capid": capid, "direction": "to_inactive"},
                sort=[("moved_at", 1)]  # Sort ascending to get FIRST occurrence
            )
            user_info["moved_at"] = move_record.get("moved_at") if move_record else None
            user_info["status"] = "moved"
            
            # Get member info from the move record if available (for users not in CAPWATCH)
            if move_record and move_record.get("member_info"):
                member_info = move_record["member_info"]
                user_info["name"] = f"{member_info.get('rank', '')} {member_info.get('first_name', '')} {member_info.get('last_name', '')}".strip()
                if not user_info["reason"]:
                    user_info["reason"] = move_record.get("reason", "")
            
            # Override reason if user is in Deceased or Retired OU
            if current_ou == DECEASED_OU:
                user_info["reason"] = "Deceased"
            elif current_ou == RETIRED_OU:
                user_info["reason"] = "Retired"
            
            inactive_users.append(user_info)
        elif should_move and current_ou != INACTIVE_OU:
            # Should be moved but hasn't been
            # Find when this condition was first noticed
            first_notice_record = db.ou_moves.find_one(
                {"capid": capid, "direction": "to_inactive", "moved": False},
                sort=[("moved_at", 1)]  # Sort ascending to get FIRST occurrence
            )
            user_info["first_noticed_at"] = first_notice_record.get("moved_at") if first_notice_record else None
            user_info["status"] = "pending"
            pending_moves.append(user_info)
    
    # Sort inactive users by moved_at date (newest first)
    inactive_users.sort(key=lambda x: x["moved_at"] if x.get("moved_at") else datetime.min, reverse=True)
    
    # Sort pending moves by reason
    pending_moves.sort(key=lambda x: (x["reason"], x["capid"]))
    
    return render_template(
        "admin_inactive_ou_users.html",
        inactive_users=inactive_users,
        pending_moves=pending_moves,
        inactive_count=len(inactive_users),
        pending_count=len(pending_moves),
        total_count=len(inactive_users) + len(pending_moves),
        user_role=user_role,
        is_superadmin=is_superadmin
    )


@admin_bp.route("/credential_reset_logs")
@login_required
@require_admin_or_helper
def credential_reset_logs():
    """Show credential reset logs."""
    db = get_db()
    sort_by = request.args.get("sort_by", "reset_date")
    order = request.args.get("order", "desc")  # Newest first by default
    
    # Query reset logs (we'll create this collection)
    logs = list(db.credential_reset_logs.find().sort(sort_by, 1 if order == "asc" else -1))
    
    return render_template(
        "admin_credential_reset_logs.html",
        logs=logs,
        sort_by=sort_by,
        order=order,
        next_order="desc" if order == "asc" else "asc"
    )


@admin_bp.route("/admin_sessions")
@login_required
@require_admin_or_helper
def admin_sessions():
    """Show currently active admin sessions."""
    from utils.admin_logging import get_active_admin_sessions, log_admin_session
    from flask_login import current_user
    
    # Log access for active session tracking (but don't print to reduce noise)
    log_admin_session(current_user.id, "access", {"page": "admin_sessions"})
    sessions = get_active_admin_sessions()
    
    # Check if current user is super-admin
    superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
    if isinstance(superadmin_emails, str):
        superadmin_emails = [e.strip() for e in superadmin_emails.split(",")]
    is_superadmin = current_user.id in superadmin_emails
    
    return render_template("admin_sessions.html", sessions=sessions, is_superadmin=is_superadmin)


@admin_bp.route("/bulk_operations_log")
@login_required
@require_admin_or_helper
def bulk_operations_log():
    """Show bulk operations log."""
    from flask_login import current_user
    db = get_db()
    sort_by = request.args.get("sort_by", "timestamp")
    order = request.args.get("order", "desc")  # Newest first by default
    
    # Session access logging removed to reduce noise
    
    # Query bulk operations logs
    logs = list(db.bulk_operations_log.find().sort(sort_by, 1 if order == "asc" else -1).limit(100))
    
    # Check if current user is super-admin
    superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
    if isinstance(superadmin_emails, str):
        superadmin_emails = [e.strip() for e in superadmin_emails.split(",")]
    is_superadmin = current_user.id in superadmin_emails
    
    return render_template(
        "admin_bulk_operations_log.html",
        logs=logs,
        sort_by=sort_by,
        order=order,
        next_order="desc" if order == "asc" else "asc",
        is_superadmin=is_superadmin
    )


@admin_bp.route("/system_changes_log")
@login_required
@require_admin_or_helper
def system_changes_log():
    """Show system changes log."""
    from flask_login import current_user
    db = get_db()
    sort_by = request.args.get("sort_by", "timestamp")
    order = request.args.get("order", "desc")  # Newest first by default
    
    # Session access logging removed to reduce noise
    
    # Query system changes logs
    logs = list(db.system_changes_log.find().sort(sort_by, 1 if order == "asc" else -1).limit(100))
    
    # Check if current user is super-admin
    superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
    if isinstance(superadmin_emails, str):
        superadmin_emails = [e.strip() for e in superadmin_emails.split(",")]
    is_superadmin = current_user.id in superadmin_emails
    
    return render_template(
        "admin_system_changes_log.html",
        logs=logs,
        sort_by=sort_by,
        order=order,
        next_order="desc" if order == "asc" else "asc",
        is_superadmin=is_superadmin
    )


@admin_bp.route("/failed_operations_log")
@login_required
@require_admin_or_helper
def failed_operations_log():
    """Show failed operations log."""
    from flask_login import current_user
    db = get_db()
    sort_by = request.args.get("sort_by", "timestamp")
    order = request.args.get("order", "desc")  # Newest first by default
    
    # Session access logging removed to reduce noise
    
    # Query failed operations logs
    logs = list(db.failed_operations_log.find().sort(sort_by, 1 if order == "asc" else -1).limit(100))
    
    return render_template(
        "admin_failed_operations_log.html",
        logs=logs,
        sort_by=sort_by,
        order=order,
        next_order="desc" if order == "asc" else "asc"
    )

@admin_bp.route("/activity_log")
@login_required
@require_admin_or_helper
def activity_log():
    """Display admin activity log with 30-day history, search, and pagination."""
    from flask_login import current_user
    from datetime import datetime, timedelta
    db = get_db()
    
    # Pagination
    page = int(request.args.get("page", 1))
    per_page = 50
    skip = (page - 1) * per_page
    
    # Sorting
    sort_by = request.args.get("sort_by", "timestamp")
    order = request.args.get("order", "desc")
    
    # Search filters
    admin_filter = request.args.get("admin", "").strip()
    type_filter = request.args.get("type", "").strip()
    ip_filter = request.args.get("ip", "").strip()
    
    # Build query - last 30 days
    thirty_days_ago = datetime.utcnow() - timedelta(days=30)
    query = {"timestamp": {"$gte": thirty_days_ago}}
    
    # Apply filters
    if admin_filter:
        query["admin_email"] = {"$regex": admin_filter, "$options": "i"}
    if type_filter:
        query["activity_type"] = {"$regex": type_filter, "$options": "i"}
    if ip_filter:
        query["ip_address"] = {"$regex": ip_filter, "$options": "i"}
    
    # Get total count for pagination
    total_logs = db.activity_log.count_documents(query)
    total_pages = (total_logs + per_page - 1) // per_page
    
    # Query logs with pagination
    logs = list(db.activity_log.find(query)
                .sort(sort_by, 1 if order == "asc" else -1)
                .skip(skip)
                .limit(per_page))
    
    # Check if current user is super-admin
    superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
    if isinstance(superadmin_emails, str):
        superadmin_emails = [e.strip() for e in superadmin_emails.split(",")]
    is_superadmin = current_user.id in superadmin_emails
    
    # Get unique activity types for filter dropdown
    activity_types = db.activity_log.distinct("activity_type", {"timestamp": {"$gte": thirty_days_ago}})
    
    return render_template(
        "admin_activity_log.html",
        logs=logs,
        sort_by=sort_by,
        order=order,
        next_order="desc" if order == "asc" else "asc",
        page=page,
        total_pages=total_pages,
        total_logs=total_logs,
        admin_filter=admin_filter,
        type_filter=type_filter,
        ip_filter=ip_filter,
        is_superadmin=is_superadmin,
        activity_types=sorted(activity_types)
    )

@admin_bp.route("/auto_provision_status")
@login_required
@require_admin_or_helper
def auto_provision_status():
    """Get the current status of auto-provisioning toggle."""
    from utils.capwatch_monitor import is_auto_provision_enabled
    return jsonify({"enabled": is_auto_provision_enabled()})

@admin_bp.route("/toggle_auto_provision", methods=["POST"])
@login_required
@require_superadmin
def toggle_auto_provision():
    """Toggle the automatic provisioning on/off."""
    from flask_login import current_user
    from utils.capwatch_monitor import set_auto_provision_enabled, is_auto_provision_enabled
    
    # Get current state
    current_state = is_auto_provision_enabled()
    new_state = not current_state
    
    # Update state
    set_auto_provision_enabled(new_state)
    
    # Log the change
    log_system_change(
        current_user.id, 
        "auto_provision_toggle", 
        {
            "previous_state": current_state,
            "new_state": new_state,
            "action": "enabled" if new_state else "disabled"
        }
    )
    # Avoid flashing here because this endpoint returns JSON and may be called via fetch,
    # which would leave residual flash messages on unrelated pages.
    status_text = "enabled" if new_state else "disabled"
    
    return jsonify({
        "status": "ok",
        "enabled": new_state,
        "message": f"Automatic provisioning {status_text}"
    })

@admin_bp.route("/auto_nudging_status")
@login_required
@require_admin_or_helper
def auto_nudging_status():
    """Get the current auto-nudging status."""
    from utils.capwatch_monitor import is_auto_nudging_enabled
    return jsonify({"enabled": is_auto_nudging_enabled()})


@admin_bp.route("/graduated_nudging_status")
@login_required
@require_admin_or_helper
def graduated_nudging_status():
    """Graduated 7/14/30-day spacing vs fixed-hour reminders (TOS + login nudges)."""
    from utils.capwatch_monitor import is_graduated_nudging_enabled
    return jsonify({"enabled": is_graduated_nudging_enabled()})


@admin_bp.route("/toggle_graduated_nudging", methods=["POST"])
@login_required
@require_superadmin
def toggle_graduated_nudging():
    from flask_login import current_user
    from utils.capwatch_monitor import (
        is_graduated_nudging_enabled,
        set_graduated_nudging_enabled,
    )

    current_state = is_graduated_nudging_enabled()
    new_state = not current_state
    set_graduated_nudging_enabled(new_state)
    log_system_change(
        current_user.id,
        "graduated_nudging_toggle",
        {
            "previous_state": current_state,
            "new_state": new_state,
            "action": "enabled" if new_state else "disabled",
        },
    )
    return jsonify({"status": "ok", "enabled": new_state})

@admin_bp.route("/auto_ou_move_status")
@login_required
@require_admin_or_helper
def auto_ou_move_status():
    """Get the current auto-ou-move status."""
    from utils.capwatch_monitor import is_auto_ou_move_enabled
    return jsonify({"enabled": is_auto_ou_move_enabled()})

@admin_bp.route("/toggle_auto_nudging", methods=["POST"])
@login_required
@require_superadmin
def toggle_auto_nudging():
    """Toggle the automatic TOS nudging on/off."""
    from flask_login import current_user
    from utils.capwatch_monitor import set_auto_nudging_enabled, is_auto_nudging_enabled
    import threading
    
    # Get current state
    current_state = is_auto_nudging_enabled()
    new_state = not current_state
    
    # Update state
    set_auto_nudging_enabled(new_state)
    
    # Log the change
    log_system_change(
        current_user.id, 
        "auto_nudging_toggle", 
        {
            "previous_state": current_state,
            "new_state": new_state,
            "action": "enabled" if new_state else "disabled"
        }
    )
    
    # If auto-nudging was just enabled, trigger the nudging process immediately
    if new_state and not current_state:
        print(f"[Auto-Nudging] Auto-nudging enabled - triggering immediate nudging process")
        current_app.logger.info(f"[Auto-Nudging] Auto-nudging enabled by {current_user.id} - triggering immediate nudging process")
        
        # Run the nudging process in a background thread to avoid blocking the response
        # Need to pass the app instance, not use current_app
        app_instance = current_app._get_current_object()
        
        def trigger_nudging(app):
            from scheduler import send_tos_reminders
            with app.app_context():
                send_tos_reminders(app)
        
        nudging_thread = threading.Thread(target=trigger_nudging, args=(app_instance,), daemon=True)
        nudging_thread.start()
        print(f"[Auto-Nudging] Background thread started to process immediate nudges")
    
    return jsonify({
        "status": "ok",
        "enabled": new_state
    })

@admin_bp.route("/toggle_auto_ou_move", methods=["POST"])
@login_required
@require_superadmin
def toggle_auto_ou_move():
    """Toggle the automatic OU movement on/off."""
    from flask_login import current_user
    from utils.capwatch_monitor import set_auto_ou_move_enabled, is_auto_ou_move_enabled
    
    # Get current state
    current_state = is_auto_ou_move_enabled()
    new_state = not current_state
    
    # Update state
    set_auto_ou_move_enabled(new_state)
    
    # Log the change
    log_system_change(
        current_user.id, 
        "auto_ou_move_toggle", 
        {
            "previous_state": current_state,
            "new_state": new_state,
            "action": "enabled" if new_state else "disabled"
        }
    )
    
    return jsonify({
        "status": "ok",
        "enabled": new_state
    })

@admin_bp.route("/undo_ou_move", methods=["POST"])
@login_required
@require_superadmin
def undo_ou_move():
    """Move users back from Inactive OU (or Deceased/Retired) to root OU or Inactive OU (Super-Admin only)."""
    from flask_login import current_user
    from utils.google_workspace import move_user_to_ou, unsuspend_user, get_workspace_users, get_user_ou_path
    from utils.admin_logging import log_activity
    from utils.sanitize import sanitize_capid
    
    from utils.env_config import get_inactive_ou, get_deceased_ou, get_retired_ou
    db = get_db()
    ROOT_OU = "/"
    INACTIVE_OU = get_inactive_ou()
    DECEASED_OU = get_deceased_ou()
    RETIRED_OU = get_retired_ou()
    
    # Sanitize CAPID list
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.inactive_ou_users"))
    
    # Get workspace users to find emails and current OUs
    workspace_users = get_workspace_users()
    capid_to_email = {}
    capid_to_ou = {}
    capid_to_workspace_user = {}
    for user in workspace_users:
        primary_email = user.get("primaryEmail", "")
        if not primary_email:
            continue
        user_capid = (
            user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        if user_capid:
            capid_to_email[str(user_capid)] = primary_email
            capid_to_ou[str(user_capid)] = user.get("orgUnitPath", "/")
            capid_to_workspace_user[str(user_capid)] = user
    
    moved_back = 0
    errors = []
    
    for capid in selected_capids:
        workspace_email = capid_to_email.get(capid)
        if not workspace_email:
            errors.append(f"CAPID {capid}: No workspace email found")
            continue
        
        # Get current OU
        current_ou = capid_to_ou.get(capid, "/")
        
        # Determine target OU based on current location
        if current_ou in [DECEASED_OU, RETIRED_OU]:
            # Move from Deceased/Retired back to regular Inactive OU
            target_ou = INACTIVE_OU
            should_unsuspend = True
            undo_type = "deceased_or_retired_to_inactive"
        else:
            # Move from regular Inactive back to root
            target_ou = ROOT_OU
            should_unsuspend = False
            undo_type = "inactive_to_root"
        
        if move_user_to_ou(workspace_email, target_ou):
            # Unsuspend account if moving from Deceased/Retired
            unsuspend_success = True
            if should_unsuspend:
                unsuspend_success = unsuspend_user(workspace_email, reason="Undoing Deceased/Retired status")
                if not unsuspend_success:
                    errors.append(f"CAPID {capid}: Moved to Inactive but failed to unsuspend account")
            
            # Record in MongoDB
            db.ou_moves.insert_one({
                "capid": capid,
                "email": workspace_email,
                "reason": "Manual undo by Super-Admin",
                "moved_at": datetime.utcnow(),
                "from_ou": current_ou,
                "to_ou": target_ou,
                "direction": undo_type,
                "moved_by": current_user.id,
                "unsuspended": should_unsuspend and unsuspend_success
            })
            
            # Send reactivate notice email (only for inactive_to_root moves, not deceased/retired to inactive)
            if undo_type == "inactive_to_root":
                try:
                    # Get member data from CAPWATCH
                    from data.sync import load_capwatch_data
                    import os
                    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
                    members, _ = load_capwatch_data(cap_dir)
                    member_data = next((m for m in members if str(m.get("CAPID")) == capid), {})
                    
                    first_name = member_data.get("NameFirst", "")
                    last_name = member_data.get("NameLast", "")
                    rank = member_data.get("Rank", "")
                    
                    # Get contact email from multiple sources (CAPWATCH is source of truth)
                    contact_email = ""
                    
                    # 1. Try current CAPWATCH data first (source of truth)
                    contact_email = member_data.get("Email", "")
                    
                    # 2. If not in CAPWATCH, try workspace user's secondary email (set during provisioning)
                    if not contact_email:
                        workspace_user = capid_to_workspace_user.get(capid)
                        if workspace_user:
                            workspace_emails = workspace_user.get("emails", [])
                            for email_obj in workspace_emails:
                                if email_obj.get("type") == "work" and email_obj.get("address"):
                                    contact_email = email_obj["address"]
                                    break
                    
                    # 3. Look up stored email from previous ou_moves
                    if not contact_email:
                        previous_move = db.ou_moves.find_one(
                            {"capid": capid, "member_info.contact_email": {"$exists": True, "$ne": ""}},
                            sort=[("moved_at", -1)]
                        )
                        if previous_move and previous_move.get("member_info", {}).get("contact_email"):
                            contact_email = previous_move["member_info"]["contact_email"]
                    
                    # Send reactivate notice (one email to member with workspace BCC'd, one to IT)
                    send_reactivate_notice(
                        capid=capid,
                        first_name=first_name,
                        last_name=last_name,
                        rank=rank,
                        workspace_email=workspace_email,
                        contact_email=contact_email
                    )
                except Exception as email_error:
                    current_app.logger.error(f"Error sending reactivate notice email for CAPID {capid}: {email_error}")
            
            # Log activity
            try:
                log_activity(
                    current_user.id,
                    "ou_move_undo",
                    f"Moved {workspace_email} (CAPID {capid}) back to root OU",
                    {"capid": capid, "email": workspace_email, "to_ou": ROOT_OU}
                )
            except Exception as log_error:
                current_app.logger.error(f"Error logging OU move undo: {log_error}")
            
            moved_back += 1
        else:
            errors.append(f"CAPID {capid}: Failed to move user")
    
    if moved_back > 0:
        flash(f"Successfully moved {moved_back} user(s) back to root OU.", "success")
    if errors:
        flash(f"Errors: {', '.join(errors)}", "error")
    
    return redirect(url_for("admin.inactive_ou_users"))

@admin_bp.route("/mark_as_deceased", methods=["POST"])
@login_required
@require_admin_or_superadmin
def mark_as_deceased():
    """Move user to Inactive/Deceased OU and suspend account (Admin & Super-Admin)."""
    from flask_login import current_user
    from utils.google_workspace import move_user_to_ou, suspend_user, get_workspace_users
    from utils.admin_logging import log_activity
    from utils.sanitize import sanitize_capid
    
    from utils.env_config import get_deceased_ou
    db = get_db()
    DECEASED_OU = get_deceased_ou()
    
    # Get single CAPID (this action is only for one user at a time)
    capid = sanitize_capid(request.form.get("capid", ""))
    
    if not capid:
        flash("No valid CAPID provided.", "warning")
        return redirect(url_for("admin.inactive_ou_users"))
    
    # Get workspace users to find email
    workspace_users = get_workspace_users()
    workspace_email = None
    for user in workspace_users:
        user_capid = (
            user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        if user_capid and str(user_capid) == capid:
            workspace_email = user.get("primaryEmail", "")
            break
    
    if not workspace_email:
        flash(f"CAPID {capid}: No workspace email found", "error")
        return redirect(url_for("admin.inactive_ou_users"))
    
    # Move to Deceased OU
    move_success = move_user_to_ou(workspace_email, DECEASED_OU)
    if not move_success:
        flash(f"Failed to move {workspace_email} to Deceased OU", "error")
        return redirect(url_for("admin.inactive_ou_users"))
    
    # Suspend the account
    suspend_success = suspend_user(workspace_email, reason="Marked as Deceased")
    if not suspend_success:
        flash(f"Moved to Deceased OU but failed to suspend account for {workspace_email}", "warning")
    
    # Record in MongoDB
    db.ou_moves.insert_one({
        "capid": capid,
        "email": workspace_email,
        "reason": "Marked as Deceased",
        "moved_at": datetime.utcnow(),
        "to_ou": DECEASED_OU,
        "direction": "to_deceased",
        "moved_by": current_user.id,
        "workspace_suspended": suspend_success
    })
    
    # Log activity
    try:
        log_activity(
            current_user.id,
            "mark_as_deceased",
            f"Marked {workspace_email} (CAPID {capid}) as Deceased - moved to {DECEASED_OU} and suspended account",
            {"capid": capid, "email": workspace_email, "to_ou": DECEASED_OU, "suspended": suspend_success}
        )
    except Exception as log_error:
        current_app.logger.error(f"Error logging mark as deceased: {log_error}")
    
    return redirect(url_for("admin.inactive_ou_users"))

@admin_bp.route("/mark_as_retired", methods=["POST"])
@login_required
@require_admin_or_superadmin
def mark_as_retired():
    """Move user to Inactive/Retired OU and suspend account (Admin & Super-Admin)."""
    from flask_login import current_user
    from utils.google_workspace import move_user_to_ou, suspend_user, get_workspace_users
    from utils.admin_logging import log_activity
    from utils.sanitize import sanitize_capid
    
    from utils.env_config import get_retired_ou
    db = get_db()
    RETIRED_OU = get_retired_ou()
    
    # Get single CAPID (this action is only for one user at a time)
    capid = sanitize_capid(request.form.get("capid", ""))
    
    if not capid:
        flash("No valid CAPID provided.", "warning")
        return redirect(url_for("admin.inactive_ou_users"))
    
    # Get workspace users to find email
    workspace_users = get_workspace_users()
    workspace_email = None
    for user in workspace_users:
        user_capid = (
            user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        if user_capid and str(user_capid) == capid:
            workspace_email = user.get("primaryEmail", "")
            break
    
    if not workspace_email:
        flash(f"CAPID {capid}: No workspace email found", "error")
        return redirect(url_for("admin.inactive_ou_users"))
    
    # Move to Retired OU
    move_success = move_user_to_ou(workspace_email, RETIRED_OU)
    if not move_success:
        flash(f"Failed to move {workspace_email} to Retired OU", "error")
        return redirect(url_for("admin.inactive_ou_users"))
    
    # Suspend the account
    suspend_success = suspend_user(workspace_email, reason="Marked as Retired")
    if not suspend_success:
        flash(f"Moved to Retired OU but failed to suspend account for {workspace_email}", "warning")
    
    # Record in MongoDB
    db.ou_moves.insert_one({
        "capid": capid,
        "email": workspace_email,
        "reason": "Marked as Retired",
        "moved_at": datetime.utcnow(),
        "to_ou": RETIRED_OU,
        "direction": "to_retired",
        "moved_by": current_user.id,
        "workspace_suspended": suspend_success
    })
    
    # Log activity
    try:
        log_activity(
            current_user.id,
            "mark_as_retired",
            f"Marked {workspace_email} (CAPID {capid}) as Retired - moved to {RETIRED_OU} and suspended account",
            {"capid": capid, "email": workspace_email, "to_ou": RETIRED_OU, "suspended": suspend_success}
        )
    except Exception as log_error:
        current_app.logger.error(f"Error logging mark as retired: {log_error}")
    
    return redirect(url_for("admin.inactive_ou_users"))

@admin_bp.route("/confirm_ou_move", methods=["POST"])
@login_required
@require_superadmin
def confirm_ou_move():
    """Manually move users to Inactive OU (Super-Admin only)."""
    from flask_login import current_user
    from utils.google_workspace import move_user_to_ou, get_workspace_users
    from utils.admin_logging import log_activity
    from utils.sanitize import sanitize_capid
    
    from utils.env_config import get_inactive_ou
    db = get_db()
    ROOT_OU = "/"
    INACTIVE_OU = get_inactive_ou()
    
    # Sanitize CAPID list
    raw_capids = request.form.getlist("capid")
    selected_capids = [sanitize_capid(capid) for capid in raw_capids if capid]
    selected_capids = [capid for capid in selected_capids if capid]
    
    if not selected_capids:
        flash("No valid CAPIDs selected.", "warning")
        return redirect(url_for("admin.inactive_ou_users"))
    
    # Get workspace users to find emails and reasons
    workspace_users = get_workspace_users()
    capid_to_email = {}
    capid_to_workspace_user = {}
    for user in workspace_users:
        primary_email = user.get("primaryEmail", "")
        if not primary_email:
            continue
        capid = (
            user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        if capid:
            capid_to_email[str(capid)] = primary_email
            capid_to_workspace_user[str(capid)] = user
    
    # Load CAPWATCH data to determine reason
    from data.sync import load_capwatch_data
    import os
    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
    members, _ = load_capwatch_data(cap_dir)
    
    unit_000_capids = {
        str(m["CAPID"])
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
        and m.get("MbrStatus") == "ACTIVE"
        and m.get("Unit") == "000"
    }
    
    capwatch_capids = {
        str(m["CAPID"])
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
        and m.get("MbrStatus") == "ACTIVE"
        and m.get("Unit") != "000"
    }
    
    moved = 0
    errors = []
    
    for capid in selected_capids:
        workspace_email = capid_to_email.get(capid)
        if not workspace_email:
            errors.append(f"CAPID {capid}: No workspace email found")
            continue
        
        workspace_user = capid_to_workspace_user.get(capid)
        current_ou = workspace_user.get("orgUnitPath", "/") if workspace_user else "/"
        
        # Determine reason
        if capid in unit_000_capids:
            reason = "Unit 000"
        elif capid not in capwatch_capids:
            reason = "Not in CAPWATCH"
        else:
            reason = "Manual move by Super-Admin"
        
        if move_user_to_ou(workspace_email, INACTIVE_OU):
            # Record in MongoDB
            db.ou_moves.insert_one({
                "capid": capid,
                "email": workspace_email,
                "reason": reason,
                "moved_at": datetime.utcnow(),
                "from_ou": current_ou,
                "to_ou": INACTIVE_OU,
                "direction": "to_inactive",
                "moved_by": current_user.id
            })
            
            # Send inactive notice email
            try:
                member_data = next((m for m in members if str(m.get("CAPID")) == capid), {})
                first_name = member_data.get("NameFirst", "")
                last_name = member_data.get("NameLast", "")
                rank = member_data.get("Rank", "")
                contact_email = member_data.get("Email", workspace_email)
                
                send_inactive_notice(
                    capid=capid,
                    first_name=first_name,
                    last_name=last_name,
                    rank=rank,
                    workspace_email=workspace_email,
                    contact_email=contact_email,
                    reason=reason
                )
            except Exception as email_error:
                current_app.logger.error(f"Error sending inactive notice email for CAPID {capid}: {email_error}")
            
            # Log activity
            try:
                log_activity(
                    current_user.id,
                    "ou_move_confirm",
                    f"Moved {workspace_email} (CAPID {capid}) to Inactive OU - Reason: {reason}",
                    {"capid": capid, "email": workspace_email, "reason": reason, "to_ou": INACTIVE_OU}
                )
            except Exception as log_error:
                current_app.logger.error(f"Error logging OU move confirm: {log_error}")
            
            moved += 1
        else:
            errors.append(f"CAPID {capid}: Failed to move user")
    
    if moved > 0:
        flash(f"Successfully moved {moved} user(s) to Inactive OU.", "success")
    if errors:
        flash(f"Errors: {', '.join(errors)}", "error")
    
    return redirect(url_for("admin.inactive_ou_users"))

@admin_bp.route("/discrepancy")
@login_required
@require_admin_or_superadmin
def review_discrepancy():
    """
    Show workspace users that aren't managed by the script (discrepancy).
    """
    from flask_login import current_user
    from utils.google_workspace import get_workspace_users
    from utils.debug_logger import get_debug_logger
    
    db = get_db()
    
    # Check if user is superadmin or admin (for suspend/unsuspend permissions)
    email = current_user.email.lower() if current_user.email else ""
    superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
    admin_emails = current_app.config.get("ADMIN_EMAILS", [])
    is_superadmin = email in superadmin_emails
    # Check if user is admin or superadmin (including Google Groups)
    is_admin_or_superadmin = email in superadmin_emails or email in admin_emails
    # Also check Google Groups membership
    if not is_admin_or_superadmin:
        from utils.google_workspace import is_user_in_group
        all_admin_entries = list(admin_emails) + list(superadmin_emails)
        for admin_entry in all_admin_entries:
            if is_user_in_group(email, admin_entry):
                is_admin_or_superadmin = True
                break
    
    try:
        # Get all workspace users
        workspace_users = get_workspace_users()
        
        # Get all CAPIDs the script knows about
        # From match_results
        matched_capids = set()
        for match in db.match_results.find({}, {"capid": 1}):
            capid = match.get("capid")
            if capid:
                matched_capids.add(str(capid))
        
        # From pending_members
        pending_capids = set()
        for pending in db.pending_members.find({}, {"CAPID": 1}):
            capid = pending.get("CAPID")
            if capid:
                pending_capids.add(str(capid))
        
        all_known_capids = matched_capids | pending_capids
        
        # Get all workspace emails the script knows about
        known_emails = set()
        
        # From match_results
        for match in db.match_results.find({}, {"primary_email": 1, "email": 1}):
            email = match.get("primary_email") or match.get("email")
            if email:
                known_emails.add(email.lower())
        
        # From pending_members
        for pending in db.pending_members.find({}, {"workspace_email": 1, "contact_email": 1, "Email": 1, "email": 1}):
            for field in ["workspace_email", "contact_email", "Email", "email"]:
                email = pending.get(field)
                if email:
                    known_emails.add(str(email).lower())
        
        # Get all reserved accounts
        reserved_accounts = {doc["primary_email"] for doc in db.reserved_accounts.find({}, {"primary_email": 1})}
        
        # Find unmanaged workspace users
        unmanaged_users = []
        for user in workspace_users:
            primary_email = user.get("primaryEmail", "")
            primary_email_lower = primary_email.lower()
            
            # Check if this email is marked as reserved
            is_reserved = primary_email_lower in reserved_accounts
            
            # Check if we know this email or CAPID
            is_managed = False
            
            # Check by email
            if primary_email_lower in known_emails:
                is_managed = True
            
            # Check by CAPID from custom schema
            custom_schemas = user.get("customSchemas", {})
            cap_schema = custom_schemas.get("CAP", {})
            capid = cap_schema.get("CAPID")
            if capid:
                capid_str = str(capid).strip()
                if capid_str in all_known_capids:
                    is_managed = True
            
            # If not managed, add to list (including reserved accounts so they can be displayed)
            if not is_managed:
                # Extract relevant info
                unmanaged_users.append({
                    "primaryEmail": primary_email,
                    "name": user.get("name", {}).get("fullName", ""),
                    "lastLoginTime": user.get("lastLoginTime"),
                    "creationTime": user.get("creationTime"),
                    "CAPID": capid if capid else "N/A",
                    "suspended": user.get("suspended", False),
                    "archived": user.get("archived", False),
                    "is_reserved": is_reserved
                })
        
        # Sort by creation time (oldest first, or by name if no creation time)
        unmanaged_users.sort(key=lambda x: (
            x.get("creationTime") or "9999-99-99",
            x.get("name", "").lower()
        ))
        
        count = len(unmanaged_users)
        
        # Sort options
        sort_by = request.args.get("sort_by", "creationTime")
        order = request.args.get("order", "asc")
        next_order = "desc" if order == "asc" else "asc"
        
        if sort_by == "name":
            unmanaged_users.sort(key=lambda x: x.get("name", "").lower(), reverse=(order == "desc"))
        elif sort_by == "email":
            unmanaged_users.sort(key=lambda x: x.get("primaryEmail", "").lower(), reverse=(order == "desc"))
        elif sort_by == "capid":
            # Sort by CAPID, treating "N/A" as a high value (sorted last)
            def capid_sort_key(x):
                capid = x.get("CAPID", "N/A")
                if capid == "N/A":
                    return (1, 0)  # Sort N/A last
                try:
                    return (0, int(capid))  # Numeric sort
                except (ValueError, TypeError):
                    return (0, 0)  # Invalid CAPID, treat as 0
            unmanaged_users.sort(key=capid_sort_key, reverse=(order == "desc"))
        elif sort_by == "status":
            # Sort by status: Active < Suspended < Archived
            def status_sort_key(x):
                if x.get("archived", False):
                    return 2
                elif x.get("suspended", False):
                    return 1
                else:
                    return 0
            unmanaged_users.sort(key=status_sort_key, reverse=(order == "desc"))
        elif sort_by == "lastLoginTime":
            unmanaged_users.sort(key=lambda x: x.get("lastLoginTime") or "0000-00-00", reverse=(order == "desc"))
        elif sort_by == "creationTime":
            unmanaged_users.sort(key=lambda x: x.get("creationTime") or "0000-00-00", reverse=(order == "desc"))
        
        return render_template("admin_discrepancy.html", 
                             unmanaged_users=unmanaged_users,
                             count=count,
                             sort_by=sort_by,
                             order=order,
                             next_order=next_order,
                             is_superadmin=is_superadmin,
                             is_admin_or_superadmin=is_admin_or_superadmin)
        
    except Exception as e:
        current_app.logger.error(f"Error loading discrepancy data: {e}", exc_info=True)
        flash(f"Error loading discrepancy data: {e}", "danger")
        return redirect(url_for("admin.dashboard"))

@admin_bp.route("/discrepancy/set_capid", methods=["POST"])
@login_required
@require_superadmin
def set_discrepancy_capid():
    """
    Allow super-admin to manually map a workspace user to a CAPID.
    """
    from flask_login import current_user
    from utils.google_workspace import set_user_capid
    from utils.db import get_db
    from utils.capwatch import load_capwatch_data
    from utils.admin_logging import log_system_change
    import os
    
    db = get_db()
    primary_email = request.form.get("primary_email")
    capid = request.form.get("capid")
    
    if not primary_email or not capid:
        return jsonify({"status": "error", "message": "Missing required fields"}), 400
    
    # Sanitize inputs
    from utils.sanitize import sanitize_email, sanitize_capid
    primary_email = sanitize_email(primary_email)
    capid_str = sanitize_capid(capid)
    
    if not primary_email:
        return jsonify({"status": "error", "message": "Invalid email address"}), 400
    
    if not capid_str:
        return jsonify({"status": "error", "message": "CAPID must be a valid numeric value"}), 400
    
    # Check if CAPID exists in CAPWATCH
    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
    members, contacts = load_capwatch_data(cap_dir)
    capwatch_capids = {str(m.get("CAPID", "")) for m in members if m.get("CAPID")}
    
    capid_in_capwatch = capid_str in capwatch_capids
    
    # Get member data from CAPWATCH if available
    member_data = None
    contact_email = None
    if capid_in_capwatch:
        # Get member data from members table
        for m in members:
            if str(m.get("CAPID", "")) == capid_str:
                member_data = {
                    "NameFirst": m.get("NameFirst", ""),
                    "Rank": m.get("Rank", ""),
                    "Unit": m.get("Unit", "")
                }
                break
        
        # Get contact email from contacts table (non-workspace domain emails)
        workspace_domain = get_workspace_domain()
        for c in contacts:
            if str(c.get("CAPID", "")) == capid_str:
                if c.get("Type", "").upper() == "EMAIL" and c.get("Priority", "").upper() in ("PRIMARY", "SECONDARY"):
                    email_addr = c.get("Contact", "").strip().lower()
                    if email_addr and not email_addr.endswith(f'@{workspace_domain}'):
                        contact_email = email_addr
                        break
    
    try:
        # Set CAPID in Google Workspace
        result = set_user_capid(
            primary_email=primary_email,
            capid=capid_str,
            contact_email=contact_email,
            user_data=member_data
        )
        
        if not result:
            return jsonify({"status": "error", "message": "Failed to set CAPID in Google Workspace"}), 500
        
        # Log the change
        log_system_change(
            current_user.id,
            "manual_capid_mapping",
            {
                "primary_email": primary_email,
                "capid": capid_str,
                "capid_in_capwatch": capid_in_capwatch,
                "source": "discrepancy_page"
            }
        )
        
        return jsonify({
            "status": "ok",
            "message": f"CAPID {capid_str} set successfully for {primary_email}",
            "capid_in_capwatch": capid_in_capwatch
        })
        
    except Exception as e:
        current_app.logger.error(f"Error setting CAPID for {primary_email}: {e}", exc_info=True)
        return jsonify({"status": "error", "message": f"Error: {str(e)}"}), 500

@admin_bp.route("/discrepancy/suspend", methods=["POST"])
@login_required
@require_admin_or_superadmin
def suspend_user():
    """
    Allow admin or super-admin to suspend a workspace user.
    """
    from flask_login import current_user
    from utils.google_workspace import get_directory_service
    from utils.admin_logging import log_system_change
    
    # Sanitize email input
    from utils.sanitize import sanitize_email
    primary_email = sanitize_email(request.form.get("primary_email"))
    
    print(f"[DEBUG] suspend_user route called with primary_email: {primary_email}")
    print(f"[DEBUG] request.form: {dict(request.form)}")
    print(f"[DEBUG] request.method: {request.method}")
    current_app.logger.info(f"[DEBUG] suspend_user route called - primary_email: {primary_email}, user: {current_user.email}")
    
    if not primary_email:
        print(f"[DEBUG] ERROR: Missing or invalid primary_email")
        return jsonify({"status": "error", "message": "Missing or invalid primary_email"}), 400
    
    try:
        print(f"[DEBUG] Getting directory service...")
        service = get_directory_service()
        
        print(f"[DEBUG] Calling Google API to suspend user: {primary_email}")
        # Update user to suspend
        result = service.users().update(
            userKey=primary_email,
            body={"suspended": True}
        ).execute()
        
        print(f"[DEBUG] Google API call successful for {primary_email}")
        current_app.logger.info(f"[DEBUG] User {primary_email} suspended successfully")
        
        # Log the change
        log_system_change(
            current_user.id,
            "suspend_user",
            {
                "primary_email": primary_email,
                "source": "discrepancy_page"
            }
        )
        
        print(f"[DEBUG] Returning success response for {primary_email}")
        return jsonify({
            "status": "ok",
            "message": f"User {primary_email} has been suspended successfully"
        })
        
    except Exception as e:
        print(f"[DEBUG] ERROR suspending user {primary_email}: {e}")
        current_app.logger.error(f"Error suspending user {primary_email}: {e}", exc_info=True)
        return jsonify({"status": "error", "message": f"Error: {str(e)}"}), 500

@admin_bp.route("/discrepancy/unsuspend", methods=["POST"])
@login_required
@require_admin_or_superadmin
def unsuspend_user():
    """
    Allow admin or super-admin to unsuspend a workspace user.
    """
    from flask_login import current_user
    from utils.google_workspace import get_directory_service
    from utils.admin_logging import log_system_change
    
    # Sanitize email input
    from utils.sanitize import sanitize_email
    primary_email = sanitize_email(request.form.get("primary_email"))
    
    if not primary_email:
        return jsonify({"status": "error", "message": "Missing or invalid primary_email"}), 400
    
    try:
        service = get_directory_service()
        
        # Update user to unsuspend
        result = service.users().update(
            userKey=primary_email,
            body={"suspended": False}
        ).execute()
        
        # Log the change
        log_system_change(
            current_user.id,
            "unsuspend_user",
            {
                "primary_email": primary_email,
                "source": "discrepancy_page"
            }
        )
        
        return jsonify({
            "status": "ok",
            "message": f"User {primary_email} has been unsuspended successfully"
        })
        
    except Exception as e:
        current_app.logger.error(f"Error unsuspending user {primary_email}: {e}", exc_info=True)
        return jsonify({"status": "error", "message": f"Error: {str(e)}"}), 500

@admin_bp.route("/discrepancy/toggle_reserved", methods=["POST"])
@login_required
@require_superadmin
def toggle_reserved_account():
    """
    Allow super-admin to mark/unmark a workspace account as reserved.
    """
    from flask_login import current_user
    from utils.admin_logging import log_system_change
    
    db = get_db()
    # Sanitize inputs
    from utils.sanitize import sanitize_email, sanitize_string
    primary_email = sanitize_email(request.form.get("primary_email"))
    action = sanitize_string(request.form.get("action", ""), max_length=10)  # "mark" or "unmark"
    
    if not primary_email or not action:
        return jsonify({"status": "error", "message": "Missing required fields"}), 400
    
    # Validate action is one of allowed values
    if action not in ["mark", "unmark"]:
        return jsonify({"status": "error", "message": "Invalid action"}), 400
    
    try:
        if action == "mark":
            # Mark as reserved
            result = db.reserved_accounts.update_one(
                {"primary_email": primary_email.lower()},
                {
                    "$set": {
                        "primary_email": primary_email.lower(),
                        "marked_at": datetime.utcnow(),
                        "marked_by": current_user.id
                    }
                },
                upsert=True
            )
            
            log_system_change(
                current_user.id,
                "mark_reserved_account",
                {
                    "primary_email": primary_email,
                    "action": "marked",
                    "source": "discrepancy_page"
                }
            )
            
            return jsonify({
                "status": "ok",
                "message": f"{primary_email} marked as reserved account",
                "is_reserved": True
            })
            
        elif action == "unmark":
            # Unmark (remove from reserved)
            result = db.reserved_accounts.delete_one({"primary_email": primary_email.lower()})
            
            log_system_change(
                current_user.id,
                "unmark_reserved_account",
                {
                    "primary_email": primary_email,
                    "action": "unmarked",
                    "source": "discrepancy_page"
                }
            )
            
            return jsonify({
                "status": "ok",
                "message": f"{primary_email} unmarked as reserved account",
                "is_reserved": False
            })
        else:
            return jsonify({"status": "error", "message": "Invalid action"}), 400
            
    except Exception as e:
        current_app.logger.error(f"Error toggling reserved status for {primary_email}: {e}", exc_info=True)
        return jsonify({"status": "error", "message": f"Error: {str(e)}"}), 500