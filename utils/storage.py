# utils/storage.py
# MongoDB-based storage for CAPWATCH Google Workspace

from datetime import datetime


def record_tos_acceptance(capid, initials, signature):
    """Record TOS acceptance in MongoDB"""
    from flask import current_app
    db = current_app.mongo.db
    db.pending_members.update_one(
        {"CAPID": capid},
        {"$set": {
            "tos_initials": initials,
            "tos_signature": signature,
            "tos_accepted_at": datetime.utcnow(),
            "status": "TOS_ACCEPTED"
        }}
    )


def get_accepted_tos_capids():
    """Get CAPIDs that have accepted TOS from MongoDB"""
    from flask import current_app
    db = current_app.mongo.db
    users = db.pending_members.find(
        {"tos_accepted_at": {"$exists": True}},
        {"CAPID": 1}
    )
    return [user["CAPID"] for user in users]


def save_credentials(capid, email, password):
    """Save credentials to MongoDB (legacy function for compatibility)"""
    from flask import current_app
    from utils.secrets_crypto import encrypt_secret
    db = current_app.mongo.db
    db.pending_members.update_one(
        {"CAPID": capid},
        {"$set": {
            "workspace_email": email,
            "workspace_password": encrypt_secret(password),
            "workspace_created_at": datetime.utcnow()
        }}
    )


def get_credentials_for_capid(capid):
    """Get credentials from MongoDB (legacy function for compatibility)"""
    from flask import current_app
    from utils.secrets_crypto import decrypt_secret
    db = current_app.mongo.db
    user = db.pending_members.find_one(
        {"CAPID": capid, "workspace_email": {"$exists": True}},
        {"workspace_email": 1, "workspace_password": 1, "workspace_created_at": 1}
    )
    if user:
        return {
            "email": user.get("workspace_email"),
            "password": decrypt_secret(user.get("workspace_password", "")),
            "created": user.get("workspace_created_at", datetime.utcnow()).isoformat()
        }
    return None
