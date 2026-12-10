"""Discord 帳號綁定。

把外部身分（Minecraft 玩家 = "mc:<uuid>"、網頁 = "web:<clientid>"）對應到
Discord 使用者 ID。流程：

  1. 外部端呼叫 start(token) 取得一組 6 位數代碼。
  2. 使用者在 Discord 用 /bind <代碼> 確認（證明 Discord 身分）。
  3. 之後外部端就能請 bot 加入「該 Discord 使用者正在的語音頻道」。

綁定結果存 data/bindings.json；待確認代碼只放記憶體（重啟即失效）。
"""

import json
import os
import random
import threading
import time

_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
_PATH = os.path.join(_DIR, "bindings.json")
_lock = threading.Lock()

# code -> {"token": str, "expires": float}
_pending = {}
CODE_TTL = 300  # 代碼有效 5 分鐘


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


def start(token):
    """為某個外部身分產生待確認代碼，回傳代碼字串。"""
    # 清掉同一個 token 之前未用的代碼
    for c, p in list(_pending.items()):
        if p["token"] == token or p["expires"] < time.time():
            _pending.pop(c, None)
    code = f"{random.randint(0, 999999):06d}"
    _pending[code] = {"token": token, "expires": time.time() + CODE_TTL}
    return code


def confirm(code, discord_id, discord_name):
    """使用者在 Discord 輸入代碼確認，成功回傳被綁定的 token，否則 None。"""
    p = _pending.get(code)
    if not p or p["expires"] < time.time():
        _pending.pop(code, None)
        return None
    token = p["token"]
    del _pending[code]
    with _lock:
        data = _load()
        data[token] = {"discord_id": str(discord_id), "discord_name": discord_name}
        _write(data)
    return token


def get_record(token):
    """回傳 {"discord_id", "discord_name"} 或 None。"""
    return _load().get(token)


def get_discord_id(token):
    rec = _load().get(token)
    return rec["discord_id"] if rec else None


def unbind(token):
    with _lock:
        data = _load()
        if token in data:
            del data[token]
            _write(data)
            return True
        return False


def unbind_by_discord(discord_id):
    """解除某 Discord 使用者的所有綁定，回傳解除的數量。"""
    did = str(discord_id)
    with _lock:
        data = _load()
        gone = [t for t, r in data.items() if r.get("discord_id") == did]
        for t in gone:
            del data[t]
        if gone:
            _write(data)
        return len(gone)
