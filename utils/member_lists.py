# utils/member_lists.py
# Ignored CAPIDs, nickname overrides, and reserved emails live in MongoDB.

import csv
import os
import re
from datetime import datetime

from utils.db import get_db

IGNORED_COL = "ignored_capids"
NICKNAME_COL = "member_nicknames"
RESERVED_EMAIL_COL = "reserved_match_emails"


def _app_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ensure_member_list_indexes():
    db = get_db()
    db[IGNORED_COL].create_index("capid", unique=True)
    db[NICKNAME_COL].create_index("capid", unique=True)
    db[RESERVED_EMAIL_COL].create_index("email", unique=True)


def migrate_member_lists_from_csv():
    """
    One-time import from legacy CSV files in the app root.
    Skips a file when its collection already has documents.
    """
    root = _app_root()
    db = get_db()

    ignore_path = os.path.join(root, "capid_ignore.csv")
    if db[IGNORED_COL].estimated_document_count() == 0 and os.path.exists(ignore_path):
        rows = []
        with open(ignore_path, encoding="utf-8") as f:
            for row_num, row in enumerate(csv.reader(f), 1):
                if not row or not row[0].strip():
                    continue
                capid = row[0].strip()
                if capid.startswith("#") or not capid.isdigit():
                    continue
                rows.append({
                    "capid": capid,
                    "source": "csv_import",
                    "imported_at": datetime.utcnow(),
                })
        if rows:
            db[IGNORED_COL].insert_many(rows, ordered=False)
            print(f"[member_lists] Imported {len(rows)} ignored CAPIDs from capid_ignore.csv")

    nick_path = os.path.join(root, "no_namechange.csv")
    if db[NICKNAME_COL].estimated_document_count() == 0 and os.path.exists(nick_path):
        rows = []
        for row in _read_csv_dict(nick_path):
            capid = (row.get("CAPID") or "").strip()
            nick = (row.get("NickName") or "").strip()
            if capid and nick:
                rows.append({
                    "capid": capid,
                    "nickname": nick,
                    "source": "csv_import",
                    "imported_at": datetime.utcnow(),
                })
        if rows:
            db[NICKNAME_COL].insert_many(rows, ordered=False)
            print(f"[member_lists] Imported {len(rows)} nickname overrides from no_namechange.csv")

    reserved_path = os.path.join(root, "reserved_names.csv")
    if db[RESERVED_EMAIL_COL].estimated_document_count() == 0 and os.path.exists(reserved_path):
        rows = []
        for row in _read_csv_dict(reserved_path):
            email = (row.get("reserved_email_address") or "").strip().lower()
            if email:
                rows.append({
                    "email": email,
                    "source": "csv_import",
                    "imported_at": datetime.utcnow(),
                })
        if rows:
            db[RESERVED_EMAIL_COL].insert_many(rows, ordered=False)
            print(f"[member_lists] Imported {len(rows)} reserved emails from reserved_names.csv")


def _read_csv_dict(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f, quotechar='"'))


def get_ignored_capids():
    db = get_db()
    return {doc["capid"] for doc in db[IGNORED_COL].find({}, {"capid": 1})}


def get_nickname_map():
    db = get_db()
    return {
        doc["capid"]: doc["nickname"]
        for doc in db[NICKNAME_COL].find({}, {"_id": 0, "capid": 1, "nickname": 1})
    }


def get_reserved_match_emails():
    db = get_db()
    return {doc["email"] for doc in db[RESERVED_EMAIL_COL].find({}, {"email": 1})}


def load_app_csv_files():
    """Return (nickname_map, reserved_emails) for callers that used the old CSV loader."""
    return get_nickname_map(), get_reserved_match_emails()


def list_ignored_capids_docs():
    db = get_db()
    return list(
        db[IGNORED_COL].find(
            {},
            {"_id": 1, "capid": 1, "note": 1, "source": 1, "imported_at": 1, "updated_at": 1},
        ).sort("capid", 1)
    )


