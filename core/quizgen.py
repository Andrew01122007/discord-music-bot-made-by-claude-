"""把 YouTube / YouTube Music 播放清單（或 Spotify 歌單／專輯）轉成猜歌題目資料。

對清單裡每一首影片，盡量從「標題」與「頻道名」拆出歌名與歌手，
產生 quizstore 用的格式：[{"url", "song", "artist"}, ...]。

YouTube 影片大多沒有結構化的歌手欄位（track/artist 多為空），所以靠標題慣例解析：
  - 「歌手 - 歌名（Official MV）」 → 歌手 / 歌名
  - YouTube Music 自動頻道「周杰倫 - Topic」 → 歌手取自頻道，標題即歌名
  - 反序「歌名 - 歌手」可由頻道名比對偵測後自動對調

Spotify 本身就有乾淨的歌名與歌手欄位，不需要猜；題目的「連結」會是「歌手 - 歌名」
搜尋字串，出題時再到 YouTube 搜尋播放。

結果僅供方便，使用者仍可下載清單檔微調後重新匯入。
"""

import re

import yt_dlp

from core import spotify
from core.player import PLAYLIST_OPTS

VIDEO_DETAIL_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "noplaylist": True,
    "extract_flat": False,
}


# ---- 答案/比對用的正規化（與 quiz 的 _norm 同邏輯）-------------------------
def _norm(s):
    s = (s or "").lower().strip()
    s = re.sub(r"[\(\（\[【].*?[\)\）\]】]", "", s)
    return re.sub(r"[\W_]", "", s, flags=re.UNICODE)


def _eq(a, b):
    na, nb = _norm(a), _norm(b)
    return bool(na) and na == nb


def _contains(haystack, needle):
    nh, nn = _norm(haystack), _norm(needle)
    return len(nn) >= 2 and nn in nh


def _related_name(a, b):
    """判斷兩個歌手字串是否看起來指向同一人/團體。"""
    return _contains(a, b) or _contains(b, a)


# ---- 標題雜訊清理 ----------------------------------------------------------
# 拆解歌手/歌名用的分隔符。
# 只把容易確認是分隔符的字元納入，避免誤拆 AC/DC、YOASOBI「A/B」這類歌名。
_SEP = re.compile(
    r"\s+[-–—~_]\s+"
    r"|\s*[|｜]\s*"
    r"|\s+[／/]\s+"
    r"|\s+[·•]\s+"
    r"|\s+:\s+"
    r"|\s*：\s*"
)

# 括號群組（()、[]、（）、【】、「」、『』），常包著「官方MV / 歌詞版 / feat.」等雜訊
_BRACKET = re.compile(r"[\(\[（【「『][^()\[\]（）【】「」『』]*[\)\]）】」』]")

# 中／日式標題的全形括號：「歌手【歌名】」「YOASOBI「アイドル」」裡頭通常就是歌名
_TITLE_BRACKET = re.compile(r"[【「『〈《]([^【】「」『』〈〉《》]+)[】」』〉》]")

# 英文雜訊關鍵字（用詞界避免誤殺，如 soft 內含 ft）
_LATIN_NOISE = re.compile(
    r"(?i)\b("
    r"official(\s+(music\s+)?(video|audio|mv|lyric\s*video|visuali[sz]er))?"
    r"|music\s*video|lyric\s*video|lyrics?|audio|visuali[sz]er"
    r"|m/?v|hd|hq|4k|8k|1080p|720p|vevo|hi-?res|high\s*quality"
    r"|remaster(ed)?|explicit|clean|radio\s*edit|album\s*version"
    r"|live|cover|karaoke|instrumental|performance|stage|dance\s*practice"
    r"|shorts?|full\s*(song|version)?|version|with\s+lyrics|o\.?s\.?t"
    r")\b"
)

_INLINE_LATIN_NOISE = re.compile(
    r"(?i)\b("
    r"official(\s+(music\s+)?(video|audio|mv|lyric\s*video|visuali[sz]er))?"
    r"|music\s*video|lyric\s*video|lyrics?|audio|visuali[sz]er"
    r"|m/?v|hd|hq|4k|8k|1080p|720p|vevo|hi-?res|high\s*quality"
    r"|explicit|clean|with\s+lyrics|o\.?s\.?t"
    r")\b"
)

