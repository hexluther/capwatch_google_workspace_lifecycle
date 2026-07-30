# data/confirm_accounts.py

from datetime import datetime
from utils.db import get_db

def confirm_selected_accounts(capids_to_confirm):
    """
    Marks each CAPID in pending_members as confirmed in MongoDB.
    Returns a tuple: (new_confirmed_count, already_confirmed_count).
    """
    db = get_db()
    new_confirmed = 0
    already_exists = 0

    for capid in capids_to_confirm:
        # Only update if not already confirmed
        result = db.pending_members.update_one(
            {"CAPID": capid, "confirmed": {"$ne": True}},
            {"$set": {"confirmed": True, "confirmed_at": datetime.utcnow()}}
        )
        if result.modified_count:
            new_confirmed += 1
        else:
            already_exists += 1

    return new_confirmed, already_exists
