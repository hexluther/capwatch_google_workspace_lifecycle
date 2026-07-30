# data/load_ignored.py

from utils.member_lists import get_ignored_capids


def load_ignored_capids():
    """CAPIDs excluded from sync and provisioning."""
    return get_ignored_capids()