_FEATURE_TAIL = re.compile(
    r"(?i)\s*(?:[\(\[（【]\s*)?"
    r"(?:feat\.?|ft\.?|featuring|with|w/)\s+.+?"
    r"(?:\s*[\)\]）】])?\s*$"
)

_LEADING_NOISE = re.compile(
    r"(?i)^\s*(?:"
    r"official\s+|music\s+video\s*|mv\s*|m/v\s*|lyrics?\s*|audio\s*"
    r"|hd\s*|hq\s*|4k\s*|8k\s*"
    r")+"
)

_TRAILING_LABEL = re.compile(
    r"(?i)\s*(?:"
    r"[-–—~_|｜:：]\s*)?"
    r"(?:official|music\s*video|lyric\s*video|lyrics?|audio|mv|m/v|visuali[sz]er"
    r"|hd|hq|4k|8k|1080p|720p|remaster(?:ed)?"
    r")\s*$"
)

_TRAILING_VERSION_LABEL = re.compile(
    r"(?i)\s*[-–—~_|｜:：]\s*"
    r"(?:live|cover|karaoke|instrumental|performance|stage|radio\s*edit"
    r"|album\s*version|full\s*(?:song|version)?|version)\s*$"
)

# 中文雜訊關鍵字（CJK 之間沒有 \b 詞界，改用子字串判斷）
_CJK_NOISE = (
    "官方", "高清", "歌詞", "動態歌詞", "完整版", "無損", "字幕",
    "純音樂", "伴奏", "中字", "中文字幕", "高畫質", "正式版", "官方版",
    # 影視／作品註記：常以「(戲劇《X》插曲)」「(電影主題曲)」形式出現，非歌名
    "主題曲", "片頭曲", "片尾曲", "插曲", "配樂", "原聲帶", "原聲音樂",
    "戲劇", "電視劇", "電影", "劇集", "動畫", "廣告曲", "片頭", "片尾",
)

# 偵測「中文歌名 + 空白 + 英文翻譯」這種雙語標題，取前面的中文主名
_CJK = r"぀-ヿㇰ-ㇿ㐀-䶿一-鿿가-힯"
_BILINGUAL = re.compile(
    rf"^([{_CJK}][{_CJK}0-9\s·、，,。.!！?？~～+＋'’\"\-]*?)\s+[A-Za-z(].*$"
)


def _strip_inline_noise(s):
    """移除字串內的雜訊關鍵字，回傳乾淨片段。"""
    s = _FEATURE_TAIL.sub("", s or "")
    s = _LEADING_NOISE.sub("", s)
    s = _TRAILING_LABEL.sub("", s)
    s = _TRAILING_VERSION_LABEL.sub("", s)
    s = _INLINE_LATIN_NOISE.sub(" ", s)
    for k in _CJK_NOISE:
        s = s.replace(k, "")
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip(" -–—|｜·•　:：")


def _strip_brackets(title):
    """移除標題中『含雜訊或為空』的括號群組（保留像 feat. 以外的有意義內容）。"""
    def repl(m):
        inner = m.group(0)[1:-1].strip()
        if not inner:
            return ""
        if _LATIN_NOISE.search(inner) or any(k in inner for k in _CJK_NOISE):
            return ""
        return m.group(0)
    prev, t = None, title or ""
    while prev != t:
        prev, t = t, _BRACKET.sub(repl, t)
    return re.sub(r"\s{2,}", " ", t).strip()


def _metadata_value(*values):
    """從 yt-dlp 可能提供的欄位中挑第一個有效值。"""
    for value in values:
        if isinstance(value, list):
            value = ", ".join(str(v).strip() for v in value if str(v).strip())
        value = (value or "").strip()
        if value:
            return value
    return ""


def _primary_title(song):
    """雙語標題（中文 + 英譯）只取中文主名，讓玩家輸入中文也能答對。"""
    m = _BILINGUAL.match(song or "")
    if m:
        head = m.group(1).strip(" ·、，,。.!！?？~～+＋'’\"-")
        if len(head) >= 2:
            return head
    return song


def _clean_channel(channel):
    """把頻道名清成可當歌手的字串：去掉「- Topic」「VEVO」「Official…」等尾綴。"""
    ch = (channel or "").strip()
    ch = re.sub(r"^https?://\S+$", "", ch)
    ch = re.sub(r"\s*-\s*Topic$", "", ch, flags=re.I)
    ch = re.sub(r"\s*Topic\s*$", "", ch, flags=re.I)
    ch = re.sub(r"\s*-\s*Official.*$", "", ch, flags=re.I)
    ch = re.sub(r"\s*VEVO$", "", ch, flags=re.I)
    ch = re.sub(r"\s*(Official|官方)?\s*(Channel|頻道)$", "", ch, flags=re.I)
    return _strip_inline_noise(ch).strip()


