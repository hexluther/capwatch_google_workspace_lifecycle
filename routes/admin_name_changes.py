"""
Admin Routes for Name Change Management

Displays history of automatic name change fixes for never-logged-in users.
"""

from flask import Blueprint, render_template, request
from flask_login import login_required
from datetime import datetime
from utils.permissions import require_admin_or_helper, require_full_admin
from utils.db import get_db

admin_name_changes_bp = Blueprint("admin_name_changes", __name__, url_prefix="/admin/name_changes")


def _normalize_name_change_row(change, source):
    """
    Normalize Mongo name-change documents into the shape expected by
    admin_name_changes.html (legacy name_change_log field names).
    """
    if source == "name_changes":
        # Sync-time detector (utils/name_change_detector.py)
        alias = change.get("alias_created") or change.get("new_alias")
        processed = bool(change.get("processed", False))
        success = bool(change.get("success", False))
        if processed and success and alias:
            action = "manual_alias_created"
            reason = change.get("reason") or "Name change processed; alias created"
            performed_by = change.get("performed_by") or "automated_system"
            requires_manual = False
        elif processed and success:
            action = "automatic_name_change_fix"
            reason = change.get("reason") or "Name change auto-processed for never-logged-in account"
            performed_by = change.get("performed_by") or "automated_system"
            requires_manual = False
        else:
            action = change.get("action") or "detection_logged_in_user"
            reason = change.get("reason") or "Name change detected"
            performed_by = change.get("performed_by") or "automated_system"
            requires_manual = bool(change.get("requires_manual_action", not processed))

        details = change.get("details") or {}
        if alias and "alias_created" not in details:
            details = {**details, "alias_created": True}

        return {
            "capid": change.get("CAPID") or change.get("capid"),
            "timestamp": change.get("detected_at") or change.get("timestamp"),
            "old_first_name": change.get("old_first_name", "") or "",
            "old_last_name": change.get("old_last_name", "") or "",
            "new_first_name": change.get("new_first_name", "") or "",
            "new_last_name": change.get("new_last_name", "") or "",
            "old_email": change.get("primary_email") or change.get("old_email") or "",
            "new_alias": alias,
            "expected_new_username": change.get("expected_new_username"),
            "expected_new_alias": change.get("expected_new_alias"),
            "action": action or "",
            "performed_by": performed_by,
            "reason": reason,
            "requires_manual_action": requires_manual,
            "details": details or None,
            "system": "automated",
        }

    # name_change_log (utils/name_change_detection.py + manual alias completions)
    action = change.get("action") or ""
    return {
        "capid": change.get("capid") or change.get("CAPID"),
        "timestamp": change.get("timestamp") or change.get("detected_at"),
        "old_first_name": change.get("old_first_name", "") or "",
        "old_last_name": change.get("old_last_name")
            or change.get("old_last_name_from_email", "")
            or "",
        "new_first_name": change.get("new_first_name", "") or "",
        "new_last_name": change.get("new_last_name", "") or "",
        "old_email": change.get("old_email") or change.get("primary_email") or "",
        "new_alias": change.get("new_alias") or change.get("alias_created"),
        "expected_new_username": change.get("expected_new_username"),
        "expected_new_alias": change.get("expected_new_alias"),
        "action": action,
        "performed_by": change.get("performed_by") or "system",
        "reason": change.get("reason") or "",
        "requires_manual_action": bool(change.get("requires_manual_action", False)),
        "details": change.get("details"),
        "system": "name_change_log",
    }


@admin_name_changes_bp.route("/", methods=["GET"])
@login_required
@require_admin_or_helper
def list_name_changes():
    """
    Display history of name changes and alias creation (both automatic and manual).
    Shows entries from both name_changes (new system) and name_change_log (legacy) collections.
    """
    db = get_db()

    # Get sort parameters
    sort_by = request.args.get("sort_by", "detected_at")
    order = request.args.get("order", "desc")
    sort_dir = -1 if order == "desc" else 1

    # Fetch name changes from new automated system
    name_changes_new = list(db.name_changes.find().sort("detected_at", sort_dir))

    # Fetch name changes from legacy / detection log
    name_changes_legacy = list(db.name_change_log.find().sort("timestamp", sort_dir))

    all_changes = []
    for change in name_changes_new:
        all_changes.append(_normalize_name_change_row(change, "name_changes"))
    for change in name_changes_legacy:
        all_changes.append(_normalize_name_change_row(change, "name_change_log"))

    # Sort combined list (datetime.min for missing timestamps)
    all_changes.sort(
        key=lambda x: x.get("timestamp") or datetime.min,
        reverse=(order == "desc"),
    )

    next_order = "asc" if order == "desc" else "desc"

    from flask_login import current_user
    if hasattr(current_user, "role"):
        user_role = current_user.role.upper()
    else:
        user_role = "ADMIN"

    from utils.env_config import get_workspace_domain
    return render_template(
        "admin_name_changes.html",
        name_changes=all_changes,
        sort_by=sort_by,
        order=order,
        next_order=next_order,
        count=len(all_changes),
        user_role=user_role,
        workspace_domain=get_workspace_domain(),
    )

