# run.py

from dotenv import load_dotenv
load_dotenv()

import os
import sys
import signal
import logging
from __init__ import create_app

# Set global default to INFO
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s"
)

# Silence PyMongo and Google client debug logs
logging.getLogger("pymongo").setLevel(logging.WARNING)
logging.getLogger("googleapiclient").setLevel(logging.WARNING)
logging.getLogger("google_auth_httplib2").setLevel(logging.WARNING)

app = create_app()

def signal_handler(sig, frame):
    # nssm stop sends SIGTERM; ctrl+c sends SIGINT
    print("\n[Shutdown] Received shutdown signal, stopping background threads...")
    from scheduler import stop_scheduler
    stop_scheduler()
    print("[Shutdown] Shutdown complete. Exiting.")
    sys.exit(0)

if __name__ == '__main__':
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    print("[Startup] Signal handlers registered")
    
    port = int(os.environ.get("PORT", 5000))
    # Default to localhost. Set FLASK_HOST=0.0.0.0 when nginx/NSSM fronts the process.
    host = os.environ.get("FLASK_HOST", "127.0.0.1").strip() or "127.0.0.1"
    app.run(host=host, port=port, debug=False)
