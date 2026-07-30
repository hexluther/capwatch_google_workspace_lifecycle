# utils/rank_sweep.py
"""
Post-sync rank (and chaplain-prefix) sweep.

After each successful CAPWATCH sync the CapwatchMonitor calls
`run_rank_sweep()`.  It iterates every provisioned Google Workspace
account that has a CAPID in its custom schema, compares the rank/
chaplain state recorded in CAPWATCH against what the givenName
currently shows, and patches the account when they differ.

Accounts in the Inactive OU (and its sub-OUs) are skipped so that
departed / suspended members are not touched.

Nothing in this file modifies DutyPosition.txt, Member.txt, or any
other source data - it is entirely read-then-patch.
"""

import os
from typing import Optional

from utils.capwatch import RANK_MAP, load_chaplain_capids
from utils.google_workspace import get_workspace_users, get_directory_service
from utils.debug_logger import get_debug_logger

# The base path for inactive OUs - any path *containing* this string is skipped.
_INACTIVE_OU_SUBSTRING = "Inactive"

# Ranks sorted longest-first so we match "Lt Col" before "Col" etc.
_SORTED_RANKS = sorted(RANK_MAP.values(), key=len, reverse=True)


def _strip_prefix(given_name: str) -> str:
    """
    Remove the leading 'Ch ' chaplain marker and/or rank abbreviation
    from a givenName, returning the bare first name / nickname.

    Examples:
        'Maj Jason'      -> 'Jason'
        'Ch Capt Sarah'  -> 'Sarah'
        'Ch Bob'         -> 'Bob'
        'Jason'          -> 'Jason'
    """
    s = given_name.strip()

    # Strip 'Ch ' prefix if present
    if s.startswith("Ch "):
        s = s[3:].strip()

    # Strip rank prefix
    for rank in _SORTED_RANKS:
        if s.startswith(rank + " ") or s == rank:
            s = s[len(rank):].strip()
            break

    return s


def _build_given_name(bare_first: str, capwatch_rank: str, is_chaplain: bool) -> str:
    """
    Reconstruct givenName from its components.

    Order:  [Ch ] [Rank ] BareFirst
    'SM' rank is suppressed (it is a membership category, not a title).
    """
    parts = []
    if is_chaplain:
        parts.append("Ch")
    if capwatch_rank and capwatch_rank.upper() != "SM":
        parts.append(capwatch_rank)
    parts.append(bare_first)
    return " ".join(parts)


