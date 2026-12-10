"""Where snapshots go: local files under data/snapshots/, mirrored to Cloud Storage when SNAPSHOT_BUCKET is set.

Layout (same relative paths locally and under gs://<bucket>/snapshots/):
  raw/<source>/<YYYY-MM-DD>/<sport>/<HHMMSS>_<label>.json.gz         the API response exactly as received
  rows/<source>/date=<YYYY-MM-DD>/<sport>_<HHMMSS>_<label>.jsonl.gz  normalized rows (DuckDB reads these)
Dates and times are UTC. Raw responses are kept so rows can be rebuilt if the normalizer had a bug:
prices that weren't recorded can never be recovered.

The collector's small state file (which pulls are done, credits left) lives next to the snapshots so a
Cloud Run Job and a laptop see the same state: state/collector.json. Results derived from the snapshots
(the scoreboard's baselines) live in derived/.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

from advantagelab import config

log = logging.getLogger("advantagelab.snapshots")
PREFIX = "snapshots"
_bucket = None


def local_root() -> Path:
    return config.DATA_DIR / PREFIX


def bucket():
    global _bucket
    if not config.SNAPSHOT_BUCKET:
        return None
    if _bucket is None or _bucket.name != config.SNAPSHOT_BUCKET:
        from google.cloud import storage

        _bucket = storage.Client(project=config.project_id()).bucket(config.SNAPSHOT_BUCKET)
    return _bucket


def _upload(rel: str, data: bytes, content_type: str) -> bool:
    b = bucket()
    if b is None:
        return False
    blob = b.blob(f"{PREFIX}/{rel}")
    blob.upload_from_string(data, content_type=content_type)
    return True


def _pending_file() -> Path:
    return config.DATA_DIR / "pending_uploads.txt"


def put(rel: str, data: bytes, content_type: str = "application/gzip") -> str:
    """Write locally, then upload. A failed upload is queued and retried on the next run."""
    path = local_root() / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if config.SNAPSHOT_BUCKET:
        try:
            _upload(rel, data, content_type)
        except Exception as exc:  # noqa: BLE001
            log.warning("Upload failed for %s (%s). Will retry next run.", rel, exc.__class__.__name__)
            with _pending_file().open("a", encoding="utf-8") as f:
                f.write(rel + "\n")
    return rel


def retry_pending() -> int:
    """Upload files whose upload failed earlier. Returns how many are still pending."""
    pf = _pending_file()
    if not config.SNAPSHOT_BUCKET or not pf.exists():
        return 0
    still = []
    for rel in dict.fromkeys(pf.read_text(encoding="utf-8").split()):
        path = local_root() / rel
        if not path.exists():
            continue
        try:
            _upload(rel, path.read_bytes(), "application/gzip")
        except Exception:  # noqa: BLE001
            still.append(rel)
    if still:
        pf.write_text("\n".join(still) + "\n", encoding="utf-8")
    else:
        pf.unlink()
    return len(still)


def save(source: str, sport: str, label: str, at: datetime, raw, rows: list[dict]) -> dict:
    at = at.astimezone(timezone.utc)
    day, hms = at.strftime("%Y-%m-%d"), at.strftime("%H%M%S")
    raw_rel = f"raw/{source}/{day}/{sport}/{hms}_{label}.json.gz"
    rows_rel = f"rows/{source}/date={day}/{sport}_{hms}_{label}.jsonl.gz"
    put(raw_rel, gzip.compress(json.dumps(raw, ensure_ascii=False).encode("utf-8")))
    if rows:
        body = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
        put(rows_rel, gzip.compress(body.encode("utf-8")))
    return {"raw": raw_rel, "rows": rows_rel if rows else None, "n_rows": len(rows)}


# --- reading rows back ---------------------------------------------------------------------------------------

_ROWS_NAME = re.compile(r"^(?P<sport>.+?)_(?P<hms>\d{6})_(?P<label>.+)\.jsonl\.gz$")
# Files never change once written, so caching is safe. Bounded: a new Kalshi snapshot lands every 5 minutes, and
# an unbounded cache kept every one of them for the life of the instance. Least recently used files go first.
ROWS_CACHE_MAX_ROWS = 120_000
_rows_cache: "OrderedDict[str, list[dict]]" = OrderedDict()
_rows_lock = threading.Lock()


def list_rows(source: str, day: str, sport: str | None = None, label_prefix: str = "") -> list[dict]:
    """Row files for one UTC day, oldest first: [{rel, sport, hms, label}].

    Reads the bucket when SNAPSHOT_BUCKET is set (the shared, complete copy), otherwise data/snapshots.
    """
    folder = f"rows/{source}/date={day}/"
    b = bucket()
    if b is not None:
        names = [blob.name[len(PREFIX) + 1:] for blob in b.list_blobs(prefix=f"{PREFIX}/{folder}")]
    else:
        root = local_root() / folder
        names = [folder + f.name for f in root.glob("*.jsonl.gz")] if root.exists() else []
    out = []
    for rel in names:
        m = _ROWS_NAME.match(rel.rsplit("/", 1)[-1])
        if not m or (sport and m["sport"] != sport) or not m["label"].startswith(label_prefix):
            continue
        out.append({"rel": rel, "sport": m["sport"], "hms": m["hms"], "label": m["label"]})
    return sorted(out, key=lambda x: (x["hms"], x["rel"]))


def read_rows(rel: str) -> list[dict]:
    b = bucket()
    where = f"gs://{b.name}/{PREFIX}/{rel}" if b is not None else str(local_root() / rel)
    with _rows_lock:
        if where in _rows_cache:
            _rows_cache.move_to_end(where)
            return _rows_cache[where]
    data = b.blob(f"{PREFIX}/{rel}").download_as_bytes() if b is not None else (local_root() / rel).read_bytes()
    rows = [json.loads(line) for line in gzip.decompress(data).decode("utf-8").splitlines() if line.strip()]
    with _rows_lock:
        _rows_cache[where] = rows
        total = sum(len(v) for v in _rows_cache.values())
        while total > ROWS_CACHE_MAX_ROWS and len(_rows_cache) > 1:
            _k, old = _rows_cache.popitem(last=False)
            total -= len(old)
    return rows


# --- small JSON files (collector state, derived results) -----------------------------------------------------

STATE_REL = "state/collector.json"


def load_json(rel: str) -> dict | None:
    """A JSON file from the bucket (the shared copy), else the local copy. None if neither exists."""
    b = bucket()
    if b is not None:
        try:
            blob = b.blob(f"{PREFIX}/{rel}")
            if blob.exists():
                return json.loads(blob.download_as_text())
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not read %s from the bucket (%s). Using the local copy.", rel, exc.__class__.__name__)
    path = local_root() / rel
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def save_json(rel: str, obj: dict) -> None:
    data = json.dumps(obj, indent=1, sort_keys=True).encode("utf-8")
    path = local_root() / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if config.SNAPSHOT_BUCKET:
        try:
            _upload(rel, data, "application/json")
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not save %s to the bucket (%s).", rel, exc.__class__.__name__)


def load_state() -> dict:
    return load_json(STATE_REL) or {}


def save_state(state: dict) -> None:
    save_json(STATE_REL, state)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
