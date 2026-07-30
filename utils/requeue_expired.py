# utils/requeue_expired.py

import time
from datetime import datetime, timedelta
from utils.db import get_db
from utils.tokens import _load_tokens

def requeue_expired_users(timeout_seconds=604800):  # 7 days  
    """
    Mark expired TOS users as TOS_EXPIRED instead of moving back to unmatched.
    Also handles old JSON state system for backward compatibility.
    """
    # Handle MongoDB users first
    db = get_db()
    expired_count = 0
    
    # Find users with PENDING_TOS status older than timeout
    timeout_date = datetime.utcnow() - timedelta(seconds=timeout_seconds)
    
    expired_users = list(db.pending_members.find({
        "status": "PENDING_TOS",
        "tos_sent_at": {"$lt": timeout_date}
    }))
    
    for user in expired_users:
        capid = user["CAPID"]
        automated = user.get("automated_provisioning", False)
        
        # Set to TOS_EXPIRED status
        db.pending_members.update_one(
            {"CAPID": capid},
            {"$set": {
                "status": "TOS_EXPIRED",
                "expired_at": datetime.utcnow()
            }}
        )
        expired_count += 1
        print(f"[TOS Expiry] Marked CAPID {capid} as TOS_EXPIRED (automated: {automated})")
    
    # Also check token expiration for additional cleanup
    tokens = _load_tokens()
    token_expired_count = 0
    
    now = datetime.utcnow()
    for token, token_data in list(tokens.items()):
        if token_data.get('purpose') == 'TOS':
            try:
                expires = datetime.fromisoformat(token_data['expires'])
                if now > expires:
                    # Token is expired, find corresponding user and mark as expired
                    capid = token_data.get('CAPID')
                    if capid:
                        # Check if user is still PENDING_TOS and hasn't been sent TOS recently
                        user = db.pending_members.find_one({"CAPID": capid, "status": "PENDING_TOS"})
                        if user:
                            # Don't mark as expired if TOS was sent recently (after this token was created)
                            token_created = datetime.fromisoformat(token_data.get('created', ''))
                            user_tos_sent = user.get('tos_sent_at')
                            
                            if user_tos_sent and user_tos_sent > token_created:
                                print(f"[Token Expiry] Skipping CAPID {capid} - newer TOS sent at {user_tos_sent}")
                                continue
                            
                            db.pending_members.update_one(
                                {"CAPID": capid},
                                {"$set": {
                                    "status": "TOS_EXPIRED",
                                    "expired_at": datetime.utcnow()
                                }}
                            )
                            token_expired_count += 1
                            print(f"[Token Expiry] Marked CAPID {capid} as TOS_EXPIRED")
            except (ValueError, KeyError) as e:
                print(f"[Token Expiry] Error processing token {token}: {e}")
    
    total_expired = expired_count + token_expired_count
    if total_expired > 0:
        print(f"Marked {total_expired} TOS users as expired ({expired_count} by date, {token_expired_count} by token)")
    else:
        print("No expired TOS users found.")
        
    # Legacy JSON state handling for backward compatibility
    try:
        from utils.state import load_state, save_state
        state = load_state()
        json_requeued = []
        
        tokens = state.get("tokens", {})
        for capid in list(tokens):
            token_data = tokens[capid]
            if token_data['timestamp'] + timeout_seconds < time.time():
                json_requeued.append(capid)
                # Instead of requeueing, mark as expired in MongoDB if exists
                user = db.pending_members.find_one({"CAPID": capid})
                if user and user.get("status") == "PENDING_TOS":
                    db.pending_members.update_one(
                        {"CAPID": capid},
                        {"$set": {
                            "status": "TOS_EXPIRED",
                            "expired_at": datetime.utcnow()
                        }}
                    )
                del tokens[capid]
        
        if json_requeued:
            print(f"Legacy: Processed {len(json_requeued)} expired JSON tokens")
            save_state(state)
    except Exception as e:
        print(f"Legacy JSON processing error: {e}")

if __name__ == '__main__':
    requeue_expired_users()
