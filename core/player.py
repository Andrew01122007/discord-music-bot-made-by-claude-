"""播放器核心：Track 資料、yt-dlp 解析、每個伺服器的播放器（index 式播放清單）。"""

import asyncio
import glob
import os
import random
import re
import shlex
import shutil
import tempfile
import time
from urllib.parse import urlsplit

import discord
import yt_dlp
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import HTTPError, RequestError
from yt_dlp.utils import parse_http_range

from core import bilibili, settings, spotify


def _find_ffmpeg():
    """找出 ffmpeg 執行檔路徑。

    優先順序：環境變數 FFMPEG_PATH > PATH 中的 ffmpeg > winget 安裝位置。
    找不到回傳 'ffmpeg'（交給 discord.py 自己嘗試）。
    """
    env = os.environ.get("FFMPEG_PATH")
    if env and os.path.isfile(env):
        return env

    found = shutil.which("ffmpeg")
    if found:
        return found

    # winget (Gyan.FFmpeg) 預設安裝位置，版本號會變動，用萬用字元找
    local = os.environ.get("LOCALAPPDATA", "")
    pattern = os.path.join(
        local, "Microsoft", "WinGet", "Packages",
        "Gyan.FFmpeg*", "ffmpeg-*", "bin", "ffmpeg.exe",
    )
    matches = glob.glob(pattern)
    if matches:
        return matches[0]

    return "ffmpeg"  # 最後手段，可能會失敗


FFMPEG_EXECUTABLE = _find_ffmpeg()

# ---- yt-dlp / FFmpeg 設定 --------------------------------------------------
YTDL_OPTS = {
    "format": "bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "source_address": "0.0.0.0",
    "extract_flat": False,
}

# 新版 YouTube 擷取需要 JavaScript runtime 處理播放器挑戰。Node.js 可用時
# 明確交給 yt-dlp 使用；未安裝時仍保留 yt-dlp 自己的降級流程。
if shutil.which("node"):
    YTDL_OPTS["js_runtimes"] = {"node": {}}

# 搜尋用（extract_flat 較快，只取清單不解析串流）
SEARCH_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": "in_playlist",
    "skip_download": True,
}

# 串流輸入設定：斷線自動重連 + 加大輸入佇列，減少網路抖動造成的破音/爆音
FFMPEG_BEFORE = ("-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5 "
                 "-thread_queue_size 1024")
_STREAM_HEADERS = {"accept", "accept-language", "origin", "referer", "sec-fetch-mode", "user-agent"}
_BILIBILI_DOMAINS = ("bilibili.com", "bilibili.tv", "biliintl.com", "b23.tv")
_SOURCE_NAMES = {
    "youtube.com": "YouTube",
    "youtu.be": "YouTube",
    "youtube-nocookie.com": "YouTube",
    **dict.fromkeys(_BILIBILI_DOMAINS, "Bilibili"),
    "soundcloud.com": "SoundCloud",
    "bandcamp.com": "Bandcamp",
    "mixcloud.com": "Mixcloud",
    "twitch.tv": "Twitch",
    "vimeo.com": "Vimeo",
    "dailymotion.com": "Dailymotion",
    "dai.ly": "Dailymotion",
    "tiktok.com": "TikTok",
}

# 閒置自動離開：超過這麼多秒沒有播放音樂就離開語音頻道（可用環境變數覆寫）
IDLE_LEAVE_SECONDS = int(os.environ.get("IDLE_LEAVE_SECONDS", "600"))
# 頻道只剩機器人自己（沒其他人）超過這麼多秒就離開，給點緩衝避免短暫斷線
ALONE_LEAVE_SECONDS = int(os.environ.get("ALONE_LEAVE_SECONDS", "60"))
IDLE_CHECK_INTERVAL = 20   # 每 20 秒檢查一次
# 播放中每隔幾秒更新一次 Discord 面板上的進度條（太頻繁會撞到 Discord 速率限制）
PANEL_PROGRESS_SECONDS = max(5, int(os.environ.get("PANEL_PROGRESS_SECONDS", "15")))

