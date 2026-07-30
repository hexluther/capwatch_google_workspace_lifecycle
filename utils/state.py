# utils/state.py
import os, json
from pathlib import Path

STATE_FILE = Path(os.getenv("OUTPUT_DIR")) / "app_state.json"

def load_state():
    if not STATE_FILE.exists():
        # initial structure
        state = {"tokens": {}, "tos_accepted": [], "provisioned": {}}
        save_state(state)
        return state
    return json.loads(STATE_FILE.read_text())

def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2))
