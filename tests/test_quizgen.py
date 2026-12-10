import unittest
from unittest import mock

from core import quizgen
from core.quizgen import parse_entry, to_text


class QuizgenParseEntryTests(unittest.TestCase):
    def assertParsed(self, title, channel, song, artist="", **meta):
        self.assertEqual(parse_entry(title, channel, **meta), (song, artist))

    def test_artist_dash_song(self):
        self.assertParsed(
            "周杰倫 - 晴天 (Official MV)",
            "杰威爾音樂 JVR Music",
            "晴天",
            "周杰倫",
        )

    def test_song_dash_artist_uses_channel_to_reverse(self):
        self.assertParsed(
            "晴天 - 周杰倫",
            "周杰倫 Jay Chou",
            "晴天",
            "周杰倫",
        )

    def test_topic_channel_uses_channel_as_artist(self):
        self.assertParsed("アイドル", "YOASOBI - Topic", "アイドル", "YOASOBI")

    def test_japanese_title_brackets(self):
        self.assertParsed(
            "YOASOBI「アイドル」Official Music Video",
            "Ayase / YOASOBI",
            "アイドル",
            "YOASOBI",
        )

    def test_fullwidth_title_brackets(self):
        self.assertParsed(
            "周杰倫【晴天】官方 MV",
            "杰威爾音樂 JVR Music",
            "晴天",
            "周杰倫",
        )

    def test_slash_separator_song_artist(self):
        self.assertParsed(
            "Lemon / 米津玄師",
            "Kenshi Yonezu 米津玄師",
            "Lemon",
            "米津玄師",
        )

    def test_middot_separator_song_artist(self):
        self.assertParsed(
            "Ditto · NewJeans",
            "NewJeans",
            "Ditto",
            "NewJeans",
        )

    def test_colon_separator(self):
        self.assertParsed("Aimer：残響散歌", "Aimer Official", "残響散歌", "Aimer")

    def test_feature_tail_removed_from_song(self):
        self.assertParsed(
            "Ed Sheeran - Shape of You feat. Stormzy",
            "Ed Sheeran",
            "Shape of You",
            "Ed Sheeran",
        )

    def test_real_song_word_live_is_preserved(self):
        self.assertParsed(
            "One Direction - Live While We're Young",
            "One Direction",
            "Live While We're Young",
            "One Direction",
        )

    def test_real_song_ending_with_live_is_preserved(self):
        self.assertParsed("Artist - Born to Live", "Artist", "Born to Live", "Artist")

    def test_dash_live_version_is_removed(self):
        self.assertParsed("Artist - Song - Live", "Artist", "Song", "Artist")

    def test_yt_dlp_metadata_wins_when_available(self):
        self.assertEqual(
            parse_entry(
                "Some noisy upload title",
                "Random Uploads",
                track="Bad Apple!!",
                artist=["nomico", "Masayoshi Minoshima"],
            ),
            ("Bad Apple", "nomico, Masayoshi Minoshima"),
        )

    def test_to_text_roundtrip_shape(self):
        text = to_text("Test", [{"url": "https://youtu.be/x", "song": "Song", "artist": "Artist"}])
        self.assertIn("https://youtu.be/x | Song | Artist", text)

    def test_from_playlist_fetches_detail_when_flat_entry_has_no_artist(self):
        class FakeYoutubeDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def extract_info(self, url, download=False):
                if url == "playlist-url":
                    return {
                        "title": "My list",
                        "entries": [{"id": "abc123def45", "title": "アイドル"}],
                    }
                return {
                    "id": "abc123def45",
                    "title": "アイドル",
                    "channel": "YOASOBI - Topic",
                }

        with mock.patch("core.quizgen.yt_dlp.YoutubeDL", FakeYoutubeDL):
            title, entries = quizgen.from_playlist("playlist-url")

        self.assertEqual(title, "My list")
        self.assertEqual(entries, [{
            "url": "https://www.youtube.com/watch?v=abc123def45",
            "song": "アイドル",
            "artist": "YOASOBI",
        }])


if __name__ == "__main__":
    unittest.main()
