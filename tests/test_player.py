import asyncio
import shlex
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.player import FFMPEG_BEFORE, GuildPlayer, Track, download_audio


class TrackTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_uses_public_headers_from_extractor(self):
        url = "https://www.bilibili.com/video/BV123?p=2"
        with patch("core.player.ytdl.extract_info", return_value={
            "url": "https://media.example/audio.m4a",
            "webpage_url": url,
            "http_headers": {
                "referer": url,
                "User-Agent": "Example Browser's User Agent",
                "Cookie": "private",
                "Origin": "https://www.bilibili.com\r\nUnwanted-Header: injected",
            },
        }):
            track = await Track.from_query(url, None, asyncio.get_running_loop())

        self.assertEqual(shlex.split(track.stream_before_options), shlex.split(FFMPEG_BEFORE) + [
            "-headers", f"referer: {url}\r\nUser-Agent: Example Browser's User Agent\r\n",
        ])

    def test_stream_without_headers_keeps_default_options(self):
        track = Track("https://media.example/audio.m4a", "Song", "https://example.com", 60, None)
        self.assertEqual(track.stream_before_options, FFMPEG_BEFORE)

    def test_source_name_uses_the_page_url(self):
        for url, source in (
            ("https://youtu.be/example", "YouTube"),
            ("https://music.youtube.com/watch?v=example", "YouTube"),
            ("https://www.bilibili.com/video/BV123", "Bilibili"),
            ("https://b23.tv/example", "Bilibili"),
            ("https://www.bilibili.tv/en/video/123", "Bilibili"),
            ("https://on.soundcloud.com/example", "SoundCloud"),
            ("https://artist.bandcamp.com/track/song", "Bandcamp"),
            ("https://www.youtube.com.example.org/watch", "youtube.com.example.org"),
            ("", "未知"),
        ):
            with self.subTest(url=url):
                track = Track("https://media.example/audio.m4a", "Song", url, 60, None)
                self.assertEqual(track.source_name, source)

    async def test_spotify_lookup_uses_the_resolved_playback_source(self):
        url = "https://open.spotify.com/track/0123456789abcdefghijkl"
        info = {
            "url": "https://googlevideo.example/audio.m4a",
            "webpage_url": "https://www.youtube.com/watch?v=example",
        }
        with (
            patch("core.player.spotify.fetch", return_value=("Song", [{"query": "Artist Song"}])),
            patch("core.player.ytdl.extract_info", return_value={"entries": [info]}) as extract,
        ):
            track = await Track.from_query(url, None, asyncio.get_running_loop())

        extract.assert_called_once_with("ytsearch1:Artist Song", download=False)
        self.assertEqual(track.source_name, "YouTube")

    async def test_bilibili_stream_uses_a_bounded_range(self):
        url = "https://www.bilibili.com/video/BV123"
        media = "https://media.example/audio.m4a"
        headers = {"Referer": url}
        info = {"url": media, "webpage_url": url, "protocol": "https", "http_headers": headers}
        response = Mock(status=206, headers={"Content-Range": "bytes 0-0/12345"})
        with (
            patch("core.player.ytdl.extract_info", return_value=info),
            patch("core.player.ytdl.urlopen") as urlopen,
        ):
            urlopen.return_value.__enter__.return_value = response
            track = await Track.from_query(url, None, asyncio.get_running_loop())

        request = urlopen.call_args.args[0]
        self.assertEqual(request.url, media)
        self.assertEqual(request.headers["Range"], "bytes=0-0")
        self.assertEqual(request.headers["Referer"], url)
        self.assertEqual(headers, {"Referer": url})
        options = shlex.split(track.stream_before_options)
        self.assertEqual(options[options.index("-end_offset") + 1], "12345")


class PlayerEmbedTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_field_follows_the_current_track(self):
        bot = SimpleNamespace(loop=asyncio.get_running_loop(), wait_until_ready=asyncio.Event().wait)
        player = GuildPlayer(bot, SimpleNamespace(voice_client=None), None)
        self.addCleanup(player.cleanup)

        self.assertFalse(player.make_embed().fields)
        player.tracks = [
            Track("https://media.example/audio.m4a", "First", "https://youtu.be/example", 60, None),
            Track("https://media.example/audio.m4a", "Second", "https://b23.tv/example", 60, None),
        ]
        for index, source in enumerate(("YouTube", "Bilibili")):
            with self.subTest(source=source):
                player.index = index
                fields = {field.name: field.value for field in player.make_embed().fields}
                self.assertEqual(fields["來源"], source)


