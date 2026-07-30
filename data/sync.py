# data/sync.py

import os
import re
from datetime import datetime
from collections import defaultdict

from utils.capwatch import load_capwatch_data, load_app_csv_files, extract_rank_and_first, load_chaplain_capids
from data.load_ignored import load_ignored_capids
from utils.google_workspace import (
    get_workspace_users,
    list_aliases_for_user,
    set_user_capid,
    batch_fetch_aliases
)
from utils.db import upsert_workspace_users, upsert_matches

PHONE_TYPES = {"CELL PHONE", "HOME PHONE"}


def normalize_phone(raw):
    """
    Strip non-digts from a phone string, then:
    - if longer than 10 and starts with '1', drop the leading '1'
    - if longer than 10 and starts with '011', drop the '011'
    """
    nums = re.sub(r"\D", "", raw or "")
    if len(nums) > 10:
        if nums.startswith("1"):
            nums = nums[1:]
        elif nums.startswith("011"):
            nums = nums[3:]
    return nums


def sync_all():
    """
    Fetch CAPWATCH + Workspace data, compute detailed match codes,
    update CAPID schema for high-confidence matches, and write to MongoDB.
    """
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success
    
    debug_logger = get_debug_logger()
    
    debug_logger.info("=== SYNC_ALL STARTED ===")
    print(f"[sync_all] START at {datetime.utcnow().isoformat()}")

    # 1) Load ignored CAPIDs
    log_provisioning_step("Loading ignored CAPIDs")
    ignored_capids = load_ignored_capids()
    debug_logger.info(f"Loaded {len(ignored_capids)} ignored CAPIDs: {ignored_capids}")

    # 2) Load CAPWATCH data
    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
    debug_logger.info(f"CAPWATCH directory: {cap_dir}")
    
    log_provisioning_step("Loading CAPWATCH data", capwatch_dir=cap_dir)
    members, contacts = load_capwatch_data(cap_dir)

    # Load chaplain set from DutyPosition.txt (graceful if file absent)
    chaplain_capids = load_chaplain_capids(cap_dir)
    debug_logger.info(f"Chaplain CAPIDs found: {len(chaplain_capids)}")

    # 3) Nickname overrides and reserved match emails (MongoDB)
    log_provisioning_step("Loading member list config from database")
    nickname_map, reserved_set = load_app_csv_files()
    
    debug_logger.info(f"CAPWATCH data loaded:")
    debug_logger.info(f"  - Members: {len(members)}")
    debug_logger.info(f"  - Contacts: {len(contacts)}")
    debug_logger.info(f"Member lists loaded:")
    debug_logger.info(f"  - Nickname overrides: {len(nickname_map)}")
    debug_logger.info(f"  - Reserved match emails: {len(reserved_set)}")

    # 4) Filter to active senior members (excluding ignored CAPIDs)
    log_provisioning_step("Filtering active senior members")
    valid = {
        m["CAPID"]: m
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
           and m.get("MbrStatus") == "ACTIVE"
           and m.get("Unit") not in ("999", "000")
           and m["CAPID"] not in ignored_capids
    }
    
    debug_logger.info(f"Filtered to {len(valid)} active senior members (excluding ignored)")
    debug_logger.info(f"Sample valid members: {list(valid.keys())[:10]}")

    # 5) Build CAPWATCH lookups (emails + phones)
    email_lookup = defaultdict(list)
    phone_lookup = defaultdict(set)
    for c in contacts:
        cid = c.get("CAPID")
        if cid not in valid:
            continue
        typ = c.get("Type", "").upper()
        val = c.get("Contact", "").strip().lower()
        if typ == "EMAIL" and c.get("Priority") in ("PRIMARY", "SECONDARY"):
            email_lookup[cid].append(val)
        elif typ in PHONE_TYPES:
            phone_lookup[cid].add(normalize_phone(val))

    # 6) Fetch Workspace users once
    log_provisioning_step("Fetching Google Workspace users")
    raw_users = get_workspace_users()
    
    debug_logger.info(f"Fetched {len(raw_users)} Google Workspace users")
    debug_logger.info(f"Sample workspace users: {[u.get('primaryEmail', 'NO_EMAIL') for u in raw_users[:5]]}")

    # Helper: Only consider a workspace user as matched if they have logged in
    def has_logged_in(u):
        last_login = u.get("lastLoginTime")
        return last_login and last_login != "1970-01-01T00:00:00.000Z"

    # 7) Batch fetch aliases for all users (OPTIMIZED)
    log_provisioning_step("Batch fetching aliases for all workspace users")
    primary_emails = [u.get("primaryEmail", "").strip().lower() for u in raw_users if u.get("primaryEmail")]
    print(f"[sync_all] Batch fetching aliases for {len(primary_emails)} users...")
    alias_map = batch_fetch_aliases(primary_emails, batch_size=50)
    
    # 8) Annotate each user with addresses, phones, CAP schema
    log_provisioning_step("Annotating users with profile data")
    for u in raw_users:
        prim = u.get("primaryEmail", "").strip().lower()
        u["primary_address"] = prim
        u["aliases"] = alias_map.get(prim, [])  # Use pre-fetched aliases
        u["profile_emails"] = [
            e.get("address", "").strip().lower()
            for e in u.get("emails", [])
            if e.get("address")
        ]
        u["phones"] = [
            normalize_phone(p.get("value", "")) if isinstance(p, dict)
            else normalize_phone(p)
            for p in u.get("phones", [])
        ]
        # store any existing CAP custom schema
        u["cap_schema"] = (
            u.get("customSchemas", {})
             .get("CAP", {})
             .get("CAPID")
        )

    # 9) Persist full workspace snapshot
    upsert_workspace_users(raw_users)

    # 10) Compute detailed match codes + optionally set CAPID schema
    log_provisioning_step("Starting detailed matching process")
    matched = {}
    pending = []
    users_to_update = []  # Collect users that need CAPID schema updates

    debug_logger.info(f"=== STARTING DETAILED MATCHING ===")
    debug_logger.info(f"Total valid members to check: {len(valid)}")

    for i, (capid, m) in enumerate(valid.items(), 1):
        # Progress indicator every 50 users
        if i % 50 == 0 or i == len(valid):
            print(f"[sync_all] Progress: {i}/{len(valid)} members checked ({i/len(valid)*100:.1f}%)")
        debug_logger.info(f"=== CHECKING CAPID {capid} ===")
        debug_logger.info(f"Member: {m['NameFirst']} {m['NameLast']} (Unit: {m.get('Unit', 'N/A')})")
        first_raw = m["NameFirst"].strip().lower()
        last_raw = m["NameLast"].strip().lower()
        from utils.env_config import get_workspace_domain
        full_addr = f"{first_raw}.{last_raw}@{get_workspace_domain()}"

        # --- a) CAPID_MATCH (highest confidence) ---
        capid_found = False
        for u in raw_users:
            workspace_capid = u.get("cap_schema")
            if workspace_capid == str(capid):
                debug_logger.info(f"CAPID {capid}: Found workspace user with matching CAPID in schema: {u.get('primary_address')}")
                if has_logged_in(u):
                    matched[capid] = "CAPID_MATCH"
                    debug_logger.info(f"CAPID {capid}: Assigned CAPID_MATCH (has logged in)")
                    # ensure schema is set if somehow missing
                    if not u.get("cap_schema"):
                        set_user_capid(u["primary_address"], capid)
                    
                    # Check for name changes and create aliases automatically
                    try:
                        from utils.name_change_detector import check_and_process_name_changes_for_user
                        
                        name_change_result = check_and_process_name_changes_for_user(capid, u, m)
                        
                        if name_change_result['name_changed']:
                            if name_change_result.get('success'):
                                debug_logger.info(f"CAPID {capid}: Name change processed - {name_change_result['message']}")
                            else:
                                debug_logger.warning(f"CAPID {capid}: Name change detected but processing failed - {name_change_result['message']}")
                    except Exception as name_change_error:
                        debug_logger.error(f"CAPID {capid}: Error during name change detection: {name_change_error}")
                else:
                    debug_logger.info(f"CAPID {capid}: Found in schema but never logged in - checking if discovered or created by us")
                    # User exists but has never logged in - determine if discovered or created by us
                    try:
                        from utils.db import get_db
                        db = get_db()
                        
                        # Check if this account was created by us (has provisioned_at or credentials_sent_at)
                        existing_user = db.pending_members.find_one({"CAPID": capid})
                        is_discovered = True
                        if existing_user:
                            # If account has provisioned_at or credentials_sent_at, we created it
                            if existing_user.get("provisioned_at") or existing_user.get("credentials_sent_at"):
                                is_discovered = False
                        
                        # Extract contact email - try Google Workspace secondary email first
                        contact_email = ""
                        for email_entry in u.get("emails", []):
                            if email_entry.get("type") == "work":
                                contact_email = email_entry.get("address", "")
                                break
                        
                        # If no secondary email in Google Workspace, fallback to CAPWATCH
                        if not contact_email:
                            email_lookup = _build_email_lookup()
                            capwatch_emails = email_lookup.get(capid, [])
                            # Filter out workspace emails from CAPWATCH results
                            from utils.env_config import get_workspace_domain
                            workspace_domain = get_workspace_domain()
                            for email_addr in capwatch_emails:
                                if not email_addr.endswith(f'@{workspace_domain}'):
                                    contact_email = email_addr
                                    break
                        
                        # Set appropriate status based on whether account was discovered or created by us
                        status = "DISCOVERED_ACCOUNT_NO_LOGIN" if is_discovered else "PROVISIONED_NO_LOGIN"
                        
                        # Ensure full user data is stored, not just status
                        user_data = {
                            "CAPID": capid,
                            "status": status,
                            "NameFirst": m.get("NameFirst", ""),
                            "NameLast": m.get("NameLast", ""),
                            "Rank": m.get("Rank", ""),
                            "Unit": m.get("Unit", ""),
                            "workspace_email": u["primary_address"],
                            "contact_email": contact_email
                        }
                        
                        # Add discovered_at timestamp if this is a newly discovered account
                        if is_discovered and not existing_user:
                            user_data["discovered_at"] = datetime.utcnow()
                        result = db.pending_members.update_one(
                            {"CAPID": capid},
                            {"$set": user_data},
                            upsert=True
                        )
                        debug_logger.info(f"CAPID {capid}: Found in schema but never logged in - setting {status}")
                        debug_logger.info(f"CAPID {capid}: MongoDB update result: matched={result.matched_count}, modified={result.modified_count}, upserted={result.upserted_id}")
                    except Exception as e:
                        debug_logger.error(f"CAPID {capid}: ERROR saving status: {e}")
                capid_found = True
                break
        if capid in matched or capid_found:
            continue

        # --- b) RESERVED ---
        if full_addr in reserved_set:
            matched[capid] = "RESERVED"
            continue

        caps = set(email_lookup.get(capid, []))
        found = False

        # --- c) PRIMARY_EMAIL_MATCH ---
        for u in raw_users:
            if u["primary_address"] in caps and has_logged_in(u):
                matched[capid] = "PRIMARY_EMAIL_MATCH"
                users_to_update.append((u["primary_address"], capid))
                found = True
                break
        if found:
            continue

        # --- d) ALIAS_EMAIL_MATCH ---
        for u in raw_users:
            if caps & set(u["aliases"]) and has_logged_in(u):
                matched[capid] = "ALIAS_EMAIL_MATCH"
                users_to_update.append((u["primary_address"], capid))
                found = True
                break
        if found:
            continue

        # --- e) PROFILE_EMAIL_MATCH ---
        for u in raw_users:
            if caps & set(u["profile_emails"]) and has_logged_in(u):
                # before confirming, ensure the workspace name matches CAPWATCH name
                ws_given = u["name"]["givenName"].strip()
                cap_rank = m.get("Rank", "").strip()
                if cap_rank and ws_given.startswith(cap_rank + " "):
                    ws_given = ws_given[len(cap_rank) + 1:]
                ws_given = ws_given.lower()
                sfirst = m["NameFirst"].strip().lower()
                if ws_given == sfirst:
                    matched[capid] = "PROFILE_EMAIL_MATCH"
                    found = True
                    break
        if found:
            continue

        # --- f) NAME_PHONE_MATCH (high-confidence) ---
        phones = phone_lookup.get(capid, set())
        if phones:
            rank, stripped = extract_rank_and_first(m["NameFirst"])
            sfirst = stripped.strip().lower()
            for u in raw_users:
                gvn = u["name"]["givenName"].strip().lower()
                fam = u["name"]["familyName"].strip().lower()
                if rank and gvn.startswith(rank.lower() + " "):
                    gvn = gvn[len(rank) + 1:]
                if gvn == sfirst and fam == last_raw:
                    if phones & set(u["phones"]) and has_logged_in(u):
                        matched[capid] = "NAME_PHONE_MATCH"
                        users_to_update.append((u["primary_address"], capid))
                        found = True
                        break
        if found:
            continue

        # --- g) NAME_MATCH (medium confidence) ---
        rank, stripped = extract_rank_and_first(m["NameFirst"])
        sfirst = stripped.strip().lower()
        for u in raw_users:
            gvn = u["name"]["givenName"].strip().lower()
            fam = u["name"]["familyName"].strip().lower()
            if rank and gvn.startswith(rank.lower() + " "):
                gvn = gvn[len(rank) + 1:]
            if gvn == sfirst and fam == last_raw and has_logged_in(u):
                matched[capid] = "NAME_MATCH"
                users_to_update.append((u["primary_address"], capid))
                found = True
                break
        if found:
            continue

        # --- h) NOMATCH (pending) ---
        pending.append({
            "CAPID":       capid,
            "Rank":        m.get("Rank", ""),
            "NameLast":    m.get("NameLast", ""),
            "NameFirst":   m.get("NameFirst", ""),
            "Unit":        m.get("Unit", ""),
            "MatchCode":   "NOMATCH",
            "is_chaplain": capid in chaplain_capids,
        })

    # 10.5) Discover workspace accounts with CAPIDs in custom schema that weren't matched
    # These are accounts that exist with CAPIDs but weren't created by the script
    # If they have logged in, add them to match_results so admins can reset their passwords
    log_provisioning_step("Discovering workspace accounts with CAPIDs in custom schema")
    debug_logger.info("=== DISCOVERING LEGACY ACCOUNTS WITH CAPIDS ===")
    
    discovered_count = 0
    for u in raw_users:
        capid_in_schema = u.get("cap_schema")
        if not capid_in_schema:
            continue
        
        capid_str = str(capid_in_schema).strip()
        primary_email = u.get("primary_address")
        
        # Skip if this CAPID was already matched
        if capid_str in matched:
            continue
        
        # Skip if this CAPID is in ignored list
        if capid_str in ignored_capids:
            continue
        
        # Only add if user has logged in (they have an active account)
        if not has_logged_in(u):
            debug_logger.info(f"Skipping {primary_email} with CAPID {capid_str} - user has not logged in")
            continue
        
        # Add to matched with LEGACY_CAPID_MATCH match code
        matched[capid_str] = "LEGACY_CAPID_MATCH"
        discovered_count += 1
        
        debug_logger.info(f"Discovered legacy account: {primary_email} with CAPID {capid_str} (has logged in)")
    
    if discovered_count > 0:
        print(f"[sync_all] Discovered {discovered_count} legacy accounts with CAPIDs in custom schema (logged in)")
        debug_logger.info(f"Discovered {discovered_count} legacy accounts with CAPIDs in custom schema (logged in)")
    
    # 11) Batch update CAPID schemas for matched users (OPTIMIZED)
    if users_to_update:
        log_provisioning_step(f"Batch updating CAPID schemas for {len(users_to_update)} users")
        print(f"[sync_all] Batch updating CAPID schemas for {len(users_to_update)} users...")
        for i, (email, capid) in enumerate(users_to_update, 1):
            if i % 10 == 0 or i == len(users_to_update):
                print(f"[sync_all] Schema update progress: {i}/{len(users_to_update)} ({i/len(users_to_update)*100:.1f}%)")
            resp = set_user_capid(email, capid)
            if resp is None:
                print(f"    WARNING: Failed to set CAPID for {email}")

    # 12) Persist matches + pending in MongoDB
    log_provisioning_step("Persisting matches and pending to MongoDB")
    debug_logger.info(f"=== FINAL RESULTS ===")
    debug_logger.info(f"Matched users: {len(matched)}")
    debug_logger.info(f"Pending users: {len(pending)}")
    
    # Log match code distribution
    match_counts = {}
    for match_code in matched.values():
        match_counts[match_code] = match_counts.get(match_code, 0) + 1
    
    debug_logger.info(f"Match code distribution: {match_counts}")
    debug_logger.info(f"Sample matched CAPIDs: {list(matched.keys())[:10]}")
    debug_logger.info(f"Sample pending CAPIDs: {[p['CAPID'] for p in pending[:10]]}")
    
    upsert_matches(matched, pending)
    
    debug_logger.info("=== SYNC_ALL COMPLETED ===")
    print(f"[sync_all] DONE: {len(matched)} matched, {len(pending)} pending at {datetime.utcnow().isoformat()}")
    
    return True


def _build_email_lookup():
    """
    Build a quick map from CAPWATCH data so admin/send_tokens can fall back
    to a member's email address if Mongo didn't already have one.
    """
    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
    _, contacts = load_capwatch_data(cap_dir)

    email_map = defaultdict(list)
    for c in contacts:
        if c.get("Type", "").upper() == "EMAIL" and c.get("Priority", "").upper() in ("PRIMARY", "SECONDARY"):
            cid = c.get("CAPID")
            addr = c.get("Contact", "").strip().lower()
            email_map[cid].append(addr)

    return email_map
