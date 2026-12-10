"""猜歌清單的解析與儲存（data/quizzes.json）。

每個清單是一串題目，每題：{"url": 影片連結, "song": 歌名, "artist": 歌手}。

支援兩種輸入格式：
  1. JSON：[{"url":..., "song":..., "artist":...}, ...]
  2. 純文字，每行： 連結 | 歌名 | 歌手     （分隔符可用 | 或 Tab）
"""

import json
import os
import re
import threading

_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
_PATH = os.path.join(_DIR, "quizzes.json")
_lock = threading.Lock()


def parse_entries(text):
    """把使用者提供的清單文字解析成 [{url, song, artist}, ...]。"""
    text = (text or "").strip()
    entries = []
    if not text:
        return entries

    if text[0] in "[{":
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("entries") or data.get("songs") or []
        for d in data:
            url = (d.get("url") or d.get("link") or "").strip()
            song = (d.get("song") or d.get("title") or d.get("name") or "").strip()
            artist = (d.get("artist") or d.get("singer") or "").strip()
            if url and song:
                entries.append({"url": url, "song": song, "artist": artist})
        return entries

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"\s*\|\s*|\t", line)
        if len(parts) >= 2 and parts[0].strip():
            entries.append({
                "url": parts[0].strip(),
                "song": parts[1].strip(),
                "artist": parts[2].strip() if len(parts) >= 3 else "",
            })
    return entries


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


def save(name, entries):
    with _lock:
        data = _load()
        data[name] = entries
        _write(data)


def get(name):
    return _load().get(name)


def list_names():
    return sorted(_load().keys())


def delete(name):
    with _lock:
        data = _load()
        if name in data:
            del data[name]
            _write(data)
            return True
        return False