# 輸出濾鏡（改善音質、消除雜訊）：
#   aresample soxr — 高品質重新取樣到 48kHz（Discord 需要），避免取樣雜訊
#   alimiter       — 前瞻限幅器，壓住爆量峰值，避免音量大時的破音/失真
FFMPEG_OPTIONS = "-vn -af aresample=48000:resampler=soxr:precision=28,alimiter=limit=0.9"

ytdl = yt_dlp.YoutubeDL(YTDL_OPTS)

# 判斷輸入是不是網址
_URL_RE = re.compile(r"^https?://", re.IGNORECASE)

# 從 YouTube 網址抓出影片 ID（給自動播放找相關歌曲用）
_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/)([\w-]{11})")

# 自動播放：抓 YouTube Mix（RD 電台）清單，較精準
AUTOPLAY_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": "in_playlist",
    "skip_download": True,
    "playlistend": 15,
}


def _yt_id(url):
    if not url:
        return None
    m = _YT_ID_RE.search(url)
    return m.group(1) if m else None


def fetch_related(video_id, exclude_ids=()):
    """用 YouTube Mix 電台（list=RD<id>）找一首相關歌曲，回傳其 entry。

    跳過 exclude_ids 裡已經在佇列中的影片，避免重複。找不到回傳 None。
    """
    url = f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"
    with yt_dlp.YoutubeDL(AUTOPLAY_OPTS) as y:
        data = y.extract_info(url, download=False)
    for e in data.get("entries", []) or []:
        vid = e.get("id")
        if vid and vid != video_id and vid not in exclude_ids:
            return e
    return None


# 從連結抓出播放清單 ID
_PLAYLIST_RE = re.compile(r"[?&]list=([\w-]+)")

# 解析整個播放清單用（不要 noplaylist，並用 flat 只取清單不解析串流）
PLAYLIST_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": "in_playlist",
    "skip_download": True,
    "noplaylist": False,
}


def playlist_id(url):
    """若是「真正的」YouTube 播放清單連結則回傳清單 ID，否則 None。

    排除 RD/RDMM（Mix 電台）、UL（上傳）、LL（按讚）這類非一般清單，
    避免把自動電台連結誤判成使用者播放清單。
    """
    if not url or not _URL_RE.match(url.strip()):
        return None
    m = _PLAYLIST_RE.search(url)
    pid = m.group(1) if m else None
    if pid and pid.startswith(("RD", "UL", "LL")):
        return None
    return pid


def fetch_playlist(url):
    """解析整個播放清單，回傳 (清單標題, [{title, url}, ...])。"""
    with yt_dlp.YoutubeDL(PLAYLIST_OPTS) as y:
        data = y.extract_info(url, download=False)
    title = data.get("title") or "播放清單"
    out = []
    for e in data.get("entries", []) or []:
        if not e:
            continue
        vid = e.get("id")
        link = e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else None)
        if link:
            out.append({"title": e.get("title", "未知標題"), "url": link})
    return title, out


def is_collection(query):
    """是不是「多首歌」的連結：YouTube 播放清單，或 Spotify 專輯／歌單／藝人。"""
    return bool(playlist_id(query) or spotify.is_collection(query))


def fetch_collection(query):
    """讀取 YouTube 播放清單或 Spotify 專輯／歌單，回傳 (標題, [{title, url}, ...])。

    Spotify 的項目 url 會是「歌手 - 歌名」搜尋字串，播放時再到 YouTube 搜尋。
    """
    if spotify.is_collection(query):
        name, songs = spotify.fetch(query)
        kind = spotify.KIND_LABEL.get(spotify.parse(query)[0], "清單")
        return f"Spotify {kind}：{name}", spotify.to_entries(songs)
    return fetch_playlist(query)


def progress_text(pos, dur, running, width=18):
    """面板進度條：▬▬▬▬🔘▬▬▬▬ 與時間。running=正在播放（顯示預計結束時間）。"""
    if not dur:
        return f"🔴 直播／長度未知　`{fmt_duration(pos) if pos else '0:00'}`"
    frac = max(0.0, min(1.0, pos / dur))
    i = min(width - 1, int(frac * width))
    bar = "▬" * i + "🔘" + "▬" * (width - i - 1)
    text = f"{bar}\n`{fmt_duration(pos) if pos >= 1 else '0:00'} / {fmt_duration(dur)}`"
    if running:
        text += f"　·　<t:{int(time.time() + dur - pos)}:R> 結束"
    return text


