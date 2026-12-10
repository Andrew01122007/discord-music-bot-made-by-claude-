"""讀取 Bilibili 公開影片頁面的推薦影片。"""

import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

from yt_dlp.utils import std_headers


_VIDEO_ID = re.compile(r"BV[0-9A-Za-z]{10}|av[0-9]+", re.IGNORECASE)
_VIDEO_PATH = re.compile(r"/video/([^/]+)/?")
_INTL_VIDEO_PATH = re.compile(r"/(?:[A-Za-z]{2}/)?(video/[0-9]+|play/[0-9]+/[0-9]+)/?")
_INTL_HOSTS = {"bilibili.tv", "www.bilibili.tv", "biliintl.com", "www.biliintl.com"}
_INTL_SITE = "https://www.bilibili.tv"
_MAX_CANDIDATES = 3
_TIMEOUT = 8


def _video_id(url):
    page = urlsplit(url or "")
    host = page.hostname or ""
    if host != "bilibili.com" and not host.endswith(".bilibili.com"):
        return None
    match = _VIDEO_PATH.fullmatch(page.path)
    video_id = match[1] if match else None
    if page.path.startswith("/festival/"):
        video_id = parse_qs(page.query).get("bvid", [None])[0]
    if not video_id or not _VIDEO_ID.fullmatch(video_id):
        return None
    prefix = "BV" if video_id[:2].lower() == "bv" else "av"
    return prefix + video_id[2:]


def _intl_video_key(url):
    page = urlsplit(url or "")
    if page.hostname in _INTL_HOSTS and (match := _INTL_VIDEO_PATH.fullmatch(page.path)):
        return match[1]
    return None


def _fetch_video_recommendations(video_id, history_urls):
    query = {"aid": video_id[2:]} if video_id.startswith("av") else {"bvid": video_id}
    api_url = "https://api.bilibili.com/x/web-interface/archive/related?" + urlencode(query)
    page_url = f"https://www.bilibili.com/video/{video_id}"
    request = Request(api_url, headers={**std_headers, "Referer": page_url})
    with urlopen(request, timeout=_TIMEOUT) as response:
        payload = json.load(response)
    if payload.get("code") != 0:
        raise ValueError(f"Bilibili 推薦影片 API 錯誤：{payload.get('code')}")

    seen = {_video_id(url) for url in history_urls} | {video_id}
    results = []
    for entry in payload.get("data") or []:
        if not isinstance(entry, dict):
            continue
        bvid = entry.get("bvid")
        if not isinstance(bvid, str) or not _VIDEO_ID.fullmatch(bvid) or not bvid.startswith("BV"):
            continue
        video_ids = {bvid}
        if aid := entry.get("aid"):
            video_ids.add(f"av{aid}")
        if not seen.isdisjoint(video_ids):
            continue
        seen.update(video_ids)
        results.append(f"https://www.bilibili.com/video/{bvid}")
        if len(results) == _MAX_CANDIDATES:
            break
    return results


class _IntlRecommendations(HTMLParser):
    def __init__(self, seen):
        super().__init__()
        self.seen = seen
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag != "a" or len(self.urls) >= _MAX_CANDIDATES:
            return
        url = urljoin(_INTL_SITE, dict(attrs).get("href") or "")
        page = urlsplit(url)
        if "related-recommend" not in parse_qs(page.query).get("bstar_from", [""])[0].split("."):
            return
        key = _intl_video_key(url)
        if key and key not in self.seen:
            self.seen.add(key)
            self.urls.append(_INTL_SITE + page.path)


def fetch_related(seed_url, history_urls):
    """依推薦順序回傳新影片網址，略過佇列中已有的影片。"""
    if video_id := _video_id(seed_url):
        return _fetch_video_recommendations(video_id, history_urls)
    if key := _intl_video_key(seed_url):
        page_url = _INTL_SITE + urlsplit(seed_url).path
        with urlopen(Request(page_url, headers=std_headers), timeout=_TIMEOUT) as response:
            html = response.read().decode("utf-8", errors="replace")
        parser = _IntlRecommendations({_intl_video_key(url) for url in history_urls} | {key})
        parser.feed(html)
        return parser.urls
    return []
