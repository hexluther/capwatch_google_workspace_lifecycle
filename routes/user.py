# routes/user.py

from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app
from datetime import datetime

from utils.db import get_db
from utils.tokens import validate_token, mark_token_used
from utils.template_store import get_template

user_bp = Blueprint("user", __name__)

@user_bp.route("/expired")
def expired_token():
    """
    Universal expired token page - shows when any token has expired.
    """
    # Get the expired token template from the template store
    template_data = get_template('expired_token')
    if not template_data:
        # Fallback if template not found
        return render_template("expired_token.html")
    
    # Render with contact email from env/config.
    from flask import Response
    from utils.template_render import render_stored_template
    html = render_stored_template(
        template_data['body'],
        it_support_email=current_app.config["IT_SUPPORT_EMAIL"]
    )
    return Response(html, mimetype='text/html')

def render_tos_template(template_content):
    """Render TOS template with form field placeholders"""
    # Define the actual form field HTML
    nickname_entry = '''<label><strong>Nickname/Preferred First Name (OPTIONAL - KEEP BLANK UNLESS YOU HAVE A SPECIFIC NICKNAME):</strong></label><br>
        <div style="background-color: #fff3cd; border: 2px solid #ffc107; border-radius: 4px; padding: 12px; margin: 8px 0;">
            <strong style="color: #856404;">⚠️ IMPORTANT:</strong>
            <ul style="margin: 8px 0; padding-left: 20px; color: #856404;">
                <li><strong>LEAVE THIS FIELD BLANK</strong> unless you are specifically known by a nickname that is different from your legal first name.</li>
                <li>This field is <strong>NOT</strong> for your full name, middle name, or any part of your legal name.</li>
                <li>This field is <strong>ONLY</strong> for nicknames (e.g., if your legal name is "Robert" but everyone calls you "Bob").</li>
                <li>If you leave it blank, your legal first name from CAPWATCH will be used (which is correct for most people).</li>
            </ul>
        </div>
        <small style="color: #666;">If provided, this will replace your legal first name in your Google Workspace account display name. Your email address will still use your legal first name.</small><br>
        <input type="text" name="nickname" id="nickname" maxlength="20" placeholder="Leave blank unless you have a nickname (e.g., Bob for Robert)"><br><br>'''
    
    initials_signature_entry = '''<label>Enter your initials to acknowledge:</label><br>
        <input type="text" name="initials" maxlength="5" required><br><br>'''
    
    full_name_signature_entry = '''<label>Enter your full name as signature:</label><br>
        <input type="text" name="signature" required><br><br>'''
    
    submit_button = '''<button type="submit">Agree & Continue</button>'''
    
    # Replace placeholders with actual form fields
    content = template_content.replace('__NICKNAME_ENTRY__', nickname_entry)
    content = content.replace('__INITIALS_SIGNATURE_ENTRY__', initials_signature_entry) 
    content = content.replace('__FULL_NAME_SIGNATURE_ENTRY__', full_name_signature_entry)
    content = content.replace('__SUBMIT_BUTTON__', submit_button)
    
    return content

