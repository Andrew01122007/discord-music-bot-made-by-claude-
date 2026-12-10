import unittest

from core import quizrules
from core.quizrules import artist_hit, describe, is_correct, resolve_options, song_points


class SongPointsTests(unittest.TestCase):
    def test_faster_is_more(self):
        self.assertEqual(song_points(0, 30), 10)
        self.assertEqual(song_points(15, 30), 3 + round(7 * 0.5))
        self.assertEqual(song_points(30, 30), 3)
        self.assertEqual(song_points(99, 30), 3)          # 超時也有保底
        self.assertGreater(song_points(2, 30), song_points(20, 30))


class ArtistHitTests(unittest.TestCase):
    def test_exact_and_case(self):
        self.assertTrue(artist_hit("周杰倫", "周杰倫"))
        self.assertTrue(artist_hit("yoasobi", "YOASOBI"))

    def test_collaborators(self):
        self.assertTrue(artist_hit("Judeline", "KAROL G, Judeline, rusowsky"))
        self.assertTrue(artist_hit("sensato", "Pitbull feat. Sensato"))

    def test_inside_longer_guess(self):
        self.assertTrue(artist_hit("晴天 周杰倫", "周杰倫"))
        self.assertTrue(artist_hit("I think it's Pitbull", "Pitbull"))

    def test_short_latin_name_needs_whole_word(self):
        self.assertTrue(artist_hit("Ado", "Ado"))
        self.assertTrue(artist_hit("唱 ado", "Ado"))
        self.assertFalse(artist_hit("shadow", "Ado"))

    def test_no_artist(self):
        self.assertFalse(artist_hit("anything", ""))
        self.assertFalse(artist_hit("", "周杰倫"))


class IsCorrectTests(unittest.TestCase):
    def test_variants(self):
        self.assertTrue(is_correct("晴天", "晴天"))
        self.assertTrue(is_correct("never gonna give you up", "Never Gonna Give You Up (Remastered)"))
        self.assertFalse(is_correct("雨天", "晴天"))


class DifficultyTests(unittest.TestCase):
    def test_presets(self):
        self.assertEqual(resolve_options("hard"), {"difficulty": "hard", "seconds": 25, "clip": 10, "hint": False})
        self.assertEqual(resolve_options(None)["difficulty"], "normal")
        self.assertEqual(resolve_options("bogus")["seconds"], 30)

    def test_overrides_and_clamps(self):
        o = resolve_options("easy", seconds=200, clip=1, hint=False)
        self.assertEqual(o["seconds"], 120)
        self.assertEqual(o["clip"], quizrules.CLIP_MIN)
        self.assertFalse(o["hint"])
        self.assertEqual(resolve_options("hard", clip=0)["clip"], 0)           # 0 = 完整播放
        self.assertEqual(resolve_options("normal", seconds=15, clip=60)["clip"], 15)  # 片段不超過每題秒數

    def test_describe(self):
        self.assertEqual(describe(resolve_options("hard")), "困難 · 每題 25 秒 · 只播 10 秒 · 無提示")
        self.assertIn("完整播放", describe(resolve_options("easy")))


if __name__ == "__main__":
    unittest.main()
