# utils/db.py

from datetime import datetime, timedelta
import os

from flask import current_app
from pymongo import ASCENDING, ReplaceOne

# Time-to-live for cache snapshots (in hours)
TTL_HOURS = int(os.getenv("CACHE_TTL_HOURS", "12"))


def get_db():
    """
    Returns the PyMongo database instance.
    """
    return current_app.mongo.db


def get_cached_workspace_users():
    """
    Return list of workspace_user docs if fresh (<TTL), else None.
    """
    db = get_db()
    cutoff = datetime.utcnow() - timedelta(hours=TTL_HOURS)
    # Count how many docs are newer than cutoff
    count = db.workspace_users.count_documents({"fetched_at": {"$gt": cutoff}})
    if count == 0:
        return None
    return list(db.workspace_users.find({}, {"_id": 0}))


def upsert_workspace_users(users):
    """
    Persist the workspace_users collection as a fresh snapshot.
    Each document:
      {
        primaryEmail: str,
        addresses: [str],   # primary + profile emails + aliases
        phones: [str],      # normalized phone numbers
        name: {givenName, familyName},
        fetched_at: datetime
      }
    Old snapshots expire automatically via TTL.
    """
    db = get_db()
    now = datetime.utcnow()

    # Prepare bulk replace operations
    ops = []
    for u in users:
        primary = u.get("primaryEmail") or u.get("primary_address")
        if not primary:
            continue
        primary = primary.lower()

        # Build address set: primary + profile emails + aliases
        addrs = {primary}
        for e in u.get("emails", []):
            addr = e.get("address", "").lower()
            if addr:
                addrs.add(addr)
        for a in u.get("aliases", []):
            addrs.add(a.lower())

        # Phones: handle both dicts and plain strings
        raw_phones = u.get("phones", [])
        phones = []
        for p in raw_phones:
            if isinstance(p, dict):
                val = p.get("value", "").strip()
                if val:
                    phones.append(val)
            elif isinstance(p, str):
                val = p.strip()
                if val:
                    phones.append(val)

        doc = {
            "primaryEmail": primary,
            "addresses": list(addrs),
            "phones": phones,
            "name": u.get("name", {}),
            "fetched_at": now
        }

        ops.append(
            ReplaceOne(
                {"primaryEmail": primary},
                doc,
                upsert=True
            )
        )

    if ops:
        result = db.workspace_users.bulk_write(ops)
        # Ensure TTL index on fetched_at
        db.workspace_users.create_index(
            "fetched_at",
            expireAfterSeconds=TTL_HOURS * 3600
        )
    else:
        # No users to upsert; still ensure TTL index exists
        db.workspace_users.create_index(
            "fetched_at",
            expireAfterSeconds=TTL_HOURS * 3600
        )