def _inside_paren(text, pos):
    """pos 之前的小括號是否尚未閉合（即該位置位在「(...)」註記內）。"""
    opens = text.count("(", 0, pos) + text.count("（", 0, pos)
    closes = text.count(")", 0, pos) + text.count("）", 0, pos)
    return opens > closes


def _finalize(song, artist):
    """去掉首尾殘留的全形括號，並避免歌名＝歌手。"""
    edge = " 《》〈〉【】「」『』·、，,。.!！?？~～-"
    song = _strip_inline_noise(song).strip(edge)
    artist = _strip_inline_noise(artist).strip(edge)
    return song, ("" if _eq(song, artist) else artist)


def parse_entry(title, channel="", uploader="", **meta):
    """把一首影片的標題/頻道拆成 (歌名, 歌手)。"""
    meta_song = _metadata_value(
        meta.get("track"), meta.get("track_name"), meta.get("alt_title")
    )
    meta_artist = _metadata_value(
        meta.get("artist"), meta.get("artists"), meta.get("creator"),
        meta.get("album_artist")
    )
    if meta_song:
        return _finalize(_primary_title(meta_song), meta_artist or _clean_channel(channel or uploader))

    raw_ch = (channel or uploader or "").strip()

    # YouTube Music 自動產生的「<歌手> - Topic」頻道：頻道名就是歌手
    m = re.match(r"(.+?)\s*-\s*Topic$", raw_ch, flags=re.I)
    topic = m.group(1).strip() if m else None

    clean = _strip_brackets(title or "")

    # 中／日式「歌手【歌名】」：全形括號內視為歌名，括號前（或後）為歌手。
    # 但若該括號位在「(戲劇《X》插曲)」這種小括號註記內，那是作品名而非歌名，跳過。
    mb = next((x for x in _TITLE_BRACKET.finditer(clean)
               if not _inside_paren(clean, x.start())), None)
    if mb:
        inside = _strip_inline_noise(mb.group(1))
        before = _strip_inline_noise(clean[:mb.start()])
        after = _strip_inline_noise(clean[mb.end():])
        if inside:
            song = _primary_title(inside).strip()
            artist = (topic or before or after or _clean_channel(raw_ch)).strip()
            return _finalize(song, artist)

    parts = []
    for p in _SEP.split(clean):
        c = _strip_inline_noise(p)
        if c:
            parts.append(c)
    if not parts:
        parts = [_strip_inline_noise(clean) or (clean.strip() or (title or "").strip())]

    join = lambda xs: " - ".join(xs).strip()

    ch = _clean_channel(raw_ch)

    if topic:
        artist = _clean_channel(topic)
        if len(parts) >= 2 and _related_name(parts[0], topic):
            song = join(parts[1:])
        elif len(parts) >= 2 and _related_name(parts[-1], topic):
            song = join(parts[:-1])
        else:
            song = join(parts)
    elif len(parts) >= 2:
        left, right = parts[0], join(parts[1:])
        # 頻道名出現在其中一半時，可用來判斷哪邊是歌手。
        if ch and _related_name(left, ch) and not _related_name(right, ch):
            artist, song = left, right
        elif ch and _related_name(right, ch) and not _related_name(left, ch):
            artist, song = right, left
        else:
            artist, song = left, right
    else:
        song = parts[0]
        artist = ch

    return _finalize(_primary_title(song).strip(), artist)


def _entry_url(e):
    """把 yt-dlp entry 轉成穩定可播放/可再解析的 YouTube 連結。"""
    vid = e.get("id")
    if vid and re.fullmatch(r"[\w-]{11}", str(vid)):
        return f"https://www.youtube.com/watch?v={vid}"
    url = (e.get("webpage_url") or e.get("url") or "").strip()
    if re.fullmatch(r"[\w-]{11}", url):
        return f"https://www.youtube.com/watch?v={url}"
    return url