# 自動播放會一直往播放清單後面接歌；超過這個數量就從最前面移除舊歌
AUTOPLAY_MAX_TRACKS = 250


def fmt_duration(seconds):
    if not seconds:
        return "直播/未知"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def search_youtube(query, n=5):
    """回傳 YouTube 搜尋結果清單（給網頁面板的搜尋下拉用）。"""
    with yt_dlp.YoutubeDL(SEARCH_OPTS) as y:
        data = y.extract_info(f"ytsearch{n}:{query}", download=False)
    out = []
    for e in data.get("entries", []) or []:
        thumbs = e.get("thumbnails") or []
        out.append({
            "title": e.get("title", "未知標題"),
            "artist": e.get("uploader") or e.get("channel") or "",
            "duration": e.get("duration") or 0,
            "thumbnail": thumbs[-1].get("url", "") if thumbs else "",
            "url": e.get("url") or f"https://www.youtube.com/watch?v={e.get('id')}",
        })
    return out


def _is_bilibili_url(url):
    host = urlsplit(url).hostname or ""
    return any(host == domain or host.endswith(f".{domain}") for domain in _BILIBILI_DOMAINS)


def _related_urls(seed_url, history_urls):
    if _is_bilibili_url(seed_url):
        return bilibili.fetch_related(seed_url, history_urls)
    video_id = _yt_id(seed_url)
    if not video_id:
        return []
    exclude = {vid for url in history_urls if (vid := _yt_id(url))}
    entry = fetch_related(video_id, exclude)
    if entry:
        return [entry.get("url") or f"https://www.youtube.com/watch?v={entry['id']}"]
    return []


def _bilibili_stream_size(info, webpage_url):
    if info.get("protocol") not in ("http", "https") or not _is_bilibili_url(webpage_url):
        return None
    if info.get("filesize"):
        return info["filesize"]

    # 有些 CDN 也會拒絕沒有結尾的 Range。先用 1 byte 取得完整檔案長度。
    headers = dict(info.get("http_headers") or {})
    headers.update({"Range": "bytes=0-0", "Accept-Encoding": "identity"})
    request = Request(info["url"], headers=headers, extensions={"timeout": 5})
    try:
        with ytdl.urlopen(request) as response:
            if response.status == 206:
                return parse_http_range(response.headers.get("Content-Range"))[2]
    except HTTPError as error:
        error.close()
    except RequestError:
        pass
    return None


def download_audio(url, directory):
    """把音訊下載到指定的暫存資料夾並回傳檔案路徑。"""
    opts = dict(YTDL_OPTS, outtmpl=os.path.join(directory, "%(id)s.%(ext)s"))
    if _is_bilibili_url(url):
        # Bilibili 的部分 CDN 要求 Range，否則會拒絕整檔下載。
        opts["http_chunk_size"] = 10 * 1024 * 1024
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=True)
        if "entries" in info:
            info = info["entries"][0]
        return y.prepare_filename(info)


