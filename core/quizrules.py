"""猜歌規則：答案比對、計分、難度設定（純函式，方便測試）。

計分：
  - 答對歌名：3 ～ 10 分，越快越高（剛開始播就答對 ≈ 10 分，時間快到才答對 ≈ 3 分）。
  - 猜中歌手：+2 分，每人每題一次，且只在「歌手提示公布前」有效。
難度：
  - 簡單：每題 40 秒、完整播放、半場給歌手提示
  - 普通：每題 30 秒、完整播放、半場給歌手提示
  - 困難：每題 25 秒、只播 10 秒片段、不給提示
  每一項都可以在開局時個別覆寫（秒數 / 片段長度 / 是否提示）。
"""

import difflib
import re

SONG_BASE = 3          # 答對歌名的保底分數
SONG_BONUS = 7         # 速度加成上限（剩餘時間比例 × 這個數）
ARTIST_POINTS = 2      # 猜中歌手的分數

SECONDS_RANGE = (10, 120)
CLIP_MIN = 3           # 片段最短 3 秒（0 = 不限制，完整播放）

DIFFICULTIES = {
    "easy":   {"label": "簡單", "seconds": 40, "clip": 0,  "hint": True},
    "normal": {"label": "普通", "seconds": 30, "clip": 0,  "hint": True},
    "hard":   {"label": "困難", "seconds": 25, "clip": 10, "hint": False},
}
DEFAULT_DIFFICULTY = "normal"


# ---- 答案比對 ----------------------------------------------------------------
def norm(s):
    """正規化答案：轉小寫、去括號內容、去標點與空白，方便比對。"""
    s = (s or "").lower().strip()
    s = re.sub(r"[\(\（\[【].*?[\)\）\]】]", "", s)   # 去掉 (feat. ...) 之類
    s = re.sub(r"[\W_]", "", s, flags=re.UNICODE)     # 只留文字/數字/中日韓
    return s


def is_correct(guess, song):
    """歌名是否答對（允許少許錯字、多打或少打一部分）。"""
    g, t = norm(guess), norm(song)
    if not g or not t:
        return False
    if g == t:
        return True
    if len(g) >= 3 and (g in t or t in g):     # 含有對方（夠長才算，避免亂猜命中）
        return True
    return difflib.SequenceMatcher(None, g, t).ratio() >= 0.85


_ARTIST_SPLIT = re.compile(
    r"\s*(?:,|，|、|&|＆|/|／|×|\+|\bx\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b|\band\b)\s*",
    re.IGNORECASE,
)
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")


def split_artists(artist):
    """「A, B & C feat. D」→ ["A", "B", "C", "D"]"""
    parts = [p.strip() for p in _ARTIST_SPLIT.split(artist or "")]
    return [p for p in parts if p]


def artist_hit(guess, artist):
    """猜測內容是否包含歌手（任一位合作歌手也算）。

    比對比歌名嚴格：短的英文名（例如 Ado）必須是完整的一個字，
    避免「shadow」這種剛好含有 ado 的猜測被誤判。
    """
    if not artist:
        return False
    g = norm(guess)
    if not g:
        return False
    tokens = {norm(t) for t in re.split(r"[\s,，、/&＆+]+", guess or "") if t.strip()}
    candidates = split_artists(artist)
    if artist not in candidates:
        candidates.append(artist)
    for part in candidates:
        p = norm(part)
        if len(p) < 2:
            continue
        if g == p or p in tokens:
            return True
        if p in g and (len(p) >= 4 or _CJK.search(p)):
            return True
        if len(g) >= 3 and difflib.SequenceMatcher(None, g, p).ratio() >= 0.88:
            return True
    return False


# ---- 計分 --------------------------------------------------------------------
def song_points(elapsed, seconds):
    """答對歌名的分數：越快越高（3 ～ 10 分）。"""
    if seconds <= 0:
        return SONG_BASE
    left = max(0.0, min(1.0, 1 - elapsed / seconds))
    return SONG_BASE + round(SONG_BONUS * left)


# ---- 難度 --------------------------------------------------------------------
def resolve_options(difficulty=None, seconds=None, clip=None, hint=None):
    """依難度預設值與使用者覆寫值，算出這一局實際使用的設定。"""
    key = difficulty if difficulty in DIFFICULTIES else DEFAULT_DIFFICULTY
    preset = DIFFICULTIES[key]
    secs = preset["seconds"] if seconds in (None, "", 0) else int(seconds)
    secs = max(SECONDS_RANGE[0], min(SECONDS_RANGE[1], secs))
    c = preset["clip"] if clip in (None, "") else int(clip)
    if c <= 0:
        c = 0
    else:
        c = max(CLIP_MIN, min(secs, c))
    h = preset["hint"] if hint is None else bool(hint)
    return {"difficulty": key, "seconds": secs, "clip": c, "hint": h}


def describe(opts):
    """「困難 · 每題 25 秒 · 只播 10 秒 · 無提示」"""
    label = DIFFICULTIES.get(opts.get("difficulty"), DIFFICULTIES[DEFAULT_DIFFICULTY])["label"]
    clip = f"只播 {opts['clip']} 秒" if opts.get("clip") else "完整播放"
    hint = "半場提示歌手" if opts.get("hint") else "無提示"
    return f"{label} · 每題 {opts['seconds']} 秒 · {clip} · {hint}"


SCORING_TEXT = (f"答對歌名 {SONG_BASE}～{SONG_BASE + SONG_BONUS} 分（越快越高）；"
                f"提示公布前猜中歌手 +{ARTIST_POINTS} 分")
