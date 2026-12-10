"""bot 內建的網頁控制面板伺服器（aiohttp）。

- 和 discord.py 共用同一個 event loop，控制動作直接呼叫 GuildPlayer，不需處理跨執行緒。
- 即時狀態用 WebSocket（/ws，見 core/hub.py）推送；舊的 REST 輪詢 API 仍保留（MC 插件在用）。
- 登入與權限見 core/webauth.py：本機直接連線不用登入；從外面（通道 / Discord Activity）
  連進來必須先用 Discord 登入，而且要在機器人的語音頻道裡才能操作。
- Discord Activity：在 Discord 語音頻道裡直接開這個網頁面板（見 README「Discord Activity」）。
"""

import asyncio
import collections
import math
import os
import secrets
import time
from urllib.parse import urlencode, urlparse

import aiohttp
from aiohttp import web

from core import bindings, quizgen, quizrules, quizstore, settings, updater, webauth
from core.hub import Hub
from core.player import Track, search_youtube, is_collection, fetch_collection

WEB_DIR = os.path.join(os.path.dirname(__file__), "web")
HOST = os.environ.get("WEB_HOST", "127.0.0.1")
PORT = int(os.environ.get("WEB_PORT", "8080"))

# ---- Discord OAuth2 登入 ---------------------------------------------------
# 需在 Discord Developer Portal → OAuth2 設定 client secret，
# 並把 OAUTH_REDIRECT 加進 Redirects 清單。
CLIENT_ID = os.environ.get("DISCORD_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("DISCORD_CLIENT_SECRET", "")
OAUTH_REDIRECT = os.environ.get("OAUTH_REDIRECT", f"http://localhost:{PORT}/auth/callback")
DISCORD_API = "https://discord.com/api"

_states = {}     # oauth state -> 建立時間（防 CSRF）

# ---- Ping 折線圖：背景取樣 gateway 心跳延遲，保留近 10 分鐘 -----------------
PING_WINDOW_SECONDS = 600    # 折線圖時間長度（10 分鐘）
PING_SAMPLE_SECONDS = 2      # 取樣間隔
_ping_history = collections.deque()   # 內容為 (epoch_seconds, latency_ms)

# ---- 圖片代理：Discord Activity 內不能直接載入外部圖片（CSP），改由 bot 轉送 --------
IMG_HOSTS = {
    "i.ytimg.com", "i9.ytimg.com", "yt3.ggpht.com", "yt3.googleusercontent.com",
    "lh3.googleusercontent.com", "cdn.discordapp.com", "media.discordapp.net",
    "i.scdn.co", "mosaic.scdn.co", "image-cdn-ak.spotifycdn.com", "image-cdn-fa.spotifycdn.com",
}
IMG_MAX_BYTES = 4 * 1024 * 1024
IMG_CACHE_ITEMS = 300
_img_cache = collections.OrderedDict()   # url -> (content_type, bytes)

_NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate"}


async def _ping_sampler(bot):
    """背景任務：每隔幾秒記錄一次延遲，並修剪掉超過 10 分鐘的舊資料。"""
    while True:
        try:
            lat = bot.latency
            if lat is not None and math.isfinite(lat):
                now = time.time()
                _ping_history.append((now, round(lat * 1000)))
                cutoff = now - PING_WINDOW_SECONDS
                while _ping_history and _ping_history[0][0] < cutoff:
                    _ping_history.popleft()
        except Exception:
            pass
        await asyncio.sleep(PING_SAMPLE_SECONDS)


def _current_ping(bot):
    lat = bot.latency
    return round(lat * 1000) if (lat is not None and math.isfinite(lat)) else None


def _snapshot(bot, player):
    """把一個 GuildPlayer 的狀態序列化成 JSON 可傳的 dict。"""
    vc = player.voice
    chan = vc.channel if vc else None

    listeners = []
    if chan:
        for m in chan.members:
            if not m.bot:
                listeners.append({
                    "name": m.display_name,
                    "avatar": str(m.display_avatar.url),
                })

    tracks = [{
        "title": t.title,
        "artist": t.uploader,
        "duration": t.duration or 0,
        "requester": t.requester_name,
        "requesterAvatar": t.requester_avatar,
        "thumbnail": t.thumbnail,
        "url": t.webpage_url,
    } for t in player.tracks]

    return {
        "connected": bool(vc and vc.is_connected()),
        "guildId": str(player.guild.id),
        "guildName": player.guild.name,
        "channel": chan.name if chan else None,
        "latency": _current_ping(bot) or 0,
        "playing": bool(vc and vc.is_playing()),
        "paused": bool(vc and vc.is_paused()),
        "index": player.index,
        "position": round(player.position(), 2),
        "volume": player.volume,
        "loopMode": player.loop_mode,
        "shuffle": player.shuffle,
        "autoplay": player.autoplay,
        "downloading": player.downloading,
        "tracks": tracks,
        "listeners": listeners,
    }


EMPTY_STATE = {"connected": False, "tracks": [], "listeners": []}


def _err(msg, status=400, **extra):
    return web.json_response({"ok": False, "error": msg, **extra}, status=status)


def create_app(bot, cog):
    """cog: Music cog 實例，提供 players / 綁定 / 加入語音等能力。"""
    routes = web.RouteTableDef()

    def _player(guild_id):
        try:
            return cog.players.get(int(guild_id))
        except (TypeError, ValueError):
            return None

    def _guild(guild_id):
        try:
            return bot.get_guild(int(guild_id))
        except (TypeError, ValueError):
            return None

    # ---- 靜態頁面 / 腳本：網址 → web/ 底下的檔名 ---------------------------------
    _static = {
        "/": "index.html", "/app.js": "app.js",
        "/quiz": "quiz.html", "/quiz.js": "quiz.js",
        "/admin": "admin.html", "/admin.js": "admin.js",
        "/hub.js": "hub.js", "/activity.js": "activity.js",
    }

    def _serve(fname, headers=_NO_CACHE):
        path = os.path.join(WEB_DIR, fname)

        async def handler(request):
            return web.FileResponse(path, headers=headers)
        return handler

    for url, fname in _static.items():
        routes.get(url)(_serve(fname))
    # 打包好的 Discord Embedded App SDK（第三方、不常變動，可快取）
    routes.get("/vendor/discord-sdk.js")(
        _serve(os.path.join("vendor", "discord-sdk.js"), {"Cache-Control": "public, max-age=86400"}))

    # ---- 身分 / 權限 --------------------------------------------------------------
    def _ident(request, token=None):
        """取得操作者的 Discord ID：先看網頁登入 session，再看 MC 綁定 token。"""
        u = webauth.session_user(request)
        if u:
            return u["id"]
        t = (token or "").strip()
        return bindings.get_discord_id(t) if t else None

    def _actor(request, token=None):
        u = webauth.session_user(request)
        return webauth.Actor(webauth.is_local(request), _ident(request, token),
                             u["name"] if u else None)

    def _login_required():
        return _err("請先用 Discord 登入", 401, login=True)

    async def _check_view(actor, gid):
        guild = _guild(gid)
        if not guild:
            return _err("找不到伺服器", 404)
        if not await webauth.can_view(bot, actor, guild):
            return _login_required() if not actor.uid else _err("你不是這個伺服器的成員", 403)
        return None

    async def _check_control(actor, gid):
        guild = _guild(gid)
        if not guild:
            return _err("找不到伺服器", 404)
        msg = await webauth.control_error(bot, actor, guild)
        if msg:
            return _login_required() if not actor.uid and not actor.local else _err(msg, 403)
        return None

    async def _is_admin(actor):
        """本機信任，或機器人擁有者。"""
        return actor.local or await webauth.is_owner(bot, actor.uid)

    async def _visible_guilds(actor):
        out = []
        for gid, p in list(cog.players.items()):
            if actor.local or (actor.uid and await webauth.can_view(bot, actor, p.guild)):
                out.append({"id": str(gid), "name": p.guild.name, "connected": bool(p.voice)})
        return out

    async def _json(request):
        try:
            data = await request.json()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    # ---- Discord OAuth2 登入（瀏覽器）------------------------------------------------
    @routes.get("/auth/login")
    async def auth_login(request):
        if not (CLIENT_ID and CLIENT_SECRET):
            return web.Response(
                text="尚未設定 DISCORD_CLIENT_ID / DISCORD_CLIENT_SECRET，無法使用 Discord 登入。",
                status=500)
        state = secrets.token_urlsafe(16)
        _states[state] = time.time()
        for s, ts in list(_states.items()):    # 清掉過期 state
            if time.time() - ts > 600:
                _states.pop(s, None)
        q = urlencode({
            "client_id": CLIENT_ID, "redirect_uri": OAUTH_REDIRECT,
            "response_type": "code", "scope": "identify", "state": state,
        })
        return web.HTTPFound(f"https://discord.com/oauth2/authorize?{q}")

    async def _exchange_code(code, redirect_uri=None):
        """授權碼 → (access_token, user dict)。Activity 的授權碼不需要 redirect_uri。"""
        data = {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                "grant_type": "authorization_code", "code": code}
        if redirect_uri:
            data["redirect_uri"] = redirect_uri
        http = request_http()
        async with http.post(f"{DISCORD_API}/oauth2/token", data=data) as r:
            tok = await r.json(content_type=None)
        access = tok.get("access_token")
        if not access:
            raise RuntimeError(f"取得權杖失敗：{tok.get('error_description') or tok.get('error') or tok}")
        async with http.get(f"{DISCORD_API}/users/@me",
                            headers={"Authorization": f"Bearer {access}"}) as r:
            user = await r.json(content_type=None)
        if not user.get("id"):
            raise RuntimeError("讀取 Discord 使用者資料失敗")
        return access, user

    def _user_fields(user):
        uid = str(user.get("id"))
        name = user.get("global_name") or user.get("username") or "Discord 使用者"
        av = user.get("avatar")
        avatar = (f"https://cdn.discordapp.com/avatars/{uid}/{av}.png" if av
                  else "https://cdn.discordapp.com/embed/avatars/0.png")
        return uid, name, avatar

    @routes.get("/auth/callback")
    async def auth_callback(request):
        code = request.query.get("code")
        state = request.query.get("state")
        if not code or state not in _states:
            return web.Response(text="登入驗證失敗（state 不符或缺少授權碼）。", status=400)
        _states.pop(state, None)
        try:
            _access, user = await _exchange_code(code, OAUTH_REDIRECT)
        except Exception as e:
            return web.Response(text=f"登入失敗：{e}", status=400)
        uid, name, avatar = _user_fields(user)
        sid = webauth.create_session(uid, name, avatar)
        resp = web.HTTPFound("/")
        resp.set_cookie(webauth.COOKIE, sid, max_age=webauth.SESSION_TTL,
                        httponly=True, samesite="Lax")
        return resp

    @routes.post("/auth/logout")
    async def auth_logout(request):
        webauth.drop_session(webauth.request_sid(request))
        resp = web.json_response({"ok": True})
        resp.del_cookie(webauth.COOKIE)
        return resp

    @routes.get("/api/me")
    async def api_me(request):
        local = webauth.is_local(request)
        base = {"local": local, "authRequired": not local,
                "oauthReady": bool(CLIENT_ID and CLIENT_SECRET)}
        u = webauth.session_user(request)
        if not u:
            return web.json_response({"loggedIn": False, **base})
        return web.json_response({
            "loggedIn": True, "id": u["id"], "name": u["name"], "avatar": u["avatar"],
            "isOwner": await webauth.is_owner(bot, u["id"]), **base,
        })

    # ---- Discord Activity 登入（在 Discord 裡開網頁面板）------------------------------
    @routes.get("/api/activity/config")
    async def activity_config(request):
        return web.json_response({"clientId": CLIENT_ID, "enabled": bool(CLIENT_ID and CLIENT_SECRET)})

    @routes.post("/api/activity/token")
    async def activity_token(request):
        if not (CLIENT_ID and CLIENT_SECRET):
            return _err("伺服器尚未設定 DISCORD_CLIENT_ID / DISCORD_CLIENT_SECRET", 500)
        code = ((await _json(request)).get("code") or "").strip()
        if not code:
            return _err("缺少授權碼")
        try:
            access, user = await _exchange_code(code)
        except Exception as e:
            return _err(str(e), 400)
        uid, name, avatar = _user_fields(user)
        sid = webauth.create_session(uid, name, avatar)
        return web.json_response({"ok": True, "sid": sid, "access_token": access,
                                  "user": {"id": uid, "name": name, "avatar": avatar}})

    # ---- 圖片代理 -------------------------------------------------------------------
    @routes.get("/api/img")
    async def img_proxy(request):
        u = request.query.get("u", "")
        try:
            parsed = urlparse(u)
        except ValueError:
            return _err("bad url")
        if parsed.scheme not in ("http", "https") or parsed.hostname not in IMG_HOSTS:
            return _err("不允許的圖片來源", 403)
        hit = _img_cache.get(u)
        if hit:
            _img_cache.move_to_end(u)
            ctype, body = hit
        else:
            try:
                async with request_http().get(u, allow_redirects=False,
                                              timeout=aiohttp.ClientTimeout(total=10)) as r:
                    ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
                    if r.status != 200 or not ctype.startswith("image/"):
                        return _err("讀取圖片失敗", 502)
                    body = await r.content.read(IMG_MAX_BYTES + 1)
            except Exception:
                return _err("讀取圖片失敗", 502)
            if len(body) > IMG_MAX_BYTES:
                return _err("圖片太大", 502)
            _img_cache[u] = (ctype, body)
            while len(_img_cache) > IMG_CACHE_ITEMS:
                _img_cache.popitem(last=False)
        return web.Response(body=body, content_type=ctype,
                            headers={"Cache-Control": "public, max-age=86400"})

    # ---- 機器人設定（更改限擁有者或本機）--------------------------------------------
    @routes.get("/api/settings")
    async def settings_get(request):
        return web.json_response(settings.all())

    @routes.post("/api/settings")
    async def settings_set(request):
        body = await _json(request)
        actor = _actor(request, body.get("token"))
        if not await _is_admin(actor):
            return _err("只有機器人擁有者能更改設定（請先用擁有者的 Discord 帳號登入）", 403)
        for key in ("idle_leave_seconds", "alone_leave_seconds"):
            if body.get(key) is not None:
                settings.set(key, body[key])
        return web.json_response({"ok": True, "settings": settings.all()})

    # ---- yt-dlp 版本 / 更新 ------------------------------------------------------------
    @routes.get("/api/ytdlp")
    async def ytdlp_status(request):
        admin = await _is_admin(_actor(request))
        return web.json_response({**updater.public_status(include_log=admin), "canUpdate": admin})

    @routes.post("/api/ytdlp/check")
    async def ytdlp_check(request):
        if not await _is_admin(_actor(request)):
            return _err("只有機器人擁有者能操作", 403)
        await updater.check()
        return web.json_response({"ok": True, **updater.public_status(include_log=True)})

    @routes.post("/api/ytdlp/update")
    async def ytdlp_update(request):
        if not await _is_admin(_actor(request)):
            return _err("只有機器人擁有者能操作", 403)
        ok, msg = await updater.update()
        return web.json_response({"ok": ok, "message": msg, **updater.public_status(include_log=True)})

    # ---- 猜歌 -------------------------------------------------------------
    def _quiz():
        return bot.get_cog("Quiz")

    @routes.get("/api/quiz/lists")
    async def quiz_lists(request):
        if not _actor(request).known:
            return _login_required()
        return web.json_response([
            {"name": n, "count": len(quizstore.get(n) or [])}
            for n in quizstore.list_names()
        ])

    @routes.get("/api/quiz/list")
    async def quiz_list_one(request):
        if not _actor(request).known:
            return _login_required()
        name = request.query.get("name", "")
        return web.json_response({"name": name, "entries": quizstore.get(name) or []})

    @routes.post("/api/quiz/save")
    async def quiz_save(request):
        body = await _json(request)
        if not _actor(request, body.get("token")).known:
            return _login_required()
        name = (body.get("name") or "").strip()
        entries = quizstore.parse_entries(body.get("text") or "")
        if not name or not entries:
            return _err("名稱或清單內容無效")
        quizstore.save(name, entries)
        return web.json_response({"ok": True, "count": len(entries)})

    @routes.post("/api/quiz/delete")
    async def quiz_delete(request):
        body = await _json(request)
        if not await _is_admin(_actor(request, body.get("token"))):
            return _err("只有機器人擁有者能刪除清單", 403)
        return web.json_response({"ok": quizstore.delete((body.get("name") or "").strip())})

    @routes.post("/api/quiz/import")
    async def quiz_import(request):
        body = await _json(request)
        if not _actor(request, body.get("token")).known:
            return _login_required()
        url = (body.get("url") or "").strip()
        if not url:
            return _err("缺少播放清單連結")
        limit = body.get("limit")
        try:
            title, entries = await bot.loop.run_in_executor(
                None, quizgen.from_playlist, url, int(limit) if limit else None
            )
        except Exception as e:
            return _err(f"解析失敗：{e}")
        if not entries:
            return _err("抓不到任何歌曲（需公開的播放清單連結）")
        name = (body.get("name") or "").strip()
        saved = False
        if name:
            quizstore.save(name, entries)
            saved = True
        return web.json_response({
            "ok": True, "title": title, "count": len(entries),
            "saved": saved, "name": name, "text": quizgen.to_text(title, entries),
        })

    def _quiz_state(gid):
        q = _quiz()
        if not q or not gid:
            return {"active": False, "scoreboard": []}
        return q.get_state(gid)

    @routes.get("/api/quiz/state")
    async def quiz_state(request):
        gid = request.query.get("guild")
        if gid:
            denied = await _check_view(_actor(request), gid)
            if denied:
                return denied
        return web.json_response(_quiz_state(gid))

    @routes.post("/api/quiz/start")
    async def quiz_start(request):
        q = _quiz()
        if not q:
            return _err("猜歌模組未載入", 500)
        body = await _json(request)
        gid = body.get("guild")
        denied = await _check_control(_actor(request, body.get("token")), gid)
        if denied:
            return denied
        name = (body.get("name") or "").strip()
        text = body.get("text") or ""
        entries = quizstore.get(name) if name else quizstore.parse_entries(text)
        if not entries:
            return _err("找不到清單或清單為空")
        try:
            rounds = int(body.get("rounds") or 10)
            options = quizrules.resolve_options(
                body.get("difficulty"), body.get("seconds"), body.get("clip"),
                None if body.get("hint") is None else bool(body.get("hint")))
        except (TypeError, ValueError) as e:
            return _err(f"參數錯誤：{e}")
        ok, msg = await q.start_quiz(gid, entries, rounds, options)
        hub.poke()
        return web.json_response({"ok": ok, "message": msg}, status=200 if ok else 400)

    @routes.post("/api/quiz/stop")
    async def quiz_stop(request):
        q = _quiz()
        body = await _json(request)
        if not q:
            return _err("猜歌模組未載入", 500)
        denied = await _check_control(_actor(request, body.get("token")), body.get("guild"))
        if denied:
            return denied
        ok, msg = await q.stop_quiz(body.get("guild"))
        hub.poke()
        return web.json_response({"ok": ok, "message": msg})

    @routes.post("/api/quiz/guess")
    async def quiz_guess(request):
        q = _quiz()
        body = await _json(request)
        did = _ident(request, body.get("token"))
        if not did:
            return _err("請先用 Discord 登入才能在網頁搶答", 403, login=True)
        if not q:
            return _err("猜歌模組未載入", 500)
        res = await q.web_guess(body.get("guild"), did, body.get("text") or "")
        hub.poke()
        return web.json_response(res)

    # ---- 播放狀態 -------------------------------------------------------------------
    @routes.get("/api/guilds")
    async def guilds(request):
        actor = _actor(request, request.query.get("token"))
        if not actor.known:
            return _login_required()
        return web.json_response(await _visible_guilds(actor))

    @routes.get("/api/state")
    async def state(request):
        gid = request.query.get("guild")
        p = _player(gid) if gid else None
        if not p:
            return web.json_response(EMPTY_STATE)
        denied = await _check_view(_actor(request, request.query.get("token")), gid)
        if denied:
            return denied
        return web.json_response(_snapshot(bot, p))

    @routes.get("/api/ping")
    async def ping_history(request):
        """近 10 分鐘的 gateway 延遲歷史，給網頁畫折線圖。"""
        return web.json_response({
            "current": _current_ping(bot),
            "windowSeconds": PING_WINDOW_SECONDS,
            "history": [{"t": int(t * 1000), "ms": ms} for (t, ms) in _ping_history],
        })

    # ---- 帳號綁定 / 加入語音 ----------------------------------------------
    @routes.post("/api/bind/start")
    async def bind_start(request):
        body = await _json(request)
        token = (body.get("token") or "").strip()
        if not token:
            return web.json_response({"error": "missing token"}, status=400)
        code = bindings.start(token)
        return web.json_response({"code": code, "ttl": bindings.CODE_TTL})

    @routes.get("/api/bind/status")
    async def bind_status(request):
        token = (request.query.get("token") or "").strip()
        rec = bindings.get_record(token) if token else None
        if not rec:
            return web.json_response({"bound": False})
        return web.json_response({
            "bound": True,
            "discordId": rec["discord_id"],
            "discordName": rec.get("discord_name", ""),
        })

    @routes.post("/api/bind/unbind")
    async def bind_unbind(request):
        body = await _json(request)
        token = (body.get("token") or "").strip()
        return web.json_response({"ok": bindings.unbind(token)})

    @routes.get("/api/voice-options")
    async def voice_options(request):
        did = _ident(request, request.query.get("token"))
        if not did:
            return web.json_response({"bound": False, "options": []})
        return web.json_response({"bound": True, "options": cog.voice_options(did)})

    @routes.post("/api/join")
    async def join(request):
        body = await _json(request)
        gid = body.get("guild")
        did = _ident(request, body.get("token"))
        if not did:
            return _err("尚未登入 Discord", 403, login=True)
        try:
            ok, msg = await cog.join_user_voice(gid, did)
        except Exception as e:
            ok, msg = False, f"加入失敗：{e}"
        hub.poke()
        return web.json_response({"ok": ok, "message": msg, "guild": str(gid)})

    # ---- 搜尋 / 控制 ------------------------------------------------------------------
    @routes.post("/api/search")
    async def search(request):
        body = await _json(request)
        if not _actor(request, body.get("token")).known:
            return _login_required()
        query = (body.get("query") or "").strip()
        if not query:
            return web.json_response([])
        try:
            results = await bot.loop.run_in_executor(None, search_youtube, query, 6)
        except Exception as e:
            return web.json_response({"error": f"搜尋失敗：{e}"}, status=502)
        return web.json_response(results)

    @routes.post("/api/action")
    async def action(request):
        body = await _json(request)
        gid = body.get("guild")
        act = body.get("action")
        val = body.get("value")
        p = _player(gid) if gid else None
        if not p:
            return web.json_response({"error": "機器人目前不在這個伺服器的語音頻道"}, status=404)
        denied = await _check_control(_actor(request, body.get("token")), gid)
        if denied:
            return denied
        try:
            return await _do_action(p, act, val)
        except (TypeError, ValueError) as e:
            return web.json_response({"error": f"參數錯誤：{e}"}, status=400)
        except Exception as e:
            return web.json_response({"error": f"操作失敗：{e}"}, status=500)
        finally:
            hub.poke()

    async def _add_one(p, query):
        """解析單曲並加入佇列，回傳歌名（給前端顯示提示）。"""
        try:
            track = await Track.from_query(query, None, bot.loop)
        except IndexError:
            raise RuntimeError("找不到符合的歌曲")
        p.add(track)
        return track.title

    async def _do_action(p, act, val):
        """執行一個控制動作，回傳 JSON 回應（例外交給 action() 處理）。"""
        simple = {   # 動作名稱 → GuildPlayer 方法名稱（無參數）
            "togglePlay": "toggle_play", "skip": "skip", "next": "skip",
            "prev": "prev", "clear": "clear_queue", "loop": "cycle_loop",
            "shuffle": "toggle_shuffle", "autoplay": "toggle_autoplay",
        }
        extra = {}
        query = (val or "").strip() if isinstance(val, str) else ""

        if act in simple:
            getattr(p, simple[act])()
        elif act == "jump":
            p.jump(int(val))
        elif act == "remove":
            p.remove(int(val))
        elif act == "volume":
            p.set_volume(float(val))
        elif act == "seek":
            await p.seek(float(val))
        elif act in ("add", "addOne"):
            if not query:
                return web.json_response({"error": "請輸入歌名或連結"}, status=400)
            if act == "add" and is_collection(query):
                # 是播放清單 / Spotify 專輯歌單 → 回傳清單資訊，讓前端詢問是否整個加入
                title, entries = await bot.loop.run_in_executor(None, fetch_collection, query)
                if entries:
                    return web.json_response({
                        "playlist": {"title": title, "count": len(entries), "url": query}
                    })
                # 抓不到內容就退回當單曲處理
            extra["added"] = await _add_one(p, query)
        elif act == "addPlaylist":
            if query:
                title, entries = await bot.loop.run_in_executor(None, fetch_collection, query)
                if not entries:
                    return web.json_response({"error": "播放清單是空的或無法讀取"}, status=400)
                bot.loop.create_task(p.add_playlist(entries, None))
                extra["addedCount"] = len(entries)
        else:
            return web.json_response({"error": f"未知的動作：{act}"}, status=400)

        await p.update_panel()
        return web.json_response({**_snapshot(bot, p), **extra})

    # ---- WebSocket 即時推送 -------------------------------------------------------------
    def _hub_state(gid):
        p = _player(gid)
        return _snapshot(bot, p) if p else EMPTY_STATE

    def _hub_ping():
        return (_current_ping(bot),
                [{"t": int(t * 1000), "ms": ms} for (t, ms) in _ping_history],
                PING_WINDOW_SECONDS)

    async def _hub_can_view(actor, gid):
        guild = _guild(gid)
        return bool(guild) and await webauth.can_view(bot, actor, guild)

    hub = Hub(state_fn=_hub_state, quiz_fn=_quiz_state, guilds_fn=_visible_guilds,
              ping_fn=_hub_ping, can_view=_hub_can_view)

    @routes.get("/ws")
    async def ws_handler(request):
        return await hub.handle(request, _actor(request))

    # ---- 生命週期 -----------------------------------------------------------------------
    app = web.Application()

    def request_http():
        return app["http"]

    async def _on_startup(app):
        app["http"] = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        app["ping_task"] = asyncio.create_task(_ping_sampler(bot))
        hub.start()

    async def _on_cleanup(app):
        await hub.stop()
        task = app.get("ping_task")
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if app.get("http"):
            await app["http"].close()

    app.add_routes(routes)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    app["hub"] = hub
    return app


async def start_webserver(bot, cog):
    """啟動伺服器，回傳 AppRunner（停止時呼叫 runner.cleanup()）。"""
    app = create_app(bot, cog)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()
    print(f"網頁控制面板已啟動： http://{HOST}:{PORT}")
    if not webauth.TRUST_LOCAL:
        print("（WEB_TRUST_LOCAL=0：所有網頁操作都需要先用 Discord 登入）")
    return runner
