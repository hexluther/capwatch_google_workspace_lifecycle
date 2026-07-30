# utils/audit_log.py

import time
import os
from datetime import datetime, timedelta

LOGFILE_LIFESPAN_DAYS = int(os.getenv("LOGFILE_LIFESPAN_DAYS", "14"))


def get_audit_log_file():
    """
    Resolve the audit log path.
    Prefer AUDIT_LOG_FILE; otherwise OUTPUT_DIR/audit.log; otherwise cwd.
    """
    explicit = os.environ.get("AUDIT_LOG_FILE")
    if explicit:
        return explicit
    output_dir = os.getenv("OUTPUT_DIR")
    if output_dir:
        return os.path.join(output_dir, "audit.log")
    return os.path.join(os.getcwd(), "audit.log")


# Backwards-compatible module attribute (prefer get_audit_log_file()).
AUDIT_LOG_FILE = get_audit_log_file()


def log_event(event_type, capid, detail=""):
    path = get_audit_log_file()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    line = f"[{timestamp}] {event_type} - CAPID: {capid} - {detail}\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)


def log_bulk_event(event_type, capids, detail=""):
    for capid in capids:
        log_event(event_type, capid, detail)


def trim_audit_log():
    """
    Remove lines from audit.log whose timestamp is older than LOGFILE_LIFESPAN_DAYS.
    Lines that cannot be parsed are kept (fail-safe).
    """
    path = get_audit_log_file()
    if not os.path.isfile(path):
        return

    cutoff = datetime.utcnow() - timedelta(days=LOGFILE_LIFESPAN_DAYS)
    kept = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                # Lines are formatted: [YYYY-MM-DD HH:MM:SS] ...
                try:
                    ts_str = line[1:20]  # extract between the first [ and ]
                    line_dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
                    if line_dt >= cutoff:
                        kept.append(line)
                except (ValueError, IndexError):
                    kept.append(line)  # unparseable lines are kept

        with open(path, "w", encoding="utf-8") as f:
            f.writelines(kept)
    except Exception as e:
        print(f"[AuditLog] trim_audit_log error: {e}")
