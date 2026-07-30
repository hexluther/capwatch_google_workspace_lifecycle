from flask import Blueprint, render_template, abort, redirect, url_for, current_app
from utils.tokens import claim_token
from utils.storage import get_credentials_for_capid
from utils.env_config import get_workspace_domain, get_it_support_email

credentials_token_bp = Blueprint("credentials_token", __name__)

@credentials_token_bp.route("/credentials/<token>")
def credentials_token(token):
    # Same purpose used when minting provision / credentials links
    payload = claim_token(token, purpose="PROVISION")
    if not payload:
        return redirect(url_for("user.expired_token"))

    capid = payload.get("CAPID") or payload.get("capid")
    creds = get_credentials_for_capid(capid)
    if not creds:
        return abort(404, "Credentials not found")

    # Clear stored password after it has been shown once
    current_app.mongo.db.pending_members.update_one(
        {"CAPID": capid},
        {"$unset": {"workspace_password": ""}},
    )
    workspace_domain = (
        current_app.config.get("GOOGLE_WORKSPACE_DOMAIN")
        or get_workspace_domain()
    )
    try:
        it_support_email = current_app.config.get("IT_SUPPORT_EMAIL") or get_it_support_email()
    except RuntimeError:
        it_support_email = ""
    return render_template(
        "credentials.html",
        workspace_domain=workspace_domain,
        it_support_email=it_support_email,
        **creds,
    )
