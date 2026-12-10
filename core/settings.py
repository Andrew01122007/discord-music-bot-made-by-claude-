"""可在執行期更改並持久化的機器人設定（data/settings.json）。

預設值來自環境變數；使用者用 /config 或網頁更改後會寫入檔案、覆蓋預設。
"""

import json
import os
import threading

_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
_PATH = os.path.join(_DIR, "settings.json")
_lock = threading.Lock()

# 預設值（也定義了合法範圍，給 set() 夾範圍用）
DEFAULTS = {
    "idle_leave_seconds": int(os.environ.get("IDLE_LEAVE_SECONDS", "600")),
    "alone_leave_seconds": int(os.environ.get("ALONE_LEAVE_SECONDS", "60")),
}
RANGES = {
    "idle_leave_seconds": (30, 86400),
    "alone_leave_seconds": (10, 3600),
}


def _load():
    try:
        with open(_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _write(data):
    os.makedirs(_DIR, exist_ok=True)
    tmp = _PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, _PATH)


def all():
    """目前生效的設定（預設 + 已存覆蓋）。"""
    return {**DEFAULTS, **_load()}


def get(key):
    return all().get(key, DEFAULTS.get(key))


def set(key, value):
    """設定一個值（整數型會夾到合法範圍）；回傳實際存入的值。"""
    if key not in DEFAULTS:
        raise KeyError(key)
    value = int(value)
    lo, hi = RANGES.get(key, (None, None))
    if lo is not None:
        value = max(lo, min(hi, value))
    with _lock:
        data = _load()
        data[key] = value
        _write(data)
    return value
