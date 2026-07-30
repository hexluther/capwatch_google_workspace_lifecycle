# data/load_unmatched.py

import os
import re
from collections import defaultdict

from utils.capwatch import load_capwatch_data, load_app_csv_files, extract_rank_and_first
from utils.google_workspace import get_workspace_users, list_aliases_for_user

PHONE_TYPES = {"CELL PHONE", "HOME PHONE"}

def normalize_phone(raw):
    """Strip non-digits for reliable comparison."""
    return re.sub(r"\D", "", raw or "")

def load_unmatched_members():
    """
    Return CAPWATCH members who do NOT have a Workspace account,
    matching by:
      1) any CAPWATCH email vs. any Workspace address (primary, alias, or secondary)
      2) name+phone if no email match
    """
    # 1) Load CAPWATCH
    cap_dir = os.getenv("CAPWATCH_DIR")
    members, contacts = load_capwatch_data(cap_dir)
    nickname_map, reserved_set = load_app_csv_files()

    # 2) Filter to active seniors
    valid = {
        m["CAPID"]: m
        for m in members
        if m.get("Type") in ("SENIOR","FIFTY YEAR")
        and m.get("MbrStatus") == "ACTIVE"
        and m.get("Unit") not in ("999","000")
    }

    # 3) Build CAPWATCH contact lists
    email_lookup = defaultdict(list)
    phone_lookup = defaultdict(set)
    for c in contacts:
        cid = c.get("CAPID")
        if cid not in valid:
            continue
        typ = c.get("Type","").upper()
        val = c.get("Contact","").strip().lower()
        if typ == "EMAIL" and c.get("Priority") in ("PRIMARY","SECONDARY"):
            email_lookup[cid].append(val)
        elif typ in PHONE_TYPES:
            phone_lookup[cid].add(normalize_phone(val))

    # 4) Fetch Workspace users
    gw_users = get_workspace_users()
    # Build a map: user primary → set of ALL known addresses
    workspace_addresses = {}  # primaryEmail -> set(addresses)
    for u in gw_users:
        prim = u["primaryEmail"].strip().lower()
        addresses = {prim}

        # include alias emails
        for a in list_aliases_for_user(prim):
            addresses.add(a)

        # include user.emails entries if present
        for e in u.get("emails", []):
            addr = e.get("address","").strip().lower()
            if addr:
                addresses.add(addr)

        workspace_addresses[prim] = addresses

    from utils.env_config import get_workspace_domain
    domain = get_workspace_domain()

    unmatched = []
    for capid, m in valid.items():
        # Skip any reserved
        first = m["NameFirst"].strip().lower()
        last  = m["NameLast"].strip().lower()
        full_email = f"{first}.{last}@{domain}"
        if full_email in reserved_set:
            continue

        # Build this member's CAPWATCH emails
        caps = set(email_lookup.get(capid, []))

        # 5) EMAIL‐based match against ANY workspace address
        email_matched = False
        for addresses in workspace_addresses.values():
            if caps & addresses:
                email_matched = True
                break
        if email_matched:
            continue

        # 6) NAME+PHONE fallback (only if they have a phone)
        phones = phone_lookup.get(capid, set())
        if phones:
            rank, stripped = extract_rank_and_first(m["NameFirst"])
            stripped = stripped.strip().lower()
            for u in gw_users:
                gvn = u["name"]["givenName"].strip().lower()
                fam = u["name"]["familyName"].strip().lower()
                if rank and gvn.startswith(rank.lower() + " "):
                    gvn = gvn[len(rank) + 1:]
                if gvn == stripped and fam == last:
                    # check any phone on that user
                    for p in u.get("phones", []):
                        if normalize_phone(p.get("value")) in phones:
                            email_matched = True
                            break
                if email_matched:
                    break
        if email_matched:
            continue

        # 7) If we get here, they're truly pending
        unmatched.append({
            "CAPID":     capid,
            "Rank":      m.get("Rank",""),
            "NameLast":  m.get("NameLast",""),
            "NameFirst": m.get("NameFirst",""),
            "Unit":      m.get("Unit",""),
            "MatchCode": "NOMATCH"
        })

    # 8) Sort by numeric CAPID
    return sorted(unmatched, key=lambda x: int(x["CAPID"]) if x["CAPID"].isdigit() else 0)
