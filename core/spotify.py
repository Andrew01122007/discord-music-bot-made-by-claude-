"""Spotify 連結支援：把 Spotify 歌曲／專輯／歌單／藝人轉成可在 YouTube 搜尋的歌曲清單。

Spotify 的音訊有 DRM，機器人無法直接播放；做法是讀出每首歌的「歌名 + 歌手」，
再到 YouTube 搜尋同一首歌來播放。

資料來源（自動選擇）：
  1. 設定了 SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET → 官方 Web API（歌單可完整讀取）
  2. 沒設定，或 API 失敗 → 讀公開的嵌入頁 open.spotify.com/embed/...（免金鑰，
     但歌單 / 專輯最多只能讀到約 100 首；私人歌單讀不到）

本模組都是同步函式（用 urllib），請在 executor 裡呼叫。
"""

import base64
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip()
MARKET = os.environ.get("SPOTIFY_MARKET", "TW").strip() or "TW"
MAX_TRACKS = int(os.environ.get("SPOTIFY_MAX_TRACKS", "300"))

TIMEOUT = 15
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HarmonyBot"

# open.spotify.com/track/ID、/intl-zh-tw/album/ID、/embed/playlist/ID、spotify:artist:ID
_URL_RE = re.compile(
    r"(?:open\.spotify\.com/(?:intl-[\w-]+/)?(?:embed/)?|spotify:)"
    r"(track|album|playlist|artist)[/:]([A-Za-z0-9]{22})"
)
_NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)

KIND_LABEL = {"track": "歌曲", "album": "專輯", "playlist": "歌單", "artist": "藝人熱門歌曲"}


class SpotifyError(Exception):
    pass


# ---- 連結判斷 ---------------------------------------------------------------
def parse(url):
    """回傳 (kind, id)，不是 Spotify 連結回傳 None。"""
    m = _URL_RE.search(url or "")
    return (m.group(1), m.group(2)) if m else None


def is_spotify(url):
    return parse(url) is not None


def is_collection(url):
    """專輯 / 歌單 / 藝人（會有多首歌）。"""
    p = parse(url)
    return bool(p and p[0] != "track")


# ---- 共用 -------------------------------------------------------------------
def _song(title, artists, duration_ms=None):
    artists = [a.strip() for a in artists if a and a.strip()]
    title = (title or "").strip()
    first = artists[0] if artists else ""
    return {
        "title": title,
        "artist": ", ".join(artists),
        "duration": round(duration_ms / 1000) if duration_ms else None,
        # 給 YouTube 搜尋用：「歌手 - 歌名」命中率最好
        "query": f"{first} - {title}" if first else title,
    }


