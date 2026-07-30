# utils/capwatch.py

import os
import csv
from collections import defaultdict

RANK_MAP = {
    "SM": "SM", "2d Lt": "2nd Lt", "2nd Lt": "2nd Lt", "1st Lt": "1st Lt",
    "Capt": "Capt", "Maj": "Maj", "Lt Col": "Lt Col", "Col": "Col",
    "Sgt": "Sgt", "SSgt": "SSgt", "TSgt": "TSgt", "MSgt": "MSgt",
    "SMSgt": "SMSgt", "CMSgt": "CMSgt", "FO": "FO", "TFO": "TFO", "SFO": "SFO"
}

def load_csv(filepath):
    with open(filepath, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f, quotechar='"'))

def load_app_csv_files():
    from utils.member_lists import load_app_csv_files as _load_lists
    return _load_lists()


def load_capwatch_data(capwatch_dir):
    """
    Load CAPWATCH datafiles (Member.txt and MbrContact.txt) from the CAPWATCH directory.
    This function should ONLY load CAPWATCH datafiles, not app-specific CSV files.
    """
    member_file = os.path.join(capwatch_dir, "Member.txt")
    contact_file = os.path.join(capwatch_dir, "MbrContact.txt")

    members = load_csv(member_file)
    contacts = load_csv(contact_file)

    return members, contacts


def load_chaplain_capids(capwatch_dir) -> set:
    """
    Return the set of CAPIDs that hold a 'Chaplain' duty in DutyPosition.txt.

    Includes primary and assistant chaplains - the prefix matters regardless
    of whether they also hold another role.  DutyPosition.txt has no reliable
    Status column, so we match on the Duty field only (same approach used by
    wing_commander.py).  If the file is absent, returns an empty set silently.

    Column-name aliases handled (mirrors wing_commander._capids_for_duty):
        Duty field  : 'Duty', 'DutyPosition', 'Duty Title'
        CAPID field : 'CAPID', 'CapID'
    """
    duty_file = os.path.join(capwatch_dir, "DutyPosition.txt")
    if not os.path.exists(duty_file):
        return set()

    chaplains: set = set()
    try:
        with open(duty_file, newline="", encoding="utf-8", errors="replace") as f:
            reader = csv.DictReader(f, quotechar='"')
            for row in reader:
                duty = (
                    row.get("Duty") or row.get("DutyPosition") or
                    row.get("Duty Title") or ""
                ).strip()
                capid = (row.get("CAPID") or row.get("CapID") or "").strip()
                if duty == "Chaplain" and capid:
                    chaplains.add(capid)
    except Exception as exc:
        print(f"[load_chaplain_capids] Warning: could not read {duty_file}: {exc}")

    return chaplains

def normalize_name(name):
    name = name.strip().replace("2nd Lt", "2d Lt")
    for rank in RANK_MAP:
        if name.startswith(rank):
            return name[len(rank):].strip()
    return name

def extract_rank_and_first(first_name):
    first_name = first_name.strip()
    for raw_rank in RANK_MAP:
        if first_name.startswith(raw_rank):
            return RANK_MAP[raw_rank], first_name[len(raw_rank):].strip()
    return None, first_name

def match_workspace_users(valid_members, email_lookup, workspace_users, nickname_map, reserved_set):
    from utils.env_config import get_workspace_domain
    domain = get_workspace_domain()
    matched = {}
    for capid, member in valid_members.items():
        first = member['NameFirst'].strip().lower()
        last = member['NameLast'].strip().lower()
        full = f"{first}.{last}@{domain}"

        emails = email_lookup.get(capid, [])

        # Check for reserved email
        if full in reserved_set:
            continue

        # Direct email match
        if any(e in workspace_users for e in emails):
            matched[capid] = 'DIRECT'
            continue

        # Full name match
        if full in workspace_users:
            matched[capid] = 'FULLNAME'
            continue

        # Nickname match
        nick = nickname_map.get(capid)
        if nick and f"{nick.lower()}.{last}@{domain}" in workspace_users:
            matched[capid] = 'NICKNAME'
            continue

    return {
        'matched_members': matched,
        'unmatched_members': [c for c in valid_members if c not in matched]
    }
