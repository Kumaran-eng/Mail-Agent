from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from .config import ROOT


class JsonStore:
    def __init__(self, path: Path) -> None:
        self.path, self.lock = path, threading.RLock()
        self.path.parent.mkdir(exist_ok=True)
        if not path.exists(): self._write({})
    def _read(self) -> dict[str, Any]:
        try: return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError): return {}
    def _write(self, value: dict[str, Any]) -> None:
        self.path.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    def get(self, key: str, default: Any = None) -> Any:
        with self.lock: return self._read().get(key, default)
    def set(self, key: str, value: Any) -> None:
        with self.lock:
            data = self._read(); data[key] = value; self._write(data)
    def all(self) -> dict[str, Any]:
        with self.lock: return self._read()


memory_store = JsonStore(ROOT / "memory.json")
task_store = JsonStore(ROOT / "tasks.json")