@user_bp.route("/tos", methods=["GET", "POST"])
def accept_tos():
    token = request.args.get("token")
    from utils.tokens import validate_token

    # Accept either senior TOS or cadet TOS token
    token_data = validate_token(token, purpose="TOS") or validate_token(token, purpose="cadet_tos")
    if not token_data:
        return redirect(url_for("user.expired_token"))

    is_cadet_tos = token_data.get("purpose") == "cadet_tos"
    capid = token_data.get("CAPID")
    
    # CRITICAL: Check if user already has a workspace account - prevent TOS acceptance
    db = get_db()
    try:
        from utils.google_workspace import get_workspace_users
        workspace_users = get_workspace_users()
        for ws_user in workspace_users:
            ws_capid = (
                ws_user.get("customSchemas", {})
                .get("CAP", {})
                .get("CAPID")
            )
            if ws_capid and str(ws_capid) == str(capid):
                workspace_email = ws_user.get("primaryEmail", "")
                # User already has workspace account - show error message
                return render_template(
                    "tos_form.html", 
                    error=f"You already have a workspace account ({workspace_email}). If you need to access your account, please contact IT support."
                )
    except Exception as e:
        # If workspace check fails, log but continue (better to allow TOS than block if check fails)
        from utils.debug_logger import get_debug_logger
        debug_logger = get_debug_logger()
        debug_logger.warning(f"Error checking workspace for CAPID {capid} during TOS acceptance: {e}")
    
    if request.method == "GET":
        from utils.template_store import get_template
        from utils.template_render import render_stored_template
        import html as html_lib
        member_data = db.pending_members.find_one({"CAPID": capid}) or {}
        template_context = {
            'capid': capid,
            'rank': member_data.get('Rank', ''),
            'first_name': member_data.get('NameFirst', ''),
            'last_name': member_data.get('NameLast', '')
        }
        if is_cadet_tos:
            tos_template = get_template('cadet_tos_template')
            if not tos_template:
                return render_template("tos_form.html", error="Cadet TOS template not found")
            # Inject selected_domain from the cadet's pending_members record
            from utils.env_config import get_workspace_domain
            template_context['selected_domain'] = member_data.get('selected_domain') or get_workspace_domain()
            tos_content = render_stored_template(tos_template['body'], **template_context)
            # Cadet form posts back to same path+token only (no raw query string)
            action_url = html_lib.escape(
                url_for("user.accept_tos", token=token, _external=False),
                quote=True,
            )
            tos_content = tos_content.replace(
                '<form method="POST">',
                f'<form method="POST" action="{action_url}">',
            )
            return render_template("tos_form.html", tos_content=tos_content, token=token)
        tos_template = get_template('tos_template')
        if not tos_template:
            return render_template("tos_form.html", error="TOS template not found")
        tos_content = render_tos_template(
            render_stored_template(tos_template['body'], **template_context)
        )
        return render_template("tos_form.html", tos_content=tos_content, token=token)

    # POST: user submitted the form
    from utils.sanitize import sanitize_text_input
    from utils.nickname_validation import validate_and_clean_nickname

    form = request.form
    initials  = sanitize_text_input(form.get("initials", ""), max_length=5)
    signature = sanitize_text_input(form.get("signature", ""), max_length=100)
    nickname_raw  = form.get("nickname", "").strip()

    record = validate_token(token, purpose="TOS") or validate_token(token, purpose="cadet_tos")
    if not record:
        return redirect(url_for("user.expired_token"))
    is_cadet_tos = record.get("purpose") == "cadet_tos"
    capid = record["CAPID"]
    db = get_db()
    member_data = db.pending_members.find_one({"CAPID": capid}) or {}

    if is_cadet_tos:
        # Cadet: no nickname; record acceptance and optionally promote to TOS_ACCEPTED if parent already consented
        mark_token_used(token)
        now = datetime.utcnow()
        doc = db.pending_members.find_one({"CAPID": capid}) or {}
        fields = {"cadet_tos_accepted_at": now}
        if doc.get("parent_consent_received_at"):
            # Both steps complete - mark ready for provisioning
            fields["status"] = "TOS_ACCEPTED"
            fields["automated_provisioning"] = True
        db.pending_members.update_one({"CAPID": capid}, {"$set": fields})
        return render_template("tos_accepted.html", user=member_data)
    # Senior: validate nickname
    legal_first_name = member_data.get("NameFirst", "")
    is_valid, nickname_cleaned, nickname_error = validate_and_clean_nickname(nickname_raw, legal_first_name)
    if not is_valid:
        # Nickname validation failed - show error and re-render form
        from utils.template_store import get_template
        tos_template = get_template('tos_template')
        
        if tos_template:
            template_context = {
                'capid': capid,
                'rank': member_data.get('Rank', ''),
                'first_name': legal_first_name,
                'last_name': member_data.get('NameLast', '')
            }
            
            from utils.template_render import render_stored_template
            tos_content = render_tos_template(
                render_stored_template(tos_template['body'], **template_context)
            )
            
            return render_template(
                "tos_form.html", 
                tos_content=tos_content, 
                token=token,
                error=f"Nickname Error: {nickname_error}"
            )
        else:
            return render_template(
                "tos_form.html",
                token=token,
                error=f"Nickname Error: {nickname_error}"
            )
    
    # Use cleaned nickname (None if empty, capitalized if provided)
    nickname = nickname_cleaned
    
    # CRITICAL: Check if user already has a workspace account - prevent TOS acceptance
    try:
        from utils.google_workspace import get_workspace_users
        workspace_users = get_workspace_users()
        for ws_user in workspace_users:
            ws_capid = (
                ws_user.get("customSchemas", {})
                .get("CAP", {})
                .get("CAPID")
            )
            if ws_capid and str(ws_capid) == str(capid):
                workspace_email = ws_user.get("primaryEmail", "")
                # User already has workspace account - reject TOS acceptance
                from utils.debug_logger import get_debug_logger
                debug_logger = get_debug_logger()
                debug_logger.warning(f"TOS acceptance blocked for CAPID {capid} - user already has workspace account: {workspace_email}")
                return render_template(
                    "tos_form.html", 
                    error=f"You already have a workspace account ({workspace_email}). If you need to access your account, please contact IT support.",
                    token=token
                )
    except Exception as e:
        # If workspace check fails, log but continue (better to allow TOS than block if check fails)
        from utils.debug_logger import get_debug_logger
        debug_logger = get_debug_logger()
        debug_logger.warning(f"Error checking workspace for CAPID {capid} during TOS POST: {e}")

    # Mark as accepted in Mongo
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_success, log_database_operation
    
    debug_logger = get_debug_logger()
    
    debug_logger.info(f"=== TOS ACCEPTANCE FOR CAPID {capid} ===")
    debug_logger.info(f"User data: initials={initials}, signature={signature}, nickname={nickname}")
    
    update_data = {
        "status":           "TOS_ACCEPTED",
        "tos_accepted_at":  datetime.utcnow(),
        "tos_initials":     initials,
        "tos_signature":    signature
    }
    if nickname:
        update_data["Nickname"] = nickname
        
    log_provisioning_step("Updating status to TOS_ACCEPTED", capid=capid, nickname=nickname)
    
    # Use atomic update to prevent race conditions - only update if status allows it
    # Don't overwrite if already TOS_ACCEPTED or in progress
    # Also exclude PROVISIONED_NO_LOGIN (users who already have accounts)
    result = db.pending_members.update_one(
        {
            "CAPID": capid,
            "status": {"$nin": ["TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]}
        },
        {"$set": update_data}
    )
    
    # If update didn't match, check if user already accepted
    if result.matched_count == 0:
        existing_user = db.pending_members.find_one({"CAPID": capid})
        if existing_user and existing_user.get("status") == "TOS_ACCEPTED":
            debug_logger.info(f"CAPID {capid} already has TOS_ACCEPTED status - skipping update")
            # Still mark token as used
            mark_token_used(token)
            # Still send confirmation email if they haven't received it
            creds = existing_user
        else:
            debug_logger.warning(f"CAPID {capid} status update failed - current status: {existing_user.get('status') if existing_user else 'NOT FOUND'}")
            creds = existing_user or {}
    else:
        # Update was successful - fetch the updated record
        creds = db.pending_members.find_one({"CAPID": capid}) or {}
    
    log_database_operation(
        "update_one", "pending_members",
        query={"CAPID": capid},
        update={"$set": update_data},
        result=f"matched={result.matched_count}, modified={result.modified_count}"
    )
    
    log_provisioning_success("TOS accepted", capid, nickname=nickname)
    debug_logger.info(f"TOS acceptance completed for CAPID {capid}")

    # Mark token used (if not already done above)
    if result.matched_count > 0:
        mark_token_used(token)

    # Send TOS acceptance confirmation email
    try:
        from utils.mail import send_tos_accepted_notice
        from data.sync import _build_email_lookup
        
        # Get contact email
        contact_email = creds.get("contact_email") or creds.get("Email") or record.get("email", "")
        if not contact_email:
            # Fallback to CAPWATCH email lookup
            email_lookup = _build_email_lookup()
            candidates = email_lookup.get(capid, [])
            contact_email = candidates[0] if candidates else None
        
        if contact_email:
            first_name = creds.get("NameFirst", "") or record.get("NameFirst", "")
            last_name = creds.get("NameLast", "") or record.get("NameLast", "")
            rank = creds.get("Rank", "") or record.get("Rank", "")
            
            send_tos_accepted_notice(
                capid=capid,
                first_name=first_name,
                last_name=last_name,
                rank=rank,
                contact_email=contact_email
            )
            debug_logger.info(f"Sent TOS acceptance confirmation email to {contact_email} for CAPID {capid}")
        else:
            debug_logger.warning(f"No contact email found for CAPID {capid} - skipping TOS acceptance email")
    except Exception as email_error:
        debug_logger.error(f"Error sending TOS acceptance email for CAPID {capid}: {email_error}")
        # Don't fail the TOS acceptance if email fails
    
    # Get member details for admin notice
    member_data = creds  # Use database record instead of token

    # Pull values with fallbacks to the original token record where needed
    provisioned_email    = creds.get("workspace_email") or creds.get("Email") or record.get("email", "")
    members_unit         = creds.get("Unit") or record.get("unit", "")
    # provisioned_at may be a datetime or missing
    prov_dt = creds.get("provisioned_at")
    if isinstance(prov_dt, datetime):
        provisioned_datetime = prov_dt.isoformat()
    else:
        provisioned_datetime = ""
    from utils.secrets_crypto import decrypt_secret
    temp_password        = decrypt_secret(
        creds.get("workspace_password") or creds.get("Password") or record.get("password", "") or ""
    )

    # Note: Admin notice will be sent during actual provisioning, not TOS acceptance

    # Finally, show the thank-you page
    return render_template("tos_accepted.html", user=record)


@user_bp.route("/provision", methods=["GET"])
def provision():
    """
    Handle member access to provisioned credentials using a PROVISION token.
    """
    token = request.args.get("token")
    if not token:
        flash("No token provided.", "danger")
        return redirect(url_for("user.provision"))

    # Validate the token
    record = validate_token(token, purpose="PROVISION")
    if not record:
        return redirect(url_for("user.expired_token"))

    capid = record["CAPID"]
    db = get_db()
    user = db.pending_members.find_one({"CAPID": capid}, {"_id": 0}) or {}

    if not user.get("Email") or not user.get("Password"):
        flash("Credentials not found or not provisioned.", "danger")
        return redirect(url_for("user.provision"))

    # Mark token used (optional, depending on reuse policy)
    mark_token_used(token)

    return render_template("provisioned_credentials.html", user=user)


@user_bp.route("/parent_consent/<token>", methods=["GET", "POST"])
def parent_consent(token):
    """
    Parent/guardian consent for cadet account. First parent to complete invalidates other parent links.
    """
    from utils.tokens import validate_token, mark_parent_consent_used_and_siblings
    record = validate_token(token, purpose="parent_consent")
    if not record:
        return redirect(url_for("user.expired_token"))
    capid = record.get("CAPID")
    db = get_db()
    doc = db.pending_members.find_one({"CAPID": capid, "is_cadet": True})
    if not doc:
        return render_template("parent_consent.html", error="Cadet record not found.", token=token)
    cadet_name = f"{doc.get('NameFirst', '')} {doc.get('NameLast', '')}".strip()

    if request.method == "GET":
        from utils.template_store import get_template as get_stored_template
        from utils.template_render import render_stored_template
        from flask import make_response
        import html as html_lib
        stored = get_stored_template("parent_consent_form")
        error_msg = request.args.get("error") or ""
        if stored and stored.get("body", "").strip().startswith("<!DOCTYPE html>"):
            html = render_stored_template(
                stored["body"],
                cadet_name=cadet_name,
                error=error_msg,
            )
            # Inject the real POST action so the stored template doesn't need url_for
            action_url = html_lib.escape(
                url_for("user.parent_consent", token=token),
                quote=True,
            )
            html = html.replace('<form method="POST">', f'<form method="POST" action="{action_url}">', 1)
            resp = make_response(html)
            return resp
        # Fallback to static template if store entry is missing or malformed
        return render_template(
            "parent_consent.html",
            token=token,
            cadet_name=cadet_name,
            error=error_msg,
        )

    # POST: record consent
    mark_parent_consent_used_and_siblings(token)
    now = datetime.utcnow()
    fields = {"parent_consent_received_at": now}
    if doc.get("cadet_tos_accepted_at"):
        # Both steps complete - mark ready for provisioning
        fields["status"] = "TOS_ACCEPTED"
        fields["automated_provisioning"] = True
    db.pending_members.update_one({"CAPID": capid, "is_cadet": True}, {"$set": fields})
    return render_template("parent_consent_thankyou.html", cadet_name=cadet_name)