def _http(url, headers=None, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": _UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


# ---- 官方 Web API（需要金鑰）--------------------------------------------------
_token = {"value": None, "expires": 0.0}
_token_lock = threading.Lock()


def _api_token():
    with _token_lock:
        if _token["value"] and time.time() < _token["expires"] - 60:
            return _token["value"]
        basic = base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        body = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode()
        data = json.loads(_http("https://accounts.spotify.com/api/token",
                                {"Authorization": f"Basic {basic}",
                                 "Content-Type": "application/x-www-form-urlencoded"}, body))
        _token["value"] = data["access_token"]
        _token["expires"] = time.time() + int(data.get("expires_in", 3600))
        return _token["value"]


def _api(path_or_url, params=None):
    url = path_or_url if path_or_url.startswith("https://") else f"https://api.spotify.com/v1/{path_or_url}"
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    return json.loads(_http(url, {"Authorization": f"Bearer {_api_token()}"}))


def _paged(first_page, limit):
    """走過 Spotify 的分頁（items + next），最多 limit 筆。"""
    items, page = [], first_page
    while page:
        items.extend(page.get("items") or [])
        if len(items) >= limit or not page.get("next"):
            break
        page = _api(page["next"])
    return items[:limit]


def _from_api(kind, sid, limit):
    if kind == "track":
        d = _api(f"tracks/{sid}")
        return d["name"], [_song(d["name"], [a["name"] for a in d["artists"]], d.get("duration_ms"))]
    if kind == "album":
        d = _api(f"albums/{sid}")
        items = _paged(d["tracks"], limit)
        return d["name"], [_song(t["name"], [a["name"] for a in t["artists"]], t.get("duration_ms"))
                           for t in items]
    if kind == "playlist":
        d = _api(f"playlists/{sid}")
        songs = []
        for it in _paged(d["tracks"], limit):
            t = (it or {}).get("track")
            if not t or t.get("type", "track") != "track" or not t.get("name"):
                continue   # 跳過已下架的歌、Podcast 單集
            songs.append(_song(t["name"], [a["name"] for a in t.get("artists") or []],
                               t.get("duration_ms")))
        return d["name"], songs
    # artist：熱門歌曲
    d = _api(f"artists/{sid}")
    top = _api(f"artists/{sid}/top-tracks", {"market": MARKET})
    return d["name"], [_song(t["name"], [a["name"] for a in t["artists"]], t.get("duration_ms"))
                       for t in top.get("tracks") or []]


# ---- 公開嵌入頁（免金鑰）----------------------------------------------------------
def parse_embed_html(kind, html):
    """從嵌入頁的 __NEXT_DATA__ 讀出 (名稱, 歌曲清單)。獨立出來方便測試。"""
    m = _NEXT_DATA_RE.search(html or "")
    if not m:
        raise SpotifyError("Spotify 頁面格式改變，讀不到歌曲資料")
    try:
        entity = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    except (KeyError, TypeError, ValueError):
        raise SpotifyError("讀不到 Spotify 內容（可能是私人或已刪除的連結）")
    name = entity.get("name") or entity.get("title") or "Spotify"
    if kind == "track":
        artists = [a.get("name", "") for a in entity.get("artists") or []]
        if not artists and entity.get("subtitle"):
            artists = _split_subtitle(entity["subtitle"])
        return name, [_song(name, artists, entity.get("duration"))]
    songs = []
    for t in entity.get("trackList") or []:
        if not t.get("title"):
            continue
        songs.append(_song(t["title"], _split_subtitle(t.get("subtitle", "")), t.get("duration")))
    return name, songs


def _split_subtitle(subtitle):
    # 嵌入頁的歌手字串像「KAROL G,\xa0Judeline,\xa0rusowsky」
    return [s.strip() for s in (subtitle or "").replace("\xa0", " ").split(",") if s.strip()]


def _from_embed(kind, sid):
    return parse_embed_html(kind, _http(f"https://open.spotify.com/embed/{kind}/{sid}",
                                        {"Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"}))


# ---- 對外 -------------------------------------------------------------------
def fetch(url, limit=None):
    """讀取 Spotify 連結，回傳 (名稱, [{title, artist, duration, query}, ...])。"""
    p = parse(url)
    if not p:
        raise SpotifyError("不是 Spotify 連結")
    kind, sid = p
    limit = min(int(limit), MAX_TRACKS) if limit else MAX_TRACKS
    name, songs, api_error = None, [], None
    if CLIENT_ID and CLIENT_SECRET:
        try:
            name, songs = _from_api(kind, sid, limit)
        except Exception as e:      # 例如 Spotify 自家編輯歌單 API 不開放 → 改用嵌入頁
            api_error = e
            print(f"[Spotify] API 失敗，改用嵌入頁：{type(e).__name__}: {e}")
    if not songs:
        try:
            name, songs = _from_embed(kind, sid)
        except SpotifyError:
            raise
        except Exception as e:
            raise SpotifyError(f"讀取 Spotify 失敗：{api_error or e}")
    songs = [s for s in songs if s["title"]][:limit]
    if not songs:
        raise SpotifyError("這個 Spotify 連結裡沒有可播放的歌曲（私人歌單需設定 API 金鑰也無法讀取）")
    return name, songs


def to_entries(songs):
    """轉成播放器 add_playlist 用的格式；url 放搜尋字串，播放時會到 YouTube 搜尋。"""
    return [{"title": s["query"], "url": s["query"]} for s in songs]
