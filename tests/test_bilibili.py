import io
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from core import bilibili


class BilibiliRelatedTests(unittest.TestCase):
    def test_recommendations_skip_av_and_bv_links_already_in_the_queue(self):
        payload = {"code": 0, "data": [
            {"bvid": "BV13x41117TL", "aid": 8903802},
            {"bvid": "BV1sx411r7pG", "aid": 9181923},
            {"bvid": "BV1ys411a7Q8"},
            {"bvid": "BV1ys411a7Q8"},
            {"bvid": "BV1Kx411v7Ar"},
        ]}
        response = io.BytesIO(json.dumps(payload).encode())
        with patch("core.bilibili.urlopen", return_value=response) as urlopen:
            urls = bilibili.fetch_related(
                "https://www.bilibili.com/video/av8903802",
                ["https://www.bilibili.com/video/BV1sx411r7pG?p=2"],
            )

        request = urlopen.call_args.args[0]
        self.assertEqual(parse_qs(urlsplit(request.full_url).query), {"aid": ["8903802"]})
        self.assertEqual(urls, [
            "https://www.bilibili.com/video/BV1ys411a7Q8",
            "https://www.bilibili.com/video/BV1Kx411v7Ar",
        ])

    def test_international_recommendations_use_only_new_related_video_links(self):
        response = io.BytesIO(b"""
            <a href="/en/video/123?bstar_from=bstar-web.ugc-video-detail.related-recommend.all">Seed</a>
            <a href="/en/video/456?bstar_from=bstar-web.ugc-video-detail.related-recommend.all">Queued</a>
            <a href="/en/video/789">Unrelated</a>
            <a href="https://example.org/en/video/987?bstar_from=related-recommend">Other site</a>
            <a href="/en/video/321?bstar_from=bstar-web.ugc-video-detail.related-recommend.all">Next</a>
            <a href="/id/video/321?bstar_from=bstar-web.ugc-video-detail.related-recommend.all">Same video</a>
        """)
        with patch("core.bilibili.urlopen", return_value=response):
            urls = bilibili.fetch_related(
                "https://www.bilibili.tv/en/video/123",
                ["https://www.biliintl.com/id/video/456"],
            )

        self.assertEqual(urls, ["https://www.bilibili.tv/en/video/321"])
