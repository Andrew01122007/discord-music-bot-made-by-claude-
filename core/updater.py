"""yt-dlp 新版偵測與更新。

YouTube 經常改版，yt-dlp 太舊就會播放失敗（例如 403）。這個模組會：
  - 啟動後與每 12 小時到 PyPI 檢查一次 yt-dlp 最新版本
  - 有新版時私訊機器人擁有者（同一個版本只通知一次）
  - 提供「立即更新」：用目前的 Python 執行 pip install -U yt-dlp（更新後需重新啟動 bot）

環境變數：
  YTDLP_UPDATE_CHECK=0   關閉自動檢查
  YTDLP_NOTIFY_OWNER=0   有新版時不要私訊擁有者
"""

import asyncio
import importlib.metadata
import json
import os
import re
import sys
import time

import aiohttp
import yt_dlp

PACKAGE = "yt-dlp"
PYPI_URL = "https://pypi.org/pypi/yt-dlp/json"
CHECK_INTERVAL = 12 * 3600
PIP_TIMEOUT = 300

CHECK_ENABLED = os.environ.get("YTDLP_UPDATE_CHECK", "1").lower() not in ("0", "false", "no", "off")
NOTIFY_OWNER = os.environ.get("YTDLP_NOTIFY_OWNER", "1").lower() not in ("0", "false", "no", "off")

_DATA = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "updater.json")

RUNNING_VERSION = getattr(getattr(yt_dlp, "version", None), "__version__", "") or "?"

status = {
    "package": PACKAGE,
    "running": RUNNING_VERSION,     # 這個 bot 程序目前載入的版本
    "installed": RUNNING_VERSION,   # 硬碟上安裝的版本（更新後會變，重啟才生效）
    "latest": None,
    "outdated": False,
    "checkedAt": None,
    "error": None,
    "updating": False,
    "restartRequired": False,
    "log": "",
}
_lock = asyncio.Lock()


def vtuple(v):
    """'2026.11.23' → (2026, 11, 23)；'2026.11.23.1' 也可比較。"""
    return tuple(int(x) for x in re.findall(r"\d+", v or ""))


def is_newer(latest, current):
    return bool(latest) and vtuple(latest) > vtuple(current)


def _installed_version():
    try:
        return importlib.metadata.version(PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        return RUNNING_VERSION


def _refresh_flags():
    status["installed"] = _installed_version()
    status["outdated"] = is_newer(status["latest"], status["installed"])
    status["restartRequired"] = vtuple(status["installed"]) != vtuple(status["running"])


def public_status(include_log=False):
    s = {k: v for k, v in status.items() if k != "log"}
    if include_log:
        s["log"] = status["log"]
    return s


async def check():
    """到 PyPI 查最新版本，回傳 status。"""
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(PYPI_URL, headers={"Accept": "application/json"}) as r:
                r.raise_for_status()
                data = await r.json()
        status["latest"] = data["info"]["version"]
        status["error"] = None
    except Exception as e:
        status["error"] = f"檢查失敗：{type(e).__name__}: {e}"
    status["checkedAt"] = int(time.time())
    _refresh_flags()
    return status


async def update():
    """執行 pip install -U yt-dlp。回傳 (成功?, 訊息)。同時間只會跑一個。"""
    if _lock.locked():
        return False, "已經在更新中，請稍候"
    async with _lock:
        status["updating"] = True
        status["log"] = ""
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "pip", "install", "-U", "--disable-pip-version-check", PACKAGE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), PIP_TIMEOUT)
            except asyncio.TimeoutError:
                proc.kill()
                return False, f"pip 執行超過 {PIP_TIMEOUT} 秒，已中止"
            text = out.decode("utf-8", "replace")
            status["log"] = text[-4000:]
            _refresh_flags()
            if proc.returncode != 0:
                return False, f"pip 失敗（代碼 {proc.returncode}），詳細內容見記錄"
            if status["restartRequired"]:
                return True, (f"已安裝 yt-dlp {status['installed']}，"
                              f"請重新啟動 bot 才會生效（目前執行中 {status['running']}）")
            return True, f"已是最新版 {status['installed']}"
        except Exception as e:
            status["log"] += f"\n{type(e).__name__}: {e}"
            return False, f"更新失敗：{e}"
        finally:
            status["updating"] = False


# ---- 背景檢查 + 通知擁有者 ------------------------------------------------------
def _load_notified():
    try:
        with open(_DATA, encoding="utf-8") as f:
            return json.load(f).get("notified")
    except (OSError, ValueError):
        return None


def _save_notified(version):
    os.makedirs(os.path.dirname(_DATA), exist_ok=True)
    tmp = _DATA + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"notified": version}, f)
    os.replace(tmp, _DATA)


async def owners(bot):
    app = await bot.application_info()
    if app.team:
        return [m for m in app.team.members]
    return [app.owner] if app.owner else []


async def _notify(bot):
    latest = status["latest"]
    msg = (f"⬆️ **yt-dlp 有新版本**：{latest}（目前 {status['installed']}）\n"
           f"YouTube 改版時舊版常會播放失敗，建議更新。\n"
           f"用 `/config ytdlp` 或網頁 Admin 頁按「立即更新」，更新後重新啟動 bot。")
    print(f"[yt-dlp] 有新版本 {latest}（目前 {status['installed']}）")
    if not NOTIFY_OWNER:
        return
    for user in await owners(bot):
        try:
            await user.send(msg)
        except Exception as e:
            print(f"[yt-dlp] 無法私訊擁有者 {user}: {e}")


async def watch(bot):
    """背景任務：定期檢查，有新版就通知一次。"""
    if not CHECK_ENABLED:
        return
    await bot.wait_until_ready()
    while True:
        try:
            await check()
            latest = status["latest"]
            if status["outdated"] and latest and latest != _load_notified():
                await _notify(bot)
                _save_notified(latest)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[yt-dlp] 檢查更新錯誤：{type(e).__name__}: {e}")
        await asyncio.sleep(CHECK_INTERVAL)