@admin_name_changes_bp.route("/create_alias/<capid>", methods=["POST"])
@login_required
@require_full_admin
def create_alias_for_logged_in_user(capid):
    """
    Handle manual alias creation for a logged-in user with a name change.
    
    Args:
        capid: The CAPID of the user
    """
    from flask import flash, redirect, url_for, current_app
    from flask_login import current_user
    from utils.google_workspace import create_alias_for_name_change
    from utils.capwatch import load_capwatch_data
    from utils.admin_logging import log_activity
    import os
    
    db = get_db()
    
    # Get the detection log entry
    detection_log = db.name_change_log.find_one({
        "capid": str(capid),
        "action": "detection_logged_in_user",
        "requires_manual_action": True
    })
    
    if not detection_log:
        flash(f"No pending name change found for CAPID {capid}", "danger")
        return redirect(url_for("admin_name_changes.list_name_changes"))
    
    old_email = detection_log.get("old_email")
    new_last_name = detection_log.get("new_last_name")
    
    # Get user's nickname from pending_members or match_results
    pending = db.pending_members.find_one({"CAPID": str(capid)})
    nickname = pending.get("Nickname", "") if pending else None
    rank = pending.get("Rank", "") if pending else None
    
    # If not in pending_members, try to get from CAPWATCH
    if not rank:
        capwatch_dir = os.getenv("CAPWATCH_DIR")
        members, _ = load_capwatch_data(capwatch_dir)
        member = next((m for m in members if str(m.get("CAPID")) == str(capid)), None)
        if member:
            rank = member.get("Rank", "")
            new_last_name = member.get("NameLast", new_last_name)  # Ensure we have latest
    
    # Create alias and update names
    result = create_alias_for_name_change(
        primary_email=old_email,
        new_last_name=new_last_name,
        nickname=nickname,
        rank=rank
    )
    
    if result.get("success"):
        new_alias = result.get("new_alias")
        
        # Update the detection log to mark as completed
        db.name_change_log.update_one(
            {"_id": detection_log["_id"]},
            {"$set": {
                "action": "manual_alias_created",
                "requires_manual_action": False,
                "completed_at": datetime.utcnow(),
                "completed_by": current_user.id,
                "new_alias": new_alias,
                "details": result
            }}
        )
        
        # Log to activity log
        log_activity(
            admin_email=current_user.id,
            activity_type="name_change_alias_created",
            description=f"Created alias {new_alias} for CAPID {capid} (name change: {old_email} → {new_alias})",
            details={
                "capid": capid,
                "old_email": old_email,
                "new_alias": new_alias,
                "new_last_name": new_last_name
            }
        )
        
        # Send email notification to the member
        try:
            from utils.template_store import get_template
            from utils.email_sender import send_email
            from utils.template_render import render_stored_email
            
            email_template = get_template('name_change_alias_created')
            if email_template:
                # Get the updated user data from Google Workspace
                from utils.google_workspace import get_directory_service
                service = get_directory_service()
                updated_user = service.users().get(userKey=old_email, projection='full').execute()
                updated_given_name = updated_user.get('name', {}).get('givenName', '')
                updated_family_name = updated_user.get('name', {}).get('familyName', '')
                
                # Extract display name (remove rank prefix if present)
                display_first = updated_given_name
                if rank:
                    display_first = updated_given_name.replace(f"{rank} ", "").strip()
                
                # Prepare template variables
                template_vars = {
                    'rank': rank or '',
                    'first_name': display_first,
                    'last_name': updated_family_name,
                    'old_first_name': detection_log.get('old_first_name', ''),
                    'old_last_name': detection_log.get('old_last_name', ''),
                    'new_first_name': display_first,
                    'new_last_name': updated_family_name,
                    'old_email': old_email,
                    'new_alias': new_alias,
                    'given_name': updated_given_name,
                    'alias_created_datetime': datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')
                }
                
                # Render subject and body
                subject = render_stored_email(email_template['subject'], **template_vars)
                body = render_stored_email(email_template['body'], **template_vars)
                
                # Send to both old and new email addresses (they're the same account)
                send_email(
                    to_email=old_email,
                    subject=subject,
                    body=body
                )
                current_app.logger.info(f"[AdminNameChanges] Sent name change notification to {old_email}")
            else:
                current_app.logger.warning(f"[AdminNameChanges] Email template 'name_change_alias_created' not found, skipping notification")
        except Exception as email_error:
            current_app.logger.error(f"[AdminNameChanges] Failed to send name change notification: {email_error}")
            # Don't fail the entire operation if email fails
        
        flash(f"✓ Successfully created alias {new_alias} for CAPID {capid} and sent notification email", "success")
        current_app.logger.info(f"[AdminNameChanges] Alias created: {new_alias} for CAPID {capid} by {current_user.id}")
    else:
        error = result.get("error", "Unknown error")
        flash(f"✗ Failed to create alias for CAPID {capid}: {error}", "danger")
        current_app.logger.error(f"[AdminNameChanges] Failed to create alias for CAPID {capid}: {error}")
    
    return redirect(url_for("admin_name_changes.list_name_changes"))