def upsert_matches(matched, unmatched):
    """
    Store two collections:
      - match_results: { capid, match_code, updated_at }
      - pending_members: { CAPID, Rank, NameLast, NameFirst, Unit, MatchCode, matched_at }
    Preserves PROVISIONED_NO_LOGIN users and other special statuses.
    Also preserves users already matched with ADMIN_MATCH status.
    """
    from utils.debug_logger import get_debug_logger
    debug_logger = get_debug_logger()
    
    db = get_db()
    now = datetime.utcnow()

    debug_logger.info("=== UPSERT_MATCHES STARTED ===")
    debug_logger.info(f"Input: {len(matched)} matched, {len(unmatched)} unmatched")

    # Preserve first-seen timestamps for currently UNMATCHED users so the date
    # reflects when they were first identified, not the last sync time
    existing_unmatched = list(db.pending_members.find({
        "status": {"$exists": False}
    }, {"_id": 0, "CAPID": 1, "first_seen_unmatched": 1, "matched_at": 1}))
    first_seen_map = {}
    for doc in existing_unmatched:
        capid = doc.get("CAPID")
        if not capid:
            continue
        ts = doc.get("first_seen_unmatched") or doc.get("matched_at")
        if ts:
            first_seen_map[capid] = ts
    print(f"[upsert_matches] Preserved first-seen timestamps for {len(first_seen_map)} unmatched users")
    debug_logger.info(f"Preserved first-seen timestamps for {len(first_seen_map)} unmatched users")

    # Preserve users already matched with ADMIN_MATCH (manually fixed users)
    # BUT exclude any that are now in the new matched results (they should use the new match type)
    existing_admin_matches = list(db.match_results.find({"match_code": "ADMIN_MATCH"}))
    
    # Get set of CAPIDs that are in the new matched results
    new_matched_capids = set(matched.keys()) if matched else set()
    
    # Filter out ADMIN_MATCH entries whose CAPIDs are now in the new matches
    # This prevents duplicates and ensures CAPID_MATCH takes precedence over ADMIN_MATCH
    admin_matches_to_preserve = [
        admin_match for admin_match in existing_admin_matches
        if admin_match.get("capid") not in new_matched_capids
    ]
    
    excluded_count = len(existing_admin_matches) - len(admin_matches_to_preserve)
    print(f"[upsert_matches] Found {len(existing_admin_matches)} existing ADMIN_MATCH users")
    print(f"[upsert_matches] Excluding {excluded_count} ADMIN_MATCH users that are now in new matches (likely CAPID_MATCH)")
    print(f"[upsert_matches] Preserving {len(admin_matches_to_preserve)} ADMIN_MATCH users not in new matches")
    
    debug_logger.info(f"Found {len(existing_admin_matches)} existing ADMIN_MATCH users")
    if excluded_count > 0:
        excluded_capids = [
            admin_match.get("capid") 
            for admin_match in existing_admin_matches 
            if admin_match.get("capid") in new_matched_capids
        ]
        debug_logger.info(f"Excluding {excluded_count} ADMIN_MATCH users that are now CAPID_MATCH: {excluded_capids[:10]}")
    debug_logger.info(f"Preserving {len(admin_matches_to_preserve)} ADMIN_MATCH users not in new matches")

    # Preserve special status users immediately before clearing (minimize race with scheduler).
    # If we read earlier, scheduler could update last_reminder_sent_at/tos_reminder_count
    # after our read; then we would drop and re-insert the stale snapshot, wiping those updates.
    special_users = list(db.pending_members.find({
        "status": {"$in": ["PROVISIONED_NO_LOGIN", "DISCOVERED_ACCOUNT_NO_LOGIN", "TOS_ACCEPTED", "PENDING_LOGIN", "TOS_SENT"]}
    }))
    print(f"[upsert_matches] Preserving {len(special_users)} special status users (fresh read before drop)")
    debug_logger.info(f"Preserving {len(special_users)} special status users (fresh read before drop)")

    # Clear old collections
    debug_logger.info("Dropping old match_results and pending_members collections")
    db.match_results.drop()
    db.pending_members.drop()
    debug_logger.info("Old collections dropped")

    # Insert new match_results
    all_match_docs = []
    if matched:
        new_docs = [
            {"capid": capid, "match_code": code, "updated_at": now}
            for capid, code in matched.items()
        ]
        all_match_docs.extend(new_docs)
        debug_logger.info(f"Prepared {len(new_docs)} new match_results documents")
    
    # Restore preserved ADMIN_MATCH users (only those NOT in new matches)
    if admin_matches_to_preserve:
        all_match_docs.extend(admin_matches_to_preserve)
        print(f"[upsert_matches] Restored {len(admin_matches_to_preserve)} ADMIN_MATCH users")
        debug_logger.info(f"Restored {len(admin_matches_to_preserve)} ADMIN_MATCH users")
    
    if all_match_docs:
        db.match_results.insert_many(all_match_docs)
        debug_logger.info(f"Inserted {len(all_match_docs)} documents into match_results")
    else:
        debug_logger.info("No match_results documents to insert")

    # Insert pending_members (unmatched), but exclude users who are already preserved as special
    special_capids = {user["CAPID"] for user in special_users}
    
    if unmatched:
        docs = []
        skipped_count = 0
        for m in unmatched:
            # Skip users who are already preserved as special status users
            if m["CAPID"] in special_capids:
                skipped_count += 1
                continue
            entry = m.copy()
            entry["matched_at"] = now
            # Carry forward stable first-seen timestamp if we have it
            preserved_first_seen = first_seen_map.get(m["CAPID"]) if m.get("CAPID") else None
            entry["first_seen_unmatched"] = preserved_first_seen or now
            docs.append(entry)
        
        if docs:
            db.pending_members.insert_many(docs)
            debug_logger.info(f"Inserted {len(docs)} documents into pending_members")
        if skipped_count > 0:
            print(f"[upsert_matches] Skipped {skipped_count} users who are already in special status")
            debug_logger.info(f"Skipped {skipped_count} users who are already in special status")
    
    # Restore preserved special status users
    if special_users:
        db.pending_members.insert_many(special_users)
        print(f"[upsert_matches] Restored {len(special_users)} special status users")
        debug_logger.info(f"Restored {len(special_users)} special status users to pending_members")
    
    debug_logger.info("=== UPSERT_MATCHES COMPLETED ===")

    # Drop the TTL index on matched_at if it still exists from a previous version.
    # That index silently deleted TOS_SENT members after 7 days, causing the initial
    # tos_invite to be re-sent repeatedly instead of tos_reminder taking over.
    # Cleanup of unmatched records is already handled by the collection drop+rebuild
    # on every CAPWATCH sync, so the TTL index is both redundant and harmful.
    try:
        db.pending_members.drop_index("matched_at_1")
        print("[upsert_matches] Dropped stale TTL index on matched_at")
        debug_logger.info("Dropped stale TTL index on matched_at")
    except Exception:
        pass  # Index doesn't exist - nothing to do