class Track:
    """一首歌的資料。"""

    def __init__(self, source_url, title, webpage_url, duration, requester,
                 uploader="", thumbnail="", *, http_headers=None, stream_size=None):
        self.source_url = source_url      # 實際串流網址
        self.title = title
        self.webpage_url = webpage_url     # 影片頁面網址
        self.duration = duration           # 秒
        self.requester = requester         # 點歌人 (discord.Member 或 None)
        self.uploader = uploader           # 上傳者 / 演出者
        self.thumbnail = thumbnail         # 縮圖網址
        self.http_headers = http_headers or {}
        self.stream_size = stream_size
        self.local_path = None             # 下載後的本機檔案路徑（給可靠 seek 用）

    @property
    def stream_before_options(self):
        # Bilibili 等 CDN 需要 yt-dlp 提供的 Referer 與瀏覽器請求標頭。
        options = FFMPEG_BEFORE
        if self.stream_size:
            options += f" -end_offset {self.stream_size}"
        headers = "".join(
            f"{name}: {value}\r\n"
            for name, value in self.http_headers.items()
            if name.lower() in _STREAM_HEADERS
            and isinstance(value, str)
            and not any(c in value for c in "\r\n\0")
        )
        if headers:
            options += f" -headers {shlex.quote(headers)}"
        return options

    @property
    def source_name(self):
        """顯示實際播放的平台，其他網站顯示影片頁面的網域。"""
        host = urlsplit(self.webpage_url or "").hostname or ""
        for domain, name in _SOURCE_NAMES.items():
            if host == domain or host.endswith(f".{domain}"):
                return name
        return host.removeprefix("www.") or "未知"

    @property
    def requester_name(self):
        if isinstance(self.requester, str):   # 自動播放等情況直接帶字串
            return self.requester
        return getattr(self.requester, "display_name", None) or "網頁"

    @property
    def requester_avatar(self):
        """點歌人的 Discord 頭像網址（無則回傳空字串）。"""
        av = getattr(self.requester, "display_avatar", None)
        return str(av.url) if av else ""

    @classmethod
    async def from_query(cls, query, requester, loop):
        """用關鍵字或網址解析出一首 Track（在 executor 執行避免阻塞）。

        Spotify 連結會先讀出「歌手 - 歌名」，再到 YouTube 搜尋（Spotify 音訊無法直接播放）；
        專輯／歌單連結只取第一首。
        """
        query = (query or "").strip()
        if spotify.is_spotify(query):
            _name, songs = await loop.run_in_executor(None, spotify.fetch, query, 1)
            query = songs[0]["query"]
        # 不是網址就明確當作搜尋字串，避免 yt-dlp 把關鍵字誤判成
        # 不完整的影片 ID（truncated_id 錯誤）。
        target = query if _URL_RE.match(query) else f"ytsearch1:{query}"

        def _extract():
            data = ytdl.extract_info(target, download=False)
            if "entries" in data:        # 搜尋結果取第一個
                data = data["entries"][0]
            webpage_url = data.get("webpage_url") or query
            return data, webpage_url, _bilibili_stream_size(data, webpage_url)

        data, webpage_url, stream_size = await loop.run_in_executor(None, _extract)
        return cls(
            source_url=data["url"],
            title=data.get("title", "未知標題"),
            webpage_url=webpage_url,
            duration=data.get("duration"),
            requester=requester,
            uploader=data.get("uploader") or data.get("channel") or "",
            thumbnail=data.get("thumbnail", ""),
            http_headers=data.get("http_headers"),
            stream_size=stream_size,
        )


