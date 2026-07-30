# D:\cap_google_onboarding\utils\token_cleanup.py

import time
from utils.state import load_state, save_state

def cleanup_expired_tokens(expiration_seconds=604800):  # 7 days default
    state = load_state()
    now = int(time.time())
    expired = []

    for capid, token_info in list(state.get("tokens", {}).items()):
        if token_info.get("timestamp", 0) + expiration_seconds < now:
            expired.append(capid)
            del state["tokens"][capid]

    if expired:
        print(f"Cleaned up expired tokens for CAPIDs: {', '.join(expired)}")
        save_state(state)
    else:
        print("No expired tokens found.")

if __name__ == '__main__':
    cleanup_expired_tokens()
