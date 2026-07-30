# utils/wgcc_cadet.py
"""
Helpers for WGCC Add Cadet: load cadets from CAPWATCH (Member.txt Type=CADET),
validate age (DOB >= 13) and parent email (MbrContact Type exactly "CADET PARENT EMAIL").
"""

import os
import csv
from datetime import datetime
from typing import List, Dict, Any, Optional

CADET_PARENT_EMAIL_TYPE = "CADET PARENT EMAIL"


def _normalize(s):
    if s is None:
        return ""
    return str(s).strip().strip('"').strip("'").strip()


def _parse_dob(dob_str):
    """Parse DOB string; return date or None. Handles YYYY-MM-DD, MM/DD/YYYY, etc."""
    s = _normalize(dob_str)
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _age_years(birth_date) -> Optional[int]:
    """Return age in full years today, or None if birth_date is None."""
    if birth_date is None:
        return None
    today = datetime.utcnow().date()
    age = today.year - birth_date.year
    if (today.month, today.day) < (birth_date.month, birth_date.day):
        age -= 1
    return age


def load_cadets_for_search(capwatch_dir: str) -> List[Dict[str, Any]]:
    """
    Load Member.txt; return list of cadets (Type=CADET) with CAPID, NameFirst, NameLast, Rank, Unit, DOB.
    """
    if not capwatch_dir or not os.path.isdir(capwatch_dir):
        return []
    member_path = os.path.join(capwatch_dir, "Member.txt")
    if not os.path.isfile(member_path):
        return []
    try:
        with open(member_path, newline="", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f, quotechar='"')
            rows = list(reader)
    except Exception:
        return []
    cadets = []
    for r in rows:
        if _normalize(r.get("Type") or "") != "CADET":
            continue
        capid = _normalize(r.get("CAPID") or r.get("CapID") or "")
        if not capid:
            continue
        dob_raw = _normalize(r.get("DOB") or r.get("BirthDate") or "")
        cadets.append({
            "CAPID": capid,
            "NameFirst": _normalize(r.get("NameFirst") or r.get("FirstName") or ""),
            "NameLast": _normalize(r.get("NameLast") or r.get("LastName") or ""),
            "Rank": _normalize(r.get("Rank") or ""),
            "Unit": _normalize(r.get("Unit") or ""),
            "DOB": dob_raw,
        })
    return cadets


def search_cadets(capwatch_dir: str, query: str, limit: int = 50) -> List[Dict[str, Any]]:
    """
    Search cadets by partial match on name or CAPID. Returns up to `limit` results.
    """
    cadets = load_cadets_for_search(capwatch_dir)
    q = _normalize(query).lower()
    if not q:
        return cadets[:limit]
    out = []
    for c in cadets:
        if (q in (c.get("CAPID") or "").lower() or
                q in (c.get("NameFirst") or "").lower() or
                q in (c.get("NameLast") or "").lower() or
                q in ((c.get("NameFirst") or "") + " " + (c.get("NameLast") or "")).lower() or
                q in ((c.get("NameLast") or "") + " " + (c.get("NameFirst") or "")).lower()):
            out.append(c)
            if len(out) >= limit:
                break
    return out


def get_cadet_contacts(capwatch_dir: str, capid: str) -> Dict[str, Any]:
    """
    For a given CAPID, load Member.txt and MbrContact.txt and return:
    - member: dict with NameFirst, NameLast, Rank, Unit, DOB
    - cadet_emails: list of contact emails (Type=EMAIL, PRIMARY/SECONDARY) for the cadet
    - parent_emails: list of emails where Type exactly == "CADET PARENT EMAIL"
    - age_years: int or None
    - age_ok: bool (True if age_years is not None and age_years >= 13)
    """
    result = {
        "member": None,
        "cadet_emails": [],
        "parent_emails": [],
        "age_years": None,
        "age_ok": False,
    }
    if not capwatch_dir or not os.path.isdir(capwatch_dir):
        return result
    member_path = os.path.join(capwatch_dir, "Member.txt")
    contact_path = os.path.join(capwatch_dir, "MbrContact.txt")
    if not os.path.isfile(member_path) or not os.path.isfile(contact_path):
        return result

    try:
        with open(member_path, newline="", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f, quotechar='"')
            for r in reader:
                if _normalize(r.get("CAPID") or r.get("CapID") or "") == capid:
                    dob_raw = _normalize(r.get("DOB") or r.get("BirthDate") or "")
                    result["member"] = {
                        "CAPID": capid,
                        "NameFirst": _normalize(r.get("NameFirst") or r.get("FirstName") or ""),
                        "NameLast": _normalize(r.get("NameLast") or r.get("LastName") or ""),
                        "Rank": _normalize(r.get("Rank") or ""),
                        "Unit": _normalize(r.get("Unit") or ""),
                        "DOB": dob_raw,
                    }
                    break
    except Exception:
        return result

    if not result["member"]:
        return result

    try:
        with open(contact_path, newline="", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f, quotechar='"')
            for r in reader:
                if _normalize(r.get("CAPID") or r.get("CapID") or "") != capid:
                    continue
                ctype = (r.get("Type") or "").strip()
                contact = _normalize(r.get("Contact") or "")
                if not contact or "@" not in contact:
                    continue
                if ctype == "EMAIL" and (r.get("Priority") or "").strip().upper() in ("PRIMARY", "SECONDARY"):
                    result["cadet_emails"].append(contact.lower())
                if ctype == CADET_PARENT_EMAIL_TYPE:
                    result["parent_emails"].append(contact.lower())
    except Exception:
        pass

    dob = _parse_dob(result["member"].get("DOB"))
    result["age_years"] = _age_years(dob)
    result["age_ok"] = result["age_years"] is not None and result["age_years"] >= 13
    return result