def _parse_info(e):
    """從 yt-dlp entry/detail info 拆出 (song, artist)。"""
    return parse_entry(
        e.get("title", ""), e.get("channel", ""), e.get("uploader", ""),
        track=e.get("track"), track_name=e.get("track_name"),
        alt_title=e.get("alt_title"), artist=e.get("artist"),
        artists=e.get("artists"), creator=e.get("creator"),
        album_artist=e.get("album_artist"),
    )


def _fetch_video_detail(url):
    """補抓單曲詳細資料；失敗時回傳 None，不中斷整份播放清單匯入。"""
    if not url:
        return None
    try:
        with yt_dlp.YoutubeDL(VIDEO_DETAIL_OPTS) as y:
            return y.extract_info(url, download=False)
    except Exception:
        return None


# ---- 抓播放清單並轉成題目 --------------------------------------------------
# Spotify 歌名常帶版本尾巴：「Never Gonna Give You Up - 2022 Remaster」「… - Live」
_SPOTIFY_VERSION_TAIL = re.compile(
    r"\s+-\s+(?:\d{4}\s+)?(?:remaster(?:ed)?|live|mono|stereo|radio edit|single version|"
    r"album version|acoustic|.*\bversion|.*\bremaster(?:ed)?|from\s.+)\b.*$",
    re.IGNORECASE,
)


_FEAT_PAREN = re.compile(r"\s*[\(\[（【]\s*(?:feat|ft|with)\.?\s[^)\]）】]*[\)\]）】]", re.IGNORECASE)


def clean_spotify_title(title):
    t = _SPOTIFY_VERSION_TAIL.sub("", title or "").strip()
    t = _FEAT_PAREN.sub("", t).strip()
    t = _strip_brackets(t) or t
    return _primary_title(t).strip() or (title or "").strip()


def from_spotify(url, limit=None):
    """Spotify 歌單／專輯／藝人／單曲 → (標題, [{url: 搜尋字串, song, artist}, ...])。"""
    name, songs = spotify.fetch(url, limit)
    entries, seen = [], set()
    for sng in songs:
        song = clean_spotify_title(sng["title"])
        key = (_norm(song), _norm(sng["artist"]))
        if not song or key in seen:
            continue
        seen.add(key)
        entries.append({"url": sng["query"], "song": song, "artist": sng["artist"]})
    return f"Spotify：{name}", entries


def from_playlist(url, limit=None):
    """解析 YouTube / YouTube Music 播放清單（或 Spotify 連結），
    回傳 (清單標題, [{url, song, artist}, ...])。

    limit: 最多取幾首（None=全部）。會依影片 ID 去除重複。
    """
    if spotify.is_spotify(url):
        return from_spotify(url, limit)
    opts = dict(PLAYLIST_OPTS)
    if limit:
        opts["playlistend"] = int(limit)
    with yt_dlp.YoutubeDL(opts) as y:
        data = y.extract_info(url, download=False)

    title = data.get("title") or "播放清單"
    raw = data.get("entries")
    if raw is None:                      # 不是清單（單一影片）也照樣產生一題
        raw = [data]

    entries, seen = [], set()
    for e in raw:
        if not e:
            continue
        vid = e.get("id")
        if vid and vid in seen:
            continue
        link = _entry_url(e)
        if not link:
            continue
        song, artist = _parse_info(e)

        # PLAYLIST_OPTS 使用 extract_flat 以加快清單載入，但 flat entry 常沒有
        # channel/uploader/artist。歌手缺失時補抓該影片詳細資料，再拆一次。
        if not artist:
            detail = _fetch_video_detail(link)
            if detail:
                detail_song, detail_artist = _parse_info(detail)
                song = detail_song or song
                artist = detail_artist or artist
        if not song:
            continue
        if vid:
            seen.add(vid)
        entries.append({"url": link, "song": song, "artist": artist})
        if limit and len(entries) >= int(limit):
            break
    return title, entries


def to_text(title, entries):
    """把題目轉成 quizstore 可再解析的純文字（每行：連結 | 歌名 | 歌手）。"""
    lines = [
        f"# 由播放清單「{title}」自動產生 — 每行：連結 | 歌名 | 歌手",
        "# 自動拆解可能不完美，可直接修改本檔後重新匯入 / 儲存。",
    ]
    for e in entries:
        artist = e.get("artist", "")
        lines.append(f"{e['url']} | {e['song']}" + (f" | {artist}" if artist else ""))
    return "\n".join(lines) + "\n"
