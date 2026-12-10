"""WebSocket 即時推送：取代網頁每秒輪詢。

網頁連上 /ws 後送出 {"op": "sub", "topics": [...]} 訂閱主題：
  guilds          使用中的伺服器清單
  ping            網路延遲（訂閱時給完整歷史，之後只推新的點）
  state:<guild>   該伺服器的播放狀態
  quiz:<guild>    該伺服器的猜歌狀態

伺服器每 0.5 秒（或收到 poke() 時立即）計算各主題的最新內容，只有「變了」才推送。
播放進度會一直增加，所以 state 的比較不看 position，改看「實際位置和網頁推算的位置
差超過 1.5 秒」（例如跳轉），另外每 15 秒強制同步一次。
"""

import asyncio
import json
import time

from aiohttp import WSMsgType, web

TICK = 0.5
RESYNC_SECONDS = 15
DRIFT_SECONDS = 1.5
SEND_TIMEOUT = 3
MAX_TOPICS = 8


class _Client:
    __slots__ = ("ws", "actor", "topics", "last")

    def __init__(self, ws, actor):
        self.ws = ws
        self.actor = actor
        self.topics = set()
        self.last = {}      # topic -> 比較用資料


class Hub:
    def __init__(self, *, state_fn, quiz_fn, guilds_fn, ping_fn, can_view):
        """state_fn(gid) / quiz_fn(gid) -> dict；guilds_fn(actor) -> list（可為 async）；
        ping_fn() -> (current, history, window)；can_view(actor, gid) -> bool（async）。"""
        self.state_fn = state_fn
        self.quiz_fn = quiz_fn
        self.guilds_fn = guilds_fn
        self.ping_fn = ping_fn
        self.can_view = can_view
        self.clients = set()
        self._wake = asyncio.Event()
        self._task = None

    # ---- 生命週期 ---------------------------------------------------------------
    def start(self):
        if not self._task:
            self._task = asyncio.create_task(self._run())

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for c in list(self.clients):
            await c.ws.close()

    def poke(self):
        """狀態剛改變（例如網頁按了按鈕）→ 下一輪立刻推送，不用等 0.5 秒。"""
        self._wake.set()

    # ---- 連線 -------------------------------------------------------------------
    async def handle(self, request, actor):
        ws = web.WebSocketResponse(heartbeat=25, max_msg_size=64 * 1024)
        await ws.prepare(request)
        client = _Client(ws, actor)
        self.clients.add(client)
        await self._send(client, {"type": "hello", "local": actor.local, "user": actor.uid})
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if data.get("op") == "sub":
                    await self._subscribe(client, data.get("topics") or [])
                elif data.get("op") == "ping":
                    await self._send(client, {"type": "pong"})
        finally:
            self.clients.discard(client)
        return ws

    async def _subscribe(self, client, topics):
        wanted = set()
        for t in [str(t) for t in topics][:MAX_TOPICS]:
            if t in ("guilds", "ping"):
                wanted.add(t)
                continue
            kind, _, gid = t.partition(":")
            if kind not in ("state", "quiz") or not gid.isdigit():
                continue
            if await self.can_view(client.actor, gid):
                wanted.add(t)
            else:
                await self._send(client, {"type": "error", "topic": t,
                                          "error": "沒有權限查看這個伺服器（請先用 Discord 登入）",
                                          "login": not client.actor.known})
        for t in client.topics - wanted:
            client.last.pop(t, None)
        for t in wanted - client.topics:
            client.last.pop(t, None)     # 新訂閱 → 下一輪送完整內容
        client.topics = wanted
        self.poke()

    # ---- 推送迴圈 -----------------------------------------------------------------
    async def _run(self):
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), TICK)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            if not self.clients:
                continue
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[WebSocket 推送錯誤] {type(e).__name__}: {e}")

    async def _tick(self):
        cache = {}
        now = time.monotonic()
        sends = []
        for c in list(self.clients):
            for topic in list(c.topics):
                msg = await self._diff(c, topic, cache, now)
                if msg is not None:
                    sends.append(self._send(c, msg))
        if sends:
            await asyncio.gather(*sends)

    async def _diff(self, c, topic, cache, now):
        """算出這個主題要不要推送給這個連線；要的話回傳訊息。"""
        last = c.last.get(topic)
        if topic == "ping":
            if "ping" not in cache:
                cache["ping"] = self.ping_fn()
            current, history, window = cache["ping"]
            newest = history[-1]["t"] if history else None
            if last is None:
                c.last[topic] = newest
                return {"type": "ping", "current": current, "history": history,
                        "windowSeconds": window}
            if newest != last:
                c.last[topic] = newest
                return {"type": "ping", "current": current, "point": history[-1] if history else None,
                        "windowSeconds": window}
            return None

        if topic == "guilds":   # 依身分過濾，不能共用快取
            data = self.guilds_fn(c.actor)
            if asyncio.iscoroutine(data):
                data = await data
            key = json.dumps(data, ensure_ascii=False, sort_keys=True)
            if key == last:
                return None
            c.last[topic] = key
            return {"type": "guilds", "data": data}

        kind, _, gid = topic.partition(":")
        if topic not in cache:
            data = self.state_fn(gid) if kind == "state" else self.quiz_fn(gid)
            if kind == "state":
                pos = data.get("position", 0) or 0
                running = bool(data.get("playing") and not data.get("paused"))
                key = json.dumps({k: v for k, v in data.items() if k != "position"},
                                 ensure_ascii=False, sort_keys=True)
                cache[topic] = (data, key, pos, running)
            else:
                cache[topic] = (data, json.dumps(data, ensure_ascii=False, sort_keys=True), 0, False)
        data, key, pos, running = cache[topic]

        if kind == "state" and last is not None:
            last_key, last_pos, last_t, last_running = last
            expected = last_pos + ((now - last_t) if last_running else 0)
            if (key == last_key and abs(pos - expected) < DRIFT_SECONDS
                    and now - last_t < RESYNC_SECONDS):
                return None
        elif last is not None and key == last:
            return None

        c.last[topic] = (key, pos, now, running) if kind == "state" else key
        return {"type": kind, "guild": gid, "data": data}

    async def _send(self, c, msg):
        if c.ws.closed:
            self.clients.discard(c)
            return
        try:
            await asyncio.wait_for(c.ws.send_str(json.dumps(msg, ensure_ascii=False)), SEND_TIMEOUT)
        except Exception:
            self.clients.discard(c)
            try:
                await c.ws.close()
            except Exception:
                pass