def run_rank_sweep(capwatch_dir: Optional[str] = None) -> dict:
    """
    Sweep all provisioned Workspace accounts and update givenName when the
    rank or chaplain prefix no longer matches CAPWATCH.

    Args:
        capwatch_dir: Path to the CAPWATCH data folder.  Defaults to the
                      CAPWATCH_DIR environment variable.

    Returns:
        A dict with keys 'checked', 'updated', 'skipped', 'errors'.
    """
    debug_logger = get_debug_logger()
    debug_logger.info("=== RANK_SWEEP STARTED ===")
    print("[rank_sweep] Starting post-sync rank/chaplain sweep ...")

    cap_dir = capwatch_dir or os.getenv("CAPWATCH_DIR", os.getcwd())

    # ------------------------------------------------------------------ #
    # Load source data
    # ------------------------------------------------------------------ #
    from utils.capwatch import load_capwatch_data
    try:
        members, _ = load_capwatch_data(cap_dir)
    except Exception as exc:
        debug_logger.error(f"rank_sweep: failed to load Member.txt: {exc}")
        print(f"[rank_sweep] ERROR loading Member.txt: {exc}")
        return {"checked": 0, "updated": 0, "skipped": 0, "errors": 1}

    # Build a CAPID -> member dict (all active senior members)
    capid_to_member = {
        m["CAPID"]: m
        for m in members
        if m.get("MbrStatus") == "ACTIVE"
        and m.get("Type") in ("SENIOR", "FIFTY YEAR")
    }
    debug_logger.info(f"rank_sweep: {len(capid_to_member)} active senior members loaded")

    try:
        chaplain_capids = load_chaplain_capids(cap_dir)
    except Exception as exc:
        debug_logger.warning(f"rank_sweep: could not load chaplain list: {exc}")
        chaplain_capids = set()

    # ------------------------------------------------------------------ #
    # Fetch Workspace users (uses the TTL cache - likely already warm)
    # ------------------------------------------------------------------ #
    try:
        ws_users = get_workspace_users()
    except Exception as exc:
        debug_logger.error(f"rank_sweep: failed to fetch workspace users: {exc}")
        print(f"[rank_sweep] ERROR fetching workspace users: {exc}")
        return {"checked": 0, "updated": 0, "skipped": 0, "errors": 1}

    service = get_directory_service()

    stats = {"checked": 0, "updated": 0, "skipped": 0, "errors": 0}

    for user in ws_users:
        primary_email = user.get("primaryEmail", "")

        # Skip accounts in any Inactive OU
        ou = user.get("orgUnitPath", "/")
        if _INACTIVE_OU_SUBSTRING in ou:
            stats["skipped"] += 1
            continue

        # Skip suspended accounts
        if user.get("suspended", False):
            stats["skipped"] += 1
            continue

        # Must have a CAPID in the custom schema
        cap_schema = user.get("customSchemas", {}).get("CAP", {})
        capid = str(cap_schema.get("CAPID", "")).strip()
        if not capid:
            stats["skipped"] += 1
            continue

        # Must be in our active CAPWATCH member list
        member = capid_to_member.get(capid)
        if not member:
            stats["skipped"] += 1
            continue

        stats["checked"] += 1

        # ------------------------------------------------------------------ #
        # Compute desired vs actual givenName
        # ------------------------------------------------------------------ #
        current_given = user.get("name", {}).get("givenName", "").strip()
        bare_first = _strip_prefix(current_given)

        capwatch_rank_raw = member.get("Rank", "").strip()
        # Normalise through RANK_MAP (handles "2d Lt" <-> "2nd Lt" etc.)
        capwatch_rank = RANK_MAP.get(capwatch_rank_raw, capwatch_rank_raw)

        is_chaplain = capid in chaplain_capids
        desired_given = _build_given_name(bare_first, capwatch_rank, is_chaplain)

        if desired_given == current_given:
            continue  # nothing to do

        # ------------------------------------------------------------------ #
        # Patch the account
        # ------------------------------------------------------------------ #
        debug_logger.info(
            f"rank_sweep: CAPID {capid} ({primary_email}) "
            f"givenName '{current_given}' -> '{desired_given}'"
        )
        print(
            f"[rank_sweep] Updating {primary_email}: "
            f"'{current_given}' -> '{desired_given}'"
        )

        try:
            service.users().update(
                userKey=primary_email,
                body={
                    "name": {
                        "givenName": desired_given,
                        "familyName": user["name"]["familyName"],
                    }
                },
            ).execute()
            stats["updated"] += 1

            # Also keep CAP.Rank custom-schema field in sync
            new_schema = dict(cap_schema)
            new_schema["Rank"] = capwatch_rank
            try:
                service.users().update(
                    userKey=primary_email,
                    body={"customSchemas": {"CAP": new_schema}},
                ).execute()
            except Exception as schema_err:
                debug_logger.warning(
                    f"rank_sweep: CAPID {capid} schema-rank update failed: {schema_err}"
                )

        except Exception as patch_err:
            debug_logger.error(
                f"rank_sweep: failed to update {primary_email}: {patch_err}"
            )
            print(f"[rank_sweep] ERROR updating {primary_email}: {patch_err}")
            stats["errors"] += 1

    debug_logger.info(
        f"=== RANK_SWEEP COMPLETED === "
        f"checked={stats['checked']} updated={stats['updated']} "
        f"skipped={stats['skipped']} errors={stats['errors']}"
    )
    print(
        f"[rank_sweep] Done - checked={stats['checked']}, "
        f"updated={stats['updated']}, skipped={stats['skipped']}, "
        f"errors={stats['errors']}"
    )
    return stats