class DownloadTests(unittest.TestCase):
    def test_only_bilibili_downloads_enable_http_chunks(self):
        for url, chunked in (
            ("https://www.bilibili.com/video/BV123?p=2", True),
            ("https://b23.tv/abc", True),
            ("https://www.youtube.com/watch?v=example", False),
            ("https://example.com/?url=https://www.bilibili.com", False),
        ):
            with self.subTest(url=url), patch("core.player.yt_dlp.YoutubeDL") as factory:
                ytdl = factory.return_value.__enter__.return_value
                ytdl.extract_info.return_value = info = {"id": "song", "ext": "m4a"}
                ytdl.prepare_filename.return_value = "song.m4a"

                self.assertEqual(download_audio(url, "cache"), "song.m4a")
                opts = factory.call_args.args[0]
                self.assertEqual("http_chunk_size" in opts, chunked)
                ytdl.extract_info.assert_called_once_with(url, download=True)
                ytdl.prepare_filename.assert_called_once_with(info)


class AutoplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        loop = asyncio.get_running_loop()
        bot = SimpleNamespace(loop=loop, wait_until_ready=asyncio.Event().wait)
        guild = SimpleNamespace(voice_client=SimpleNamespace(is_connected=lambda: True))
        self.player = GuildPlayer(bot, guild, None)
        self.player.autoplay = True
        self.addCleanup(self.player.cleanup)

    async def test_bilibili_autoplay_skips_unplayable_recommendations(self):
        seed_url = "https://www.bilibili.com/video/BV13x41117TL"
        failed_url = "https://www.bilibili.com/video/BV1sx411r7pG"
        next_url = "https://www.bilibili.com/video/BV1ys411a7Q8"
        seed = Track("https://media.example/audio.m4a", "Seed", seed_url, 60, None)
        next_track = Track("https://media.example/next.m4a", "Next", next_url, 60, "自動播放")
        self.player.tracks.append(seed)
        with (
            patch("core.player.bilibili.fetch_related", return_value=[failed_url, next_url]) as related,
            patch.object(Track, "from_query", side_effect=[ValueError("Unavailable"), next_track]) as resolve,
        ):
            await self.player._play_once()

        related.assert_called_once_with(seed_url, [seed_url])
        self.assertEqual([call.args[0] for call in resolve.await_args_list], [failed_url, next_url])
        self.assertEqual(self.player.tracks, [seed, next_track])
        self.assertIs(self.player.current, next_track)

    async def test_youtube_autoplay_still_uses_mix(self):
        seed_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        next_url = "https://www.youtube.com/watch?v=abcdefghijk"
        self.player.tracks.append(Track("https://media.example/audio.m4a", "Seed", seed_url, 60, None))
        next_track = Track("https://media.example/next.m4a", "Next", next_url, 60, "自動播放")
        with (
            patch("core.player.fetch_related", return_value={"id": "abcdefghijk"}) as mix,
            patch.object(Track, "from_query", return_value=next_track) as resolve,
        ):
            await self.player._play_once()

        mix.assert_called_once_with("dQw4w9WgXcQ", {"dQw4w9WgXcQ"})
        resolve.assert_awaited_once_with(next_url, "自動播放", self.player.bot.loop)
        self.assertIs(self.player.current, next_track)

    async def test_autoplay_does_not_append_after_it_is_disabled(self):
        seed_url = "https://www.bilibili.com/video/BV13x41117TL"
        next_url = "https://www.bilibili.com/video/BV1ys411a7Q8"
        seed = Track("https://media.example/audio.m4a", "Seed", seed_url, 60, None)
        self.player.tracks.append(seed)

        async def disable_autoplay(*args):
            self.player.toggle_autoplay()
            return Track("https://media.example/next.m4a", "Next", next_url, 60, "自動播放")

        with (
            patch("core.player.bilibili.fetch_related", return_value=[next_url]),
            patch.object(Track, "from_query", side_effect=disable_autoplay),
        ):
            self.assertFalse(await self.player._autoplay_fill())

        self.assertEqual(self.player.tracks, [seed])
