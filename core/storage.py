"""每位使用者的具名播放清單，存成本機 JSON（data/playlists.json）。

結構：{ "<user_id>": { "<清單名稱>": [ {"title": ..., "url": ...}, ... ] } }
所有存取都在 bot 的 event loop 執行緒，檔案小，直接同步讀寫即可。
"""

import json
import os
import threading

_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
_PATH = os.path.join(_DIR, "playlists.json")
_lock = threading.Lock()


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
    os.replace(tmp, _PATH)   # 原子替換，避免寫一半壞檔


def list_names(user_id):
    """回傳該使用者所有清單名稱（已排序）。"""
    return sorted((_load().get(str(user_id)) or {}).keys())


def get(user_id, name):
    """回傳清單內容 [{title,url}, ...]，找不到回傳 None。"""
    return (_load().get(str(user_id)) or {}).get(name)


def save(user_id, name, entries):
    """新增或覆蓋一個清單。"""
    with _lock:
        data = _load()
        data.setdefault(str(user_id), {})[name] = entries
        _write(data)


def delete(user_id, name):
    """刪除一個清單，成功回傳 True。"""
    with _lock:
        data = _load()
        user = data.get(str(user_id)) or {}
        if name in user:
            del user[name]
            data[str(user_id)] = user
            _write(data)
            return True
        return False
