"""網頁 / Discord Activity 的登入與權限。

身分來源（依序）：
  1. 登入 session：瀏覽器用 cookie「hb_session」；Discord Activity 內 cookie 常被擋，
     改用 Authorization: Bearer <sid>（WebSocket 則用 ?sid=）
  2. Minecraft 綁定 token（body/query 的 token，給 mcplugin / fabricmod 用）

「本機信任」：從 127.0.0.1 直接連進來、而且沒有經過反向代理/通道（沒有 X-Forwarded-For、
Cf-Connecting-Ip… 這些標頭）的請求，視為在這台電腦上操作，不需要登入（與舊版行為相同）。
透過 cloudflared / ngrok / Discord Activity 從外面連進來的請求一定會帶這些標頭，
所以一律要先用 Discord 登入，並且：
  - 看狀態：必須是該伺服器的成員
  - 操作播放：必須和機器人在同一個語音頻道（或有「管理伺服器」權限、或是機器人擁有者）

若你用的反向代理不會加 X-Forwarded-For，請設 WEB_TRUST_LOCAL=0 關閉本機信任。
"""

import ipaddress
import os
import secrets
import time

import discord

SESSION_TTL = 30 * 24 * 3600   # 登入狀態保留 30 天
COOKIE = "hb_session"
TRUST_LOCAL = os.environ.get("WEB_TRUST_LOCAL", "1").lower() not in ("0", "false", "no", "off")

_FORWARD_HEADERS = (
    "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Real-IP",
    "Forwarded", "Cf-Connecting-Ip", "True-Client-IP",
)

_sessions = {}   # sid -> {"id","name","avatar","ts"}


# ---- session ----------------------------------------------------------------
def create_session(user_id, name, avatar):
    sid = secrets.token_urlsafe(24)
    _sessions[sid] = {"id": str(user_id), "name": name, "avatar": avatar, "ts": time.time()}
    _prune()
    return sid


def drop_session(sid):
    if sid:
        _sessions.pop(sid, None)


def _prune():
    now = time.time()
    for sid, s in list(_sessions.items()):
        if now - s["ts"] > SESSION_TTL:
            _sessions.pop(sid, None)


def request_sid(request):
    sid = request.cookies.get(COOKIE)
    if sid:
        return sid
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return request.query.get("sid") if request.path == "/ws" else None


def session_user(request):
    sid = request_sid(request)
    s = _sessions.get(sid) if sid else None
    if s and time.time() - s["ts"] > SESSION_TTL:
        _sessions.pop(sid, None)
        return None
    return s


def is_local(request):
    """直接從本機連進來（沒經過任何代理/通道）的請求。"""
    if not TRUST_LOCAL:
        return False
    try:
        if not ipaddress.ip_address(request.remote or "").is_loopback:
            return False
    except ValueError:
        return False
    return not any(h in request.headers for h in _FORWARD_HEADERS)


# ---- 權限 -------------------------------------------------------------------
class Actor:
    """這次請求是誰。local=本機信任；uid=Discord 使用者 ID（字串）或 None。"""

    __slots__ = ("local", "uid", "name")

    def __init__(self, local, uid, name=None):
        self.local = local
        self.uid = uid
        self.name = name

    @property
    def known(self):
        return self.local or bool(self.uid)


def _member(guild, uid):
    try:
        return guild.get_member(int(uid)) if guild and uid else None
    except (TypeError, ValueError):
        return None


async def is_owner(bot, uid):
    if not uid:
        return False
    try:
        return await bot.is_owner(discord.Object(id=int(uid)))
    except (TypeError, ValueError):
        return False


async def can_view(bot, actor, guild):
    """能不能看這個伺服器的播放狀態。"""
    if actor.local:
        return True
    if not actor.uid or not guild:
        return False
    return bool(_member(guild, actor.uid)) or await is_owner(bot, actor.uid)


async def control_error(bot, actor, guild):
    """能不能操作這個伺服器的播放；可以回傳 None，不行回傳錯誤訊息。"""
    if actor.local:
        return None
    if not actor.uid:
        return "請先用 Discord 登入"
    if await is_owner(bot, actor.uid):
        return None
    m = _member(guild, actor.uid)
    if not m:
        return "你不是這個伺服器的成員"
    if m.guild_permissions.manage_guild:
        return None
    vc = guild.voice_client
    if not vc or not vc.channel:          # 機器人沒在播放 → 成員都可以操作
        return None
    if m.voice and m.voice.channel and m.voice.channel.id == vc.channel.id:
        return None
    return f"你要在機器人所在的語音頻道（{vc.channel.name}）裡才能操作"
