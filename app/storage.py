import json
import os
import threading
from pathlib import Path


_FILE_LOCK = threading.RLock()


def read_json(path: Path, default):
    with _FILE_LOCK:
        try:
            if not path.exists():
                return default
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default


def write_json(path: Path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    with _FILE_LOCK:
        temporary.write_text(payload, encoding="utf-8")
        os.replace(temporary, path)