class GuildPlayer:
    """每個伺服器的播放器：用一條 index 式播放清單管理播放。

    loop_mode: 0=不循環, 1=整列循環, 2=單曲循環
    """

    def __init__(self, bot, guild, controls_factory):
        self.bot = bot
        self.guild = guild
        self._controls_factory = controls_factory

        self.tracks = []          # 完整播放清單 (Track)
        self.index = 0            # 目前播放位置
        self.playing = True       # 意圖播放狀態（暫停時 False）
        self.loop_mode = 0
        self.shuffle = False
        self.autoplay = False     # 佇列播完後自動接續相關歌曲
        self.volume = 0.5
        self.downloading = False  # 為了 seek 正在下載當前歌曲到本機
        self._tmpdir = None       # 下載暫存資料夾（延遲建立）

        self._source = None       # PCMVolumeTransformer 參照（用來即時調音量）
        self._pos_base = 0.0      # 本段播放開始前已過的秒數
        self._play_started = None # 本段播放（重新）開始的 monotonic 時間
        self._start_at = 0.0      # 下一次播放要從第幾秒開始（seek 用）
        self._action = None       # 'replay' = 不換歌重播當前 index
        self._stopped = True      # True 時播放迴圈停下等待

        self.panel_message = None
        self.text_channel = None
        self._idle_since = None    # 開始閒置（沒播放）的時間點
        self._alone_since = None   # 頻道只剩自己的開始時間點
        self._next = asyncio.Event()
        self._task = bot.loop.create_task(self._player_loop())
        self._idle_task = bot.loop.create_task(self._idle_watch())
        self._progress_task = bot.loop.create_task(self._progress_watch())

    # ---- 狀態查詢 ----------------------------------------------------------
    @property
    def voice(self):
        return self.guild.voice_client

    @property
    def current(self):
        if 0 <= self.index < len(self.tracks):
            return self.tracks[self.index]
        return None

    def position(self):
        """目前播放秒數。"""
        if self._play_started is None:
            pos = self._pos_base
        else:
            pos = self._pos_base + (time.monotonic() - self._play_started)
        cur = self.current
        if cur and cur.duration:
            return min(pos, cur.duration)
        return pos

    # ---- 播放迴圈 ----------------------------------------------------------
    async def _player_loop(self):
        await self.bot.wait_until_ready()
        while True:
            # 包一層 try：任何例外都記錄下來而不是讓整個播放迴圈靜默死掉
            # （否則會出現「沒聲音、沒綠圈、但進度仍在跑」的情況）。
            try:
                await self._play_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[播放迴圈錯誤] {type(e).__name__}: {e}")
                await asyncio.sleep(0.5)

    async def _progress_watch(self):
        """播放中定期更新 Discord 面板上的進度條。"""
        await self.bot.wait_until_ready()
        while True:
            await asyncio.sleep(PANEL_PROGRESS_SECONDS)
            try:
                vc = self.voice
                if self.panel_message and vc and vc.is_playing():
                    await self.update_panel()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[面板進度更新錯誤] {type(e).__name__}: {e}")

    async def _idle_watch(self):
        """超過 IDLE_LEAVE_SECONDS 沒有播放音樂就自動離開語音頻道。"""
        await self.bot.wait_until_ready()
        while True:
            try:
                await asyncio.sleep(IDLE_CHECK_INTERVAL)
                vc = self.voice
                if not (vc and vc.is_connected()):
                    self._idle_since = self._alone_since = None
                    continue

                now = time.monotonic()
                idle_limit = settings.get("idle_leave_seconds")
                alone_limit = settings.get("alone_leave_seconds")
                # 頻道只剩機器人自己（沒其他人聽）→ 緩衝後離開
                humans = [m for m in vc.channel.members if not m.bot]
                if not humans:
                    if self._alone_since is None:
                        self._alone_since = now
                    elif now - self._alone_since >= alone_limit:
                        if self.text_channel:
                            try:
                                await self.text_channel.send("👋 語音頻道沒有其他人了，自動離開。")
                            except discord.HTTPException:
                                pass
                        await self.stop()
                        self._idle_since = self._alone_since = None
                    continue
                self._alone_since = None

                if vc.is_playing():            # 正在播 → 不算閒置
                    self._idle_since = None
                    continue
                # 沒在播放（暫停 / 佇列空 / 播完）→ 開始累計閒置時間
                if self._idle_since is None:
                    self._idle_since = now
                elif now - self._idle_since >= idle_limit:
                    if self.text_channel:
                        try:
                            await self.text_channel.send(
                                f"💤 已超過 {idle_limit // 60} 分鐘沒有播放音樂，自動離開語音頻道。")
                        except discord.HTTPException:
                            pass
                    await self.stop()
                    self._idle_since = None
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[閒置偵測錯誤] {type(e).__name__}: {e}")

    async def _play_once(self):
        self._next.clear()

        if self._stopped or not self.tracks or self.index >= len(self.tracks):
            # 自動播放：佇列播完（非循環模式）且開著自動播放時，
            # 抓一首相關歌曲接上去，讓音樂不間斷。
            if self._can_autoplay() and await self._autoplay_fill():
                return   # 已加入新歌，迴圈重新進入即播放
            await self.update_panel()
            await self._next.wait()
            return

        track = self.tracks[self.index]
        if not (self.voice and self.voice.is_connected()):
            self._stopped = True
            return

        start = self._start_at
        self._start_at = 0.0

        # 已下載到本機就播本機檔（可精準 seek）；否則串流。
        # YouTube 串流網址無法可靠 seek，所以串流時 start 一律視為 0。
        is_local = bool(track.local_path and os.path.isfile(track.local_path))
        source_path = track.local_path if is_local else track.source_url
        parts = []
        if is_local and start > 0.5:        # 只有本機檔才用 -ss 跳轉
            parts.append(f"-ss {start:.2f}")
        if not is_local:                    # reconnect 旗標只對網路串流有意義
            parts.append(track.stream_before_options)
            start = 0.0                      # 串流不 seek
        before = " ".join(parts)

        # 確保前一個來源已完全停止，避免殘留的 ffmpeg 程序或
        # discord.py 的 "Already playing audio." 例外。
        if self.voice.is_playing() or self.voice.is_paused():
            self.voice.stop()
            await asyncio.sleep(0.15)
            self._next.clear()  # 丟掉上面 stop() 觸發的 after 訊號

        src = discord.FFmpegPCMAudio(
            source_path, executable=FFMPEG_EXECUTABLE,
            before_options=before, options=FFMPEG_OPTIONS,
        )
        self._source = discord.PCMVolumeTransformer(src, volume=self.volume)
        self._pos_base = start
        self._play_started = time.monotonic()
        self.playing = True
        # 針對音樂優化 Opus 編碼，消除預設設定造成的底噪/嘶聲：
        #   signal_type=music       — 讓 Opus 以音樂模式編碼
        #   expected_packet_loss=0 + fec=False — 穩定連線不做冗餘，把位元全用在音質
        #   bitrate                 — 用語音頻道允許的最高位元率（上限 256kbps）
        ch = self.voice.channel
        bitrate = min(int(ch.bitrate // 1000), 256) if ch else 128
        self.voice.play(
            self._source, after=self._after,
            bitrate=bitrate, signal_type="music",
            fec=False, expected_packet_loss=0.01,
        )
        where = f"從 {start:.0f} 秒" if start > 0.5 else "從頭"
        print(f"[播放] {track.title}（{where}）")
        await self.update_panel()

        await self._next.wait()

        if self._stopped:
            return
        action, self._action = self._action, None
        if action == "replay":     # seek / jump，index 與 _start_at 已設好
            return
        self._advance(manual=(action == "skip"))

    def _after(self, err):
        if err:
            print(f"[播放錯誤] {err}")
        self.bot.loop.call_soon_threadsafe(self._next.set)

    def _advance(self, manual):
        """歌曲結束後決定下一首。manual=True 表示是使用者按下一首。"""
        n = len(self.tracks)
        if n == 0:
            self._stopped = True
            return
        if not manual and self.loop_mode == 2:   # 單曲循環：重播同一首
            return
        if self.shuffle and n > 1:
            self.index = random.choice([i for i in range(n) if i != self.index])
            return
        if self.index + 1 < n:
            self.index += 1
        elif self.loop_mode == 1:                 # 整列循環：回到開頭
            self.index = 0
        else:                                     # 到底且不循環：停下
            self._stopped = True
            self.playing = False

    def _can_autoplay(self):
        return (self.autoplay and self.tracks and self.loop_mode == 0
                and self.voice and self.voice.is_connected() and not self._next.is_set())

    async def _autoplay_fill(self):
        """佇列播完時抓一首相關歌曲加入並接續播放，成功回傳 True。"""
        seed = self.current or self.tracks[-1]
        history_urls = [track.webpage_url for track in self.tracks]
        try:
            urls = await self.bot.loop.run_in_executor(
                None, _related_urls, seed.webpage_url, history_urls
            )
        except Exception as e:
            print(f"[自動播放錯誤] {type(e).__name__}: {e}")
            return False

        for url in urls:
            if not self._can_autoplay():
                break
            try:
                track = await Track.from_query(url, "自動播放", self.bot.loop)
            except Exception as e:
                print(f"[自動播放略過] {type(e).__name__}: {e}")
                continue
            if not self._can_autoplay():
                break
            self.tracks.append(track)
            self.index = len(self.tracks) - 1
            self._trim_history(AUTOPLAY_MAX_TRACKS)
            self._start_at = 0.0
            self._stopped = False
            print(f"[自動播放] 接續：{track.title}（播放清單 {len(self.tracks)} 首）")
            return True
        return False

    def _trim_history(self, limit):
        """播放清單超過 limit 首時，從最前面（最早的歌）開始移除，
        並清掉被移除歌曲的暫存檔。目前播放的歌不會被移除。"""
        extra = len(self.tracks) - limit
        extra = min(extra, self.index)          # 不能移到目前這首（含）之後
        if extra <= 0:
            return
        gone, self.tracks = self.tracks[:extra], self.tracks[extra:]
        self.index -= extra
        for t in gone:
            if t.local_path and os.path.isfile(t.local_path):
                try:
                    os.remove(t.local_path)
                except OSError:
                    pass
        print(f"[自動播放] 播放清單超過 {limit} 首，已移除最前面 {extra} 首")

    def _kick(self):
        """喚醒播放迴圈：若正在播放就停止觸發換歌，否則直接喚醒。"""
        if self.voice and (self.voice.is_playing() or self.voice.is_paused()):
            self.voice.stop()
        else:
            self._next.set()

    # ---- 控制動作 ----------------------------------------------------------
    def add(self, track):
        was_idle = self._stopped or len(self.tracks) == 0
        self.tracks.append(track)
        if was_idle:
            self.index = len(self.tracks) - 1
            self._start_at = 0.0
            self._stopped = False
            self._action = "replay"
            self._kick()

    async def add_playlist(self, entries, requester):
        """逐首解析並加入清單（背景進行，第一首解析好就開始播）。

        entries: [{"title":..., "url":...}, ...] 或 [url, ...]。回傳成功加入數。
        """
        added = 0
        for e in entries:
            url = e.get("url") if isinstance(e, dict) else e
            if not url:
                continue
            try:
                track = await Track.from_query(url, requester, self.bot.loop)
            except Exception as ex:
                print(f"[清單略過] {url}: {type(ex).__name__}: {ex}")
                continue
            self.add(track)
            added += 1
            await self.update_panel()
        print(f"[清單] 共加入 {added} 首")
        return added

    def toggle_play(self):
        if self.voice and self.voice.is_playing():
            self.pause()
        elif self.voice and self.voice.is_paused():
            self.resume()
        else:                       # 已停下：從目前 index 重新播放
            self.jump(self.index)

    def pause(self):
        if self.voice and self.voice.is_playing():
            self.voice.pause()
            self.playing = False
            self._pos_base = self.position()
            self._play_started = None

    def resume(self):
        if self.voice and self.voice.is_paused():
            self.voice.resume()
            self.playing = True
            self._play_started = time.monotonic()

    def skip(self):
        if not self.tracks:
            return
        self._action = "skip"
        self._kick()

    def prev(self):
        if self.position() > 4 or self.index == 0:
            self._restart_current(0.0)   # 從頭，不需下載
        else:
            self.jump(self.index - 1)

    def jump(self, i):
        if not (0 <= i < len(self.tracks)):
            return
        self.index = i
        self._restart_current(0.0)

    def _restart_current(self, start):
        """不換歌、從 start 秒重新播放當前 index（同步、不下載）。"""
        self._start_at = start
        self._stopped = False
        self._action = "replay"
        self._kick()

    async def seek(self, seconds):
        """跳轉到指定秒數。

        YouTube 串流網址無法可靠 seek，所以跳到 0 秒以外時，會先把這首
        下載到本機暫存檔（只下載一次），再用本機檔精準跳轉。
        """
        cur = self.current
        if not cur or self.downloading:   # 下載中就忽略新的 seek，避免重複下載
            return
        seconds = max(0.0, min(seconds, (cur.duration or seconds) - 1))

        if seconds > 0.5 and not (cur.local_path and os.path.isfile(cur.local_path)):
            self.downloading = True
            await self.update_panel()
            try:
                cur.local_path = await self.bot.loop.run_in_executor(
                    None, self._download, cur
                )
                print(f"[下載完成] {cur.title} → 可精準跳轉")
            except Exception as e:
                print(f"[下載失敗] {type(e).__name__}: {e}")
                return
            finally:
                self.downloading = False
                await self.update_panel()

        self._restart_current(seconds)

    def _download(self, track):
        """把整首音訊下載到暫存資料夾，回傳檔案路徑（在 executor 執行）。"""
        if not self._tmpdir:
            self._tmpdir = tempfile.mkdtemp(prefix="hbmusic_")
        return download_audio(track.webpage_url, self._tmpdir)

    def _purge_downloads(self):
        if self._tmpdir and os.path.isdir(self._tmpdir):
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        self._tmpdir = None
        for t in self.tracks:
            t.local_path = None

    def set_volume(self, vol):
        self.volume = max(0.0, min(1.0, vol))
        if self._source:
            self._source.volume = self.volume

    def cycle_loop(self):
        self.loop_mode = (self.loop_mode + 1) % 3

    def toggle_shuffle(self):
        self.shuffle = not self.shuffle

    def toggle_autoplay(self):
        self.autoplay = not self.autoplay
        # 若已停在佇列末端，開啟後立即喚醒迴圈接續一首
        if self.autoplay and self._stopped and self.tracks:
            self._kick()

    def remove(self, i):
        if not (0 <= i < len(self.tracks)):
            return
        removing_current = i == self.index
        gone = self.tracks.pop(i)
        if gone.local_path and os.path.isfile(gone.local_path):
            try:
                os.remove(gone.local_path)
            except OSError:
                pass
        if i < self.index:
            self.index -= 1
        if removing_current:
            if not self.tracks:
                self._stopped = True
                self.playing = False
                if self.voice:
                    self.voice.stop()
            else:
                if self.index >= len(self.tracks):
                    self.index = 0
                self._start_at = 0.0
                self._action = "replay"
                self._kick()

    def clear_queue(self):
        """清空，只保留目前播放的這首。"""
        cur = self.current
        if cur:
            self.tracks = [cur]
            self.index = 0

    async def stop(self):
        self._purge_downloads()
        self.tracks.clear()
        self.index = 0
        self._stopped = True
        self.playing = False
        if self.voice:
            self.voice.stop()
            await self.voice.disconnect()
        await self.update_panel()

    def cleanup(self):
        self._task.cancel()
        self._idle_task.cancel()
        self._progress_task.cancel()
        self._purge_downloads()

    # ---- Discord 控制面板（嵌入訊息 + 按鈕）-------------------------------
    def make_embed(self):
        cur = self.current
        if not cur:
            return discord.Embed(
                title="🎵 音樂面板", description="目前沒有播放任何歌曲", color=0x2B2D31
            )
        paused = bool(self.voice and self.voice.is_paused())
        running = bool(self.voice and self.voice.is_playing())
        status = "⏸️ 已暫停" if paused else ("▶️ 播放中" if running else "⏹️ 已停止")
        loop_label = ["❌ 關", "🔁 整列循環", "🔂 單曲循環"][self.loop_mode]
        progress = progress_text(self.position(), cur.duration, running)
        title = cur.title.replace("[", "［").replace("]", "］")   # 避免破壞 [文字](連結) 格式
        e = discord.Embed(
            title="🎵 音樂面板",
            description=f"**[{title}]({cur.webpage_url})**\n{progress}",
            color=0x5865F2,
        )
        e.add_field(name="狀態", value=status, inline=True)
        e.add_field(name="長度", value=fmt_duration(cur.duration), inline=True)
        e.add_field(name="來源", value=cur.source_name, inline=True)
        e.add_field(name="點歌", value=cur.requester_name, inline=True)
        e.add_field(name="循環", value=loop_label, inline=True)
        e.add_field(name="隨機", value="🔀 開" if self.shuffle else "❌ 關", inline=True)
        e.add_field(name="音量", value=f"{round(self.volume * 100)}%", inline=True)
        e.add_field(name="自動播放", value="✅ 開" if self.autoplay else "❌ 關", inline=True)
        if cur.thumbnail:
            e.set_image(url=cur.thumbnail)   # 在面板內顯示影片縮圖
        upcoming = self.tracks[self.index + 1:]
        if upcoming:
            lines = "\n".join(f"`{i+1}.` {t.title}" for i, t in enumerate(upcoming[:5]))
            more = f"\n…還有 {len(upcoming) - 5} 首" if len(upcoming) > 5 else ""
            name = f"播放清單（{len(upcoming)}）"
            if self.shuffle:
                name += "　🔀 隨機播放中，順序不固定"
            e.add_field(name=name, value=lines + more + "\n按「📜 播放清單」查看完整清單", inline=False)
        return e

    async def update_panel(self):
        if not self.panel_message:
            return
        try:
            await self.panel_message.edit(
                embed=self.make_embed(), view=self._controls_factory(self)
            )
        except discord.HTTPException:
            pass

    async def send_panel(self, channel):
        if self.panel_message:  # 舊面板移除按鈕
            try:
                await self.panel_message.edit(view=None)
            except discord.HTTPException:
                pass
        self.text_channel = channel
        self.panel_message = await channel.send(
            embed=self.make_embed(), view=self._controls_factory(self)
        )
