"""Importing anything from tests/ (even from a script, outside pytest) must never reach real storage.

These run before advantagelab.config is imported, and load_dotenv() doesn't override variables that are
already set, so the test helpers (which append picks to a ledger, save stats, ...) stay in memory.
"""

import os

os.environ["USE_FIRESTORE"] = "false"
os.environ["SNAPSHOT_BUCKET"] = ""
