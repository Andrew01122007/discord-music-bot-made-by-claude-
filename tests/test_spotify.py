import json
import unittest
from unittest import mock

from core import quizgen, spotify


def _embed_html(entity):
    data = {"props": {"pageProps": {"state": {"data": {"entity": entity}}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


PLAYLIST = {
    "name": "測試歌單", "type": "playlist",
    "trackList": [
        {"title": "Babydoll", "subtitle": "Jamie Miller", "duration": 178822},
        {"title": "BbY WOW", "subtitle": "KAROL G,\xa0Judeline,\xa0rusowsky", "duration": 225834},
        {"title": "", "subtitle": "skip me"},
    ],
}
TRACK = {"name": "Never Gonna Give You Up - 2022 Remaster", "type": "track",
         "artists": [{"name": "Rick Astley"}], "duration": 213573}


class ParseUrlTests(unittest.TestCase):
    def test_kinds(self):
        sid = "37i9dQZF1DXcBWIGoYBM5M"
        self.assertEqual(spotify.parse(f"https://open.spotify.com/playlist/{sid}?si=abc"), ("playlist", sid))
        self.assertEqual(spotify.parse(f"https://open.spotify.com/intl-zh-tw/album/{sid}"), ("album", sid))
        self.assertEqual(spotify.parse(f"https://open.spotify.com/embed/track/{sid}"), ("track", sid))
        self.assertEqual(spotify.parse(f"spotify:artist:{sid}"), ("artist", sid))
        self.assertIsNone(spotify.parse("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertIsNone(spotify.parse("周杰倫 晴天"))

    def test_collection(self):
        sid = "37i9dQZF1DXcBWIGoYBM5M"
        self.assertTrue(spotify.is_collection(f"https://open.spotify.com/playlist/{sid}"))
        self.assertFalse(spotify.is_collection(f"https://open.spotify.com/track/{sid}"))


class EmbedParseTests(unittest.TestCase):
    def test_playlist(self):
        name, songs = spotify.parse_embed_html("playlist", _embed_html(PLAYLIST))
        self.assertEqual(name, "測試歌單")
        self.assertEqual(len(songs), 2)
        self.assertEqual(songs[1]["artist"], "KAROL G, Judeline, rusowsky")
        self.assertEqual(songs[1]["query"], "KAROL G - BbY WOW")
        self.assertEqual(songs[0]["duration"], 179)

    def test_track(self):
        name, songs = spotify.parse_embed_html("track", _embed_html(TRACK))
        self.assertEqual(songs[0]["query"], "Rick Astley - Never Gonna Give You Up - 2022 Remaster")

    def test_bad_page(self):
        with self.assertRaises(spotify.SpotifyError):
            spotify.parse_embed_html("playlist", "<html>nothing</html>")

    def test_fetch_uses_embed_without_keys(self):
        url = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
        with mock.patch.object(spotify, "CLIENT_ID", ""), \
             mock.patch.object(spotify, "_http", return_value=_embed_html(PLAYLIST)) as http:
            name, songs = spotify.fetch(url, limit=1)
        self.assertIn("/embed/playlist/", http.call_args[0][0])
        self.assertEqual(len(songs), 1)
        self.assertEqual(spotify.to_entries(songs), [{"title": "Jamie Miller - Babydoll",
                                                       "url": "Jamie Miller - Babydoll"}])


class QuizImportTests(unittest.TestCase):
    def test_from_spotify(self):
        songs = [spotify._song("Never Gonna Give You Up - 2022 Remaster", ["Rick Astley"]),
                 spotify._song("Global Warming (feat. Sensato)", ["Pitbull", "Sensato"]),
                 spotify._song("Never Gonna Give You Up", ["Rick Astley"])]   # 重複
        with mock.patch.object(spotify, "fetch", return_value=("歌單", songs)):
            title, entries = quizgen.from_playlist("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")
        self.assertEqual(title, "Spotify：歌單")
        self.assertEqual([e["song"] for e in entries], ["Never Gonna Give You Up", "Global Warming"])
        self.assertEqual(entries[1]["artist"], "Pitbull, Sensato")
        self.assertEqual(entries[0]["url"], "Rick Astley - Never Gonna Give You Up - 2022 Remaster")


if __name__ == "__main__":
    unittest.main()
