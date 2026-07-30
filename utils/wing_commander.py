# utils/wing_commander.py
"""
Resolve Wing-level duty holders from CAPWATCH for permission checks.
Covers:
  - Wing Commander  : Duty="Commander",      Asst=any,  ORGID=Wing
  - Wing IT Director: Duty="Director of IT", Asst="0" (primary only), ORGID=Wing
"""

import os
import csv
from typing import List

from utils.env_config import get_parent_orgid

COMMANDER_DUTY    = "Commander"
IT_DIRECTOR_DUTY  = "Director of IT"


def _normalize(s):
    if s is None:
        return ""
    return str(s).strip().strip('"').strip("'").strip()


def _load_duty_rows(capwatch_dir: str):
    duty_path = os.path.join(capwatch_dir, "DutyPosition.txt")
    if not os.path.isfile(duty_path):
        return []
    try:
        with open(duty_path, newline="", encoding="utf-8", errors="replace") as f:
            return list(csv.DictReader(f, quotechar='"'))
    except Exception:
        return []


def _load_contacts(capwatch_dir: str):
    contact_path = os.path.join(capwatch_dir, "MbrContact.txt")
    if not os.path.isfile(contact_path):
        return []
    try:
        with open(contact_path, newline="", encoding="utf-8", errors="replace") as f:
            return list(csv.DictReader(f, quotechar='"'))
    except Exception:
        return []


def _capids_for_duty(duty_rows, duty_title: str, wing_orgid: str,
                     primary_only: bool = False) -> List[str]:
    """Return CAPIDs holding duty_title at wing_orgid.  If primary_only, skip Asst != '0'."""
    capids = []
    for row in duty_rows:
        duty  = _normalize(row.get("Duty") or row.get("DutyPosition") or row.get("Duty Title") or "")
        orgid = _normalize(row.get("ORGID") or row.get("OrgID") or "")
        capid = _normalize(row.get("CAPID") or row.get("CapID") or "")
        if duty.upper() != duty_title.upper() or orgid != wing_orgid or not capid:
            continue
        if primary_only:
            asst = _normalize(row.get("Asst") or row.get("Assistant") or "")
            if asst != "0":
                continue
        capids.append(capid)
    return capids


def _emails_for_capids(contacts, capids: List[str]) -> List[str]:
    """Return PRIMARY and SECONDARY email contacts for a list of CAPIDs."""
    emails = []
    capid_set = set(capids)
    for c in contacts:
        capid = _normalize(c.get("CAPID") or c.get("CapID") or "")
        if capid not in capid_set:
            continue
        ctype    = (c.get("Type") or "").strip()
        priority = (c.get("Priority") or "").strip().upper()
        if ctype == "EMAIL" and priority in ("PRIMARY", "SECONDARY"):
            contact = _normalize(c.get("Contact") or "")
            if contact and "@" in contact:
                emails.append(contact.lower())
    return list(dict.fromkeys(emails))  # dedupe, preserve order


def get_wing_commander_emails() -> List[str]:
    """
    Return contact emails for the Wing Commander (Duty="Commander" at Wing ORGID).
    """
    capwatch_dir = os.getenv("CAPWATCH_DIR", "").strip()
    if not capwatch_dir or not os.path.isdir(capwatch_dir):
        return []
    duty_rows = _load_duty_rows(capwatch_dir)
    capids    = _capids_for_duty(duty_rows, COMMANDER_DUTY, get_parent_orgid(), primary_only=False)
    if not capids:
        return []
    contacts  = _load_contacts(capwatch_dir)
    return _emails_for_capids(contacts, capids)


def get_wing_it_director_emails() -> List[str]:
    """
    Return contact emails for the Wing Director of IT
    (Duty="Director of IT", PRIMARY only i.e. Asst=0, at Wing ORGID).
    """
    capwatch_dir = os.getenv("CAPWATCH_DIR", "").strip()
    if not capwatch_dir or not os.path.isdir(capwatch_dir):
        return []
    duty_rows = _load_duty_rows(capwatch_dir)
    capids    = _capids_for_duty(duty_rows, IT_DIRECTOR_DUTY, get_parent_orgid(), primary_only=True)
    if not capids:
        return []
    contacts  = _load_contacts(capwatch_dir)
    return _emails_for_capids(contacts, capids)


def get_wgcc_add_cadet_authorized_emails() -> List[str]:
    """
    Combined list of emails authorized to use the WGCC Add Cadet feature:
      - Wing Commander
      - Wing Director of IT (primary only)
    """
    emails = get_wing_commander_emails() + get_wing_it_director_emails()
    return list(dict.fromkeys(emails))