def list_nickname_docs():
    db = get_db()
    return list(
        db[NICKNAME_COL].find(
            {},
            {"_id": 1, "capid": 1, "nickname": 1, "source": 1, "imported_at": 1, "updated_at": 1},
        ).sort("capid", 1)
    )


def list_reserved_email_docs():
    db = get_db()
    return list(
        db[RESERVED_EMAIL_COL].find(
            {},
            {"_id": 1, "email": 1, "note": 1, "source": 1, "imported_at": 1, "updated_at": 1},
        ).sort("email", 1)
    )


def _valid_capid(capid):
    capid = (capid or "").strip()
    return capid if capid.isdigit() else None


def _valid_nickname(nickname):
    nickname = (nickname or "").strip()
    if not nickname or len(nickname) > 20:
        return None
    if not re.match(r"^[A-Za-z][A-Za-z\s\-']*$", nickname):
        return None
    return nickname


def _valid_reserved_email(email):
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        return None
    if not re.match(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$", email):
        return None
    return email


def add_ignored_capid(capid, note=None, added_by=None):
    capid = _valid_capid(capid)
    if not capid:
        return False, "CAPID must be numeric"
    db = get_db()
    now = datetime.utcnow()
    doc = {
        "capid": capid,
        "source": "admin_ui",
        "imported_at": now,
        "updated_at": now,
    }
    if note:
        doc["note"] = note.strip()[:200]
    if added_by:
        doc["updated_by"] = added_by
    try:
        db[IGNORED_COL].insert_one(doc)
        return True, None
    except Exception as exc:
        if "duplicate" in str(exc).lower() or getattr(exc, "code", None) == 11000:
            return False, "CAPID already on ignore list"
        return False, str(exc)


def remove_ignored_capid(capid):
    capid = _valid_capid(capid)
    if not capid:
        return False, "Invalid CAPID"
    db = get_db()
    result = db[IGNORED_COL].delete_one({"capid": capid})
    if result.deleted_count == 0:
        return False, "CAPID not found"
    return True, None


def upsert_member_nickname(capid, nickname, updated_by=None):
    capid = _valid_capid(capid)
    nickname = _valid_nickname(nickname)
    if not capid:
        return False, "CAPID must be numeric"
    if not nickname:
        return False, "Nickname must be 1-20 letters (spaces, hyphens, apostrophes allowed)"
    db = get_db()
    now = datetime.utcnow()
    update = {
        "$set": {
            "capid": capid,
            "nickname": nickname,
            "source": "admin_ui",
            "updated_at": now,
        },
        "$setOnInsert": {"imported_at": now},
    }
    if updated_by:
        update["$set"]["updated_by"] = updated_by
    db[NICKNAME_COL].update_one({"capid": capid}, update, upsert=True)
    return True, None


def remove_member_nickname(capid):
    capid = _valid_capid(capid)
    if not capid:
        return False, "Invalid CAPID"
    db = get_db()
    result = db[NICKNAME_COL].delete_one({"capid": capid})
    if result.deleted_count == 0:
        return False, "CAPID not found"
    return True, None


def add_reserved_match_email(email, note=None, added_by=None):
    email = _valid_reserved_email(email)
    if not email:
        return False, "Invalid email address"
    db = get_db()
    now = datetime.utcnow()
    doc = {
        "email": email,
        "source": "admin_ui",
        "imported_at": now,
        "updated_at": now,
    }
    if note:
        doc["note"] = note.strip()[:200]
    if added_by:
        doc["updated_by"] = added_by
    try:
        db[RESERVED_EMAIL_COL].insert_one(doc)
        return True, None
    except Exception as exc:
        if "duplicate" in str(exc).lower() or getattr(exc, "code", None) == 11000:
            return False, "Email already on reserved list"
        return False, str(exc)


def remove_reserved_match_email(email):
    email = _valid_reserved_email(email)
    if not email:
        return False, "Invalid email"
    db = get_db()
    result = db[RESERVED_EMAIL_COL].delete_one({"email": email})
    if result.deleted_count == 0:
        return False, "Email not found"
    return True, None
