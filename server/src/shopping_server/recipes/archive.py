"""Raw recipe payload archive under ``{DATA_DIR}/imports/`` (debugging the undocumented Paprika format).

Off unless ``IMPORT_ARCHIVE=true``. Payloads over ``MAX_PAYLOAD_BYTES`` are not kept, nothing is written once the folder
holds ``MAX_TOTAL_BYTES``, and folders older than ``RETENTION_DAYS`` are removed by the periodic maintenance task.
"""

import json
import logging
import re
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

RETENTION_DAYS = 14
MAX_PAYLOAD_BYTES = 5 * 1024 * 1024
MAX_TOTAL_BYTES = 200 * 1024 * 1024


def imports_dir(data_dir: Path) -> Path:
    return data_dir / "imports"


def _safe_name(name: str, index: int) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "_", Path(name or "file").name)[:80].lstrip(".") or "file"
    return f"file{index}-{base}"


def save_payload(
    data_dir: Path,
    *,
    household_id: str,
    now: datetime,
    text: str | None,
    url: str | None,
    files: list[tuple[str, bytes]],
) -> Path | None:
    """Best effort: returns the folder written, or ``None`` (after logging) on any failure or when over a size cap."""
    size = len((text or "").encode()) + len((url or "").encode()) + sum(len(d) for _, d in files)
    if size > MAX_PAYLOAD_BYTES:
        logger.info("Not archiving a %d-byte recipe payload (over the cap)", size)
        return None
    try:
        if archive_size(data_dir) + size > MAX_TOTAL_BYTES:
            logger.warning("Recipe payload archive is full; not archiving")
            return None
        folder = imports_dir(data_dir) / f"{now.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
        folder.mkdir(parents=True, exist_ok=False)
        if text:
            (folder / "text.txt").write_text(text, encoding="utf-8")
        if url:
            (folder / "url.txt").write_text(url, encoding="utf-8")
        for i, (name, data) in enumerate(files):
            (folder / _safe_name(name, i)).write_bytes(data)
        source = "file" if files else "text" if text and text.strip() else "url" if url else "none"
        meta = {"household_id": household_id, "timestamp": now.isoformat(), "source": source}
        (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        return folder
    except Exception:  # noqa: BLE001 - archiving must never break a request
        logger.warning("Could not archive recipe payload", exc_info=True)
        return None


def archive_size(data_dir: Path) -> int:
    root = imports_dir(data_dir)
    if not root.is_dir():
        return 0
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())


def cleanup_old(data_dir: Path, *, max_age_days: int = RETENTION_DAYS, now_ts: float | None = None) -> int:
    """Delete archive folders last modified more than ``max_age_days`` ago; returns how many were removed."""
    removed = 0
    try:
        root = imports_dir(data_dir)
        if not root.is_dir():
            return 0
        cutoff = (time.time() if now_ts is None else now_ts) - max_age_days * 86400
        for child in root.iterdir():
            try:
                if child.is_dir() and child.stat().st_mtime < cutoff:
                    shutil.rmtree(child)
                    removed += 1
            except OSError:
                logger.warning("Could not remove old import folder %s", child, exc_info=True)
    except Exception:  # noqa: BLE001
        logger.warning("Import archive cleanup failed", exc_info=True)
    return removed
