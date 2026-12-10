"""猜歌遊戲。

依提供的清單（連結 / 歌名 / 歌手）在語音頻道播放歌曲，玩家在文字頻道輸入歌名搶答。
計分與難度規則見 core/quizrules.py：答得越快分數越高、猜中歌手有部分分數；
可選難度（簡單／普通／困難）或自訂每題秒數、只播片段、是否給歌手提示。

需要 message_content intent（讀取聊天搶答內容）。
"""

import asyncio
import io
import os
import random
import re
import shutil
import tempfile
import time

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

from core import quizgen, quizrules, quizstore
from core.quizpanel import QuizControls, build_embed
from core.quizrules import is_correct, norm as _norm  # noqa: F401（保留舊名稱給其他模組用）
from core.player import (
    Track, FFMPEG_EXECUTABLE, FFMPEG_BEFORE, FFMPEG_OPTIONS, YTDL_OPTS,
)


def announce_correct(who, res, suffix=""):
    """「✅ @某人 答對了！+8 分（3.2 秒）」；同時猜中歌手會一起列出。"""
    msg = f"✅ {who}{suffix} 答對了！**+{res['points']}** 分（{res['elapsed']:.1f} 秒）"
    if res.get("artist"):
        msg += f"　🎤 含歌手 +{quizrules.ARTIST_POINTS}"
    return msg


class QuizGame:
    def __init__(self, bot, guild, text_channel, voice_channel, entries, rounds, options, on_end,
                 host=None, stop_cb=None):
        """options：quizrules.resolve_options() 的結果（難度、秒數、片段長度、是否提示）。"""
        self.bot = bot
        self.guild = guild
        self.text = text_channel
        self.voice_channel = voice_channel
        self.entries = list(entries)
        self.rounds = max(1, min(rounds, len(self.entries)))
        self.options = dict(options)
        self.seconds = self.options["seconds"]
        self.clip = self.options["clip"]              # 0 = 完整播放
        self.hint_enabled = self.options["hint"]
        self.on_end = on_end
        # 主持人（用斜線指令開局的人；網頁開局則為 None）
        self.host_id = host.id if host else None
        self.host_name = host.display_name if host else None
        self.stop_cb = stop_cb          # 面板「結束」按鈕呼叫：async (guild_id) -> (ok, msg)

        # Discord 嵌入面板
        self.panel_message = None
        self._panel_task = None
        self.loading = False        # 本題正在載入音源
        self._skipped = False       # 本題被跳過

        self.scores = {}            # user_id -> 分數
        self.names = {}             # user_id -> 顯示名稱
        self.current = None         # 目前題目 dict
        self.solved_by = None       # 本題答對的人 (discord.Member)
        self.round_no = 0
        # 給網頁即時顯示用
        self.phase = "idle"         # idle / playing / reveal / ended
        self.round_started = 0.0
        self.hint = None            # 已公布的歌手提示
        self.last_answer = None     # 上一題答案 {song, artist, solver, points, ...}
        self.artist_hits = {}       # 本題猜中歌手的人：user_id -> 顯示名稱
        self.solved_points = 0      # 本題答對歌名拿到的分數
        self.solved_elapsed = 0.0   # 本題幾秒答對
        self._event = asyncio.Event()
        self._audio_done = asyncio.Event()
        self._audio_gen = 0         # 每次播放 +1，用來忽略舊音源的結束通知
        self._clip_handle = None    # 片段模式：到時間停止播放的計時器
        self._clip_done = False     # 片段已播完（不是歌曲本身結束）
        self._source = None
        self._round_tmpdir = None
        self._task = bot.loop.create_task(self._run())

    def snapshot(self):
        sb = sorted(self.scores.items(), key=lambda kv: kv[1], reverse=True)
        scoreboard = [{"name": self.names.get(u, "?"), "score": p} for u, p in sb]
        data = {
            "active": self.phase != "ended",
            "round": self.round_no,
            "rounds": self.rounds,
            "phase": self.phase,
            "scoreboard": scoreboard,
            "seconds": self.seconds,
            "difficulty": self.options["difficulty"],
            "clip": self.clip,
            "hintEnabled": self.hint_enabled,
            "mode": quizrules.describe(self.options),
            "scoring": quizrules.SCORING_TEXT,
        }
        if self.phase == "playing":
            left = self.seconds - (time.monotonic() - self.round_started)
            data["timeLeft"] = max(0, round(left))
            data["hint"] = self.hint
            data["solved"] = self.solved_by.display_name if self.solved_by else None
            data["solvedPoints"] = self.solved_points if self.solved_by else None
            data["artistHits"] = len(self.artist_hits)
            data["clipDone"] = self._clip_done
        elif self.phase == "reveal":
            data["answer"] = self.last_answer
        return data

    @property
    def vc(self):
        return self.guild.voice_client

    @property
    def round_ends_at(self):
        """本題結束的 Unix 時間（給 Discord 的 <t:..:R> 相對時間顯示）。"""
        left = self.seconds - (time.monotonic() - self.round_started)
        return time.time() + max(0, left)

    def host_in_voice(self):
        if self.host_id is None:
            return False
        m = self.guild.get_member(self.host_id)
        return bool(m and m.voice and m.voice.channel
                    and m.voice.channel.id == self.voice_channel.id)

    # ---- Discord 控制面板 ---------------------------------------------------
    def _make_view(self):
        if self.phase == "ended" or not self.stop_cb:
            return None
        return QuizControls(self, self.stop_cb)

    async def send_panel(self, channel=None):
        """在頻道最下方貼出（或重新貼出）面板，舊面板會被刪除。"""
        if channel is not None:
            self.text = channel
        old, self.panel_message = self.panel_message, None
        if old:
            try:
                await old.delete()
            except discord.HTTPException:
                pass
        try:
            self.panel_message = await self.text.send(embed=build_embed(self), view=self._make_view())
        except discord.HTTPException as e:
            print(f"[猜歌面板] 發送失敗：{e}")

    async def _edit_panel(self):
        if not self.panel_message:
            return
        try:
            await self.panel_message.edit(embed=build_embed(self), view=self._make_view())
        except discord.NotFound:
            self.panel_message = None
        except discord.HTTPException as e:
            print(f"[猜歌面板] 更新失敗：{e}")

    def update_panel(self):
        """要求更新面板（0.4 秒內多次要求只會編輯一次，避免撞到速率限制）。"""
        if self._panel_task and not self._panel_task.done():
            return

        async def _later():
            await asyncio.sleep(0.4)
            await self._edit_panel()
        self._panel_task = self.bot.loop.create_task(_later())

    # ---- 面板按鈕動作 ---------------------------------------------------------
    def reveal_hint(self, member=None):
        """提早公布歌手提示。成功回傳 True。"""
        if (not self.hint_enabled or self.phase != "playing" or self.current is None
                or self.solved_by is not None or self.hint or not self.current.get("artist")):
            return False
        self.hint = self.current["artist"]
        self.update_panel()
        return True

    def skip_round(self):
        """跳過目前題目（直接公布答案）。成功回傳 True。"""
        if self.phase != "playing" or self.current is None or self.solved_by is not None:
            return False
        self._skipped = True
        self._event.set()
        return True

    # ---- 搶答（由 cog 的 on_message 呼叫）---------------------------------
    def handle_guess(self, member, content):
        """處理一次搶答，回傳 {"song": 答對歌名?, "artist": 猜中歌手?, "points": 本次得分,
        "elapsed": 秒數}。同一句話同時包含歌名和歌手，兩種分數都會拿到。"""
        res = {"song": False, "artist": False, "points": 0, "elapsed": 0.0}
        if (self.current is None or self.phase != "playing" or self.loading
                or self.solved_by is not None or self._skipped):
            return res
        elapsed = time.monotonic() - self.round_started
        res["elapsed"] = round(elapsed, 1)
        if is_correct(content, self.current["song"]):
            pts = quizrules.song_points(elapsed, self.seconds)
            res["song"] = True
            res["points"] += pts
            self.solved_by = member
            self.solved_points = pts
            self.solved_elapsed = elapsed
        # 歌手：提示公布前、每人每題一次
        artist = self.current.get("artist")
        if (artist and not self.hint and member.id not in self.artist_hits
                and quizrules.artist_hit(content, artist)):
            res["artist"] = True
            res["points"] += quizrules.ARTIST_POINTS
            self.artist_hits[member.id] = member.display_name
        if res["points"]:
            self.scores[member.id] = self.scores.get(member.id, 0) + res["points"]
            self.names[member.id] = member.display_name
            self.update_panel()
        if res["song"]:
            self._event.set()
        return res

    # ---- 主流程 -----------------------------------------------------------
    async def _run(self):
        try:
            await self._connect()
            picks = random.sample(self.entries, self.rounds)
            for i, entry in enumerate(picks, 1):
                self.round_no = i
                await self._play_round(entry)
                await asyncio.sleep(3)   # 換題空檔
            await self._finish()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            await self.text.send(f"❌ 猜歌發生錯誤：{e}")
        finally:
            self.phase = "ended"
            self.current = None
            if self._panel_task and not self._panel_task.done():
                self._panel_task.cancel()
            await self._edit_panel()     # 面板變成最終排行榜、移除按鈕
            if self.vc:
                try:
                    await self.vc.disconnect()
                except Exception:
                    pass
            self.on_end()

    async def _connect(self):
        vc = self.guild.voice_client
        if vc and vc.channel != self.voice_channel:
            await vc.move_to(self.voice_channel)
        elif not vc:
            await self.voice_channel.connect()

    async def _play_round(self, entry):
        try:
            self.current = entry
            self.solved_by = None
            self.solved_points = 0
            self.solved_elapsed = 0.0
            self.artist_hits = {}
            self.hint = None
            self._skipped = False
            self._event.clear()
            self._audio_done.clear()

            # 每題重新把面板貼到最下方（準備中）
            self.loading = True
            await self.send_panel()
            try:
                track = await Track.from_query(entry["url"], None, self.bot.loop)
            except Exception as e:
                print(f"[猜歌載入失敗] {entry.get('url')}: {type(e).__name__}: {e}")
                await self.text.send(f"⚠️ 第 {self.round_no} 題載入失敗，跳過。")
                self.current = None
                return

            if not await self._start_audio(track):
                await self.text.send(f"⚠️ 第 {self.round_no} 題音源無法播放，跳過。")
                self.current = None
                return

            self.phase = "playing"
            self.loading = False
            self.round_started = time.monotonic()
            await self._edit_panel()

            # 前半段，沒人答對就給歌手提示（若已被按鈕提早公布就不重複；本局關閉提示則不給）
            if self.hint_enabled:
                half = self.seconds / 2
                won = await self._wait(half)
                if (not won and not self._skipped and entry.get("artist")
                        and not self._audio_done.is_set()):
                    if not self.hint:
                        self.hint = entry["artist"]
                        await self.text.send(f"💡 提示：歌手是 **{entry['artist']}**")
                        self.update_panel()
                    won = await self._wait(self.seconds - half)
            else:
                won = await self._wait(self.seconds)

            self.last_answer = {
                "song": entry["song"],
                "artist": entry.get("artist", ""),
                "url": entry.get("url", ""),
                "thumbnail": track.thumbnail or "",
                "solver": self.solved_by.display_name if self.solved_by else None,
                "points": self.solved_points if self.solved_by else 0,
                "elapsed": round(self.solved_elapsed, 1) if self.solved_by else None,
                "artistBy": list(self.artist_hits.values()),
                "skipped": self._skipped and not self.solved_by,
            }
            self.phase = "reveal"
            # 聊天室保留一行答案紀錄，詳細狀態看面板
            ans = f"🎵 第 {self.round_no} 題答案：**{entry['song']}**"
            if entry.get("artist"):
                ans += f" — {entry['artist']}"
            if self.solved_by:
                ans += f"（🏆 {self.solved_by.display_name} +{self.solved_points}）"
            await self.text.send(ans, suppress_embeds=True)
            await self._edit_panel()
            self.current = None
        finally:
            self._stop_audio()
            self._cleanup_round_audio()

    async def _wait(self, timeout):
        """等待答對或逾時。答對回傳 True。"""
        if self.solved_by is not None:
            return True
        if self._skipped:
            return False
        guess_task = asyncio.create_task(self._event.wait())
        audio_task = asyncio.create_task(self._audio_done.wait())
        try:
            await asyncio.wait(
                {guess_task, audio_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            return self.solved_by is not None
        except asyncio.TimeoutError:
            return False
        finally:
            for task in (guess_task, audio_task):
                if not task.done():
                    task.cancel()

    async def _start_audio(self, track):
        if not (self.vc and self.vc.is_connected()):
            await self._connect()

        try:
            if await self._play_audio(track.source_url, FFMPEG_BEFORE, track.title, "串流"):
                return True
        except Exception as e:
            print(f"[猜歌串流播放失敗] {track.webpage_url}: {type(e).__name__}: {e}")

        try:
            fresh = await Track.from_query(track.webpage_url or track.source_url, None, self.bot.loop)
            if await self._play_audio(fresh.source_url, FFMPEG_BEFORE, fresh.title, "重新抓取串流"):
                return True
        except Exception as e:
            print(f"[猜歌重抓串流失敗] {track.webpage_url}: {type(e).__name__}: {e}")

        try:
            local_path = await self.bot.loop.run_in_executor(
                None, self._download_round_audio, track.webpage_url or track.source_url
            )
            return await self._play_audio(local_path, "", track.title, "暫存檔")
        except Exception as e:
            print(f"[猜歌暫存播放失敗] {track.webpage_url}: {type(e).__name__}: {e}")
            return False

    async def _play_audio(self, source_path, before_options, title, mode):
        self._stop_audio()
        self._audio_done.clear()
        self._clip_done = False
        self._audio_gen += 1
        gen = self._audio_gen

        src = discord.FFmpegPCMAudio(
            source_path, executable=FFMPEG_EXECUTABLE,
            before_options=before_options, options=FFMPEG_OPTIONS,
        )
        self._source = discord.PCMVolumeTransformer(src, volume=0.5)
        ch = self.vc.channel
        bitrate = min(int(ch.bitrate // 1000), 256) if ch else 128
        self.vc.play(self._source, after=lambda err, g=gen: self._after_audio(err, g),
                     bitrate=bitrate, signal_type="music",
                     fec=False, expected_packet_loss=0.01)
        await asyncio.sleep(1.0)
        ok = bool(self.vc and (self.vc.is_playing() or self.vc.is_paused())
                  and not self._audio_done.is_set())
        print(f"[猜歌播放] {mode}: {title} ({'ok' if ok else 'ended early'})")
        if not ok:
            self._stop_audio()
        elif self.clip:
            # 片段模式：播 clip 秒後停止，但這一題的作答時間照常倒數
            self._clip_handle = self.bot.loop.call_later(max(0.5, self.clip - 1.0), self._end_clip)
        return ok

    def _end_clip(self):
        self._clip_handle = None
        self._clip_done = True
        if self.vc and (self.vc.is_playing() or self.vc.is_paused()):
            self.vc.stop()
        self.update_panel()

    def _after_audio(self, err, gen):
        if err:
            print(f"[猜歌播放錯誤] {err}")
        self.bot.loop.call_soon_threadsafe(self._on_audio_end, gen)

    def _on_audio_end(self, gen):
        # 舊音源（已被換掉）或片段到時間主動停止 → 不算「歌曲播完」，不提前結束這一題
        if gen != self._audio_gen or self._clip_done:
            return
        self._audio_done.set()

    def _stop_audio(self):
        if self._clip_handle:
            self._clip_handle.cancel()
            self._clip_handle = None
        if self.vc and (self.vc.is_playing() or self.vc.is_paused()):
            self.vc.stop()
        self._source = None

    def _download_round_audio(self, url):
        tmpdir = tempfile.mkdtemp(prefix="hbquiz_")
        self._round_tmpdir = tmpdir
        opts = dict(YTDL_OPTS, outtmpl=os.path.join(tmpdir, "%(id)s.%(ext)s"))
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(url, download=True)
            if "entries" in info:
                info = info["entries"][0]
            return y.prepare_filename(info)

    def _cleanup_round_audio(self):
        if self._round_tmpdir and os.path.isdir(self._round_tmpdir):
            shutil.rmtree(self._round_tmpdir, ignore_errors=True)
        self._round_tmpdir = None

    async def _finish(self):
        self.phase = "ended"
        await self.send_panel()          # 最終排行榜貼在最下方
        if not self.scores:
            await self.text.send("🏁 遊戲結束，沒有人得分。")

    def cancel(self):
        self._task.cancel()


class Quiz(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.games: dict[int, QuizGame] = {}

    # ---- 給網頁呼叫的介面 ------------------------------------------------
    def _game_ended(self, gid, game):
        # 只移除「自己」，避免舊遊戲收尾時把剛開的新遊戲也移掉
        if self.games.get(gid) is game:
            self.games.pop(gid, None)

    def get_state(self, guild_id):
        g = self.games.get(int(guild_id))
        return g.snapshot() if g else {"active": False, "scoreboard": []}

    async def start_quiz(self, guild_id, entries, rounds, options):
        """網頁開局。options：quizrules.resolve_options() 的結果。"""
        gid = int(guild_id)
        if gid in self.games:
            return False, "已有進行中的猜歌"
        guild = self.bot.get_guild(gid)
        if not guild:
            return False, "找不到伺服器"
        vc = guild.voice_client
        if not vc or not vc.channel:
            return False, "機器人不在語音頻道，請先用 /play 或 /music join 加入"
        voice_channel = vc.channel
        me = guild.me
        text_channel = guild.system_channel
        if not (text_channel and text_channel.permissions_for(me).send_messages):
            text_channel = next((c for c in guild.text_channels
                                 if c.permissions_for(me).send_messages), None)
        if not text_channel:
            return False, "找不到可發訊息的文字頻道"
        if not entries:
            return False, "清單是空的"
        # 讓音樂播放器停下（會斷線），猜歌再連回同一語音頻道
        music = self.bot.get_cog("Music")
        if music:
            p = music.players.get(gid)
            if p:
                try:
                    await p.stop()
                except Exception:
                    pass
        game = QuizGame(self.bot, guild, text_channel, voice_channel,
                        entries, rounds, options,
                        on_end=lambda: self._game_ended(gid, game),
                        stop_cb=self.stop_quiz)
        self.games[gid] = game
        try:
            await text_channel.send(
                f"🎮 **猜歌開始！**（從網頁開局）共 {game.rounds} 題 · {quizrules.describe(options)}\n"
                f"📏 {quizrules.SCORING_TEXT}")
        except discord.HTTPException:
            pass
        return True, f"已開始（{game.rounds} 題 · {quizrules.describe(options)}）"

    async def stop_quiz(self, guild_id):
        gid = int(guild_id)
        game = self.games.get(gid)
        if not game:
            return False, "沒有進行中的猜歌"
        game.cancel()
        g = self.bot.get_guild(gid)
        if g and g.voice_client:
            try:
                await g.voice_client.disconnect()
            except Exception:
                pass
        self.games.pop(gid, None)
        return True, "已結束"

    async def web_guess(self, guild_id, discord_id, text):
        game = self.games.get(int(guild_id))
        if not game:
            return {"ok": False, "error": "沒有進行中的猜歌"}
        guild = self.bot.get_guild(int(guild_id))
        member = guild.get_member(int(discord_id)) if guild else None
        if not member:
            return {"ok": False, "error": "找不到你的 Discord 成員資料"}
        res = game.handle_guess(member, text)
        if res["song"]:
            try:
                await game.text.send(announce_correct(member.display_name, res, "（來自網頁）"))
            except Exception:
                pass
        elif res["artist"]:
            try:
                await game.text.send(f"🎤 **{member.display_name}** 猜中了歌手！"
                                     f"+{quizrules.ARTIST_POINTS} 分（來自網頁）")
            except Exception:
                pass
        return {"ok": True, "correct": res["song"], "artist": res["artist"],
                "points": res["points"], "elapsed": res["elapsed"]}

    quiz = app_commands.Group(name="quiz", description="猜歌遊戲")

    @quiz.command(name="start", description="開始猜歌（附上清單檔，或用 name 指定已存清單）")
    @app_commands.describe(
        file="清單檔：JSON 或每行『連結 | 歌名 | 歌手』",
        name="已儲存的清單名稱（用 /quiz save 建立）",
        rounds="題數（預設 10）",
        difficulty="難度：簡單 40 秒有提示／普通 30 秒有提示／困難 25 秒只播 10 秒無提示",
        seconds="每題秒數（10–120，留空＝依難度）",
        clip="只播前幾秒的片段（0＝完整播放，留空＝依難度）",
        hint="半場是否公布歌手提示（留空＝依難度）",
    )
    @app_commands.choices(difficulty=[
        app_commands.Choice(name="簡單", value="easy"),
        app_commands.Choice(name="普通", value="normal"),
        app_commands.Choice(name="困難", value="hard"),
    ])
    async def start(self, interaction: discord.Interaction,
                    file: discord.Attachment = None, name: str = None,
                    rounds: int = 10,
                    difficulty: app_commands.Choice[str] = None,
                    seconds: app_commands.Range[int, 10, 120] = None,
                    clip: app_commands.Range[int, 0, 120] = None,
                    hint: bool = None):
        if interaction.guild.id in self.games:
            await interaction.response.send_message(
                "這個伺服器已經有一場猜歌進行中，先用 `/quiz stop` 結束。", ephemeral=True)
            return
        if not interaction.user.voice:
            await interaction.response.send_message("請先加入一個語音頻道！", ephemeral=True)
            return

        if file:
            try:
                raw = (await file.read()).decode("utf-8", "replace")
                entries = quizstore.parse_entries(raw)
            except Exception as e:
                await interaction.response.send_message(f"讀取清單失敗：{e}", ephemeral=True)
                return
        elif name:
            entries = quizstore.get(name)
            if not entries:
                await interaction.response.send_message(f"找不到清單 **{name}**。", ephemeral=True)
                return
        else:
            await interaction.response.send_message(
                "請附上清單檔，或用 `name` 指定已儲存的清單。\n"
                "清單格式：每行『連結 | 歌名 | 歌手』，或 JSON。", ephemeral=True)
            return

        if not entries:
            await interaction.response.send_message(
                "清單是空的或格式不對。每行應為：`連結 | 歌名 | 歌手`", ephemeral=True)
            return

        # 若音樂播放器正在用語音，先讓它停下，由猜歌接管
        music = self.bot.get_cog("Music")
        if music:
            p = music.players.get(interaction.guild.id)
            if p:
                try:
                    await p.stop()
                except Exception:
                    pass

        options = quizrules.resolve_options(
            difficulty.value if difficulty else None, seconds, clip, hint)
        real_rounds = min(max(1, rounds), len(entries))
        await interaction.response.send_message(
            f"🎮 **猜歌開始！** 共 {real_rounds} 題 · {quizrules.describe(options)}\n"
            f"📏 {quizrules.SCORING_TEXT}\n"
            f"在這個頻道直接輸入歌名（或歌手），或按面板上的「✍️ 作答」搶答！")

        gid = interaction.guild.id
        game = QuizGame(
            self.bot, interaction.guild, interaction.channel,
            interaction.user.voice.channel, entries, rounds, options,
            on_end=lambda: self._game_ended(gid, game),
            host=interaction.user, stop_cb=self.stop_quiz,
        )
        self.games[gid] = game

    @quiz.command(name="stop", description="結束目前的猜歌遊戲")
    async def stop(self, interaction: discord.Interaction):
        game = self.games.get(interaction.guild.id)
        if not game:
            await interaction.response.send_message("目前沒有進行中的猜歌。", ephemeral=True)
            return
        game.cancel()
        if interaction.guild.voice_client:
            await interaction.guild.voice_client.disconnect()
        self.games.pop(interaction.guild.id, None)
        await interaction.response.send_message("⏹ 已結束猜歌。")

    @quiz.command(name="panel", description="把猜歌控制面板重新貼到這個頻道")
    async def panel(self, interaction: discord.Interaction):
        game = self.games.get(interaction.guild.id)
        if not game:
            await interaction.response.send_message("目前沒有進行中的猜歌。", ephemeral=True)
            return
        await interaction.response.send_message("🎛️ 面板已移到這裡，之後的搶答也請在這個頻道輸入。",
                                                ephemeral=True)
        await game.send_panel(interaction.channel)

    @quiz.command(name="save", description="儲存一份猜歌清單以便重複使用")
    @app_commands.describe(name="清單名稱", file="清單檔：JSON 或每行『連結 | 歌名 | 歌手』")
    async def save(self, interaction: discord.Interaction, name: str, file: discord.Attachment):
        try:
            raw = (await file.read()).decode("utf-8", "replace")
            entries = quizstore.parse_entries(raw)
        except Exception as e:
            await interaction.response.send_message(f"讀取失敗：{e}", ephemeral=True)
            return
        if not entries:
            await interaction.response.send_message(
                "解析不到任何題目。每行應為：`連結 | 歌名 | 歌手`", ephemeral=True)
            return
        quizstore.save(name, entries)
        await interaction.response.send_message(
            f"💾 已儲存清單 **{name}**（{len(entries)} 題）。用 `/quiz start name:{name}` 開始。",
            ephemeral=True)

    @quiz.command(name="import", description="把 YouTube / YouTube Music 播放清單轉成猜歌清單")
    @app_commands.describe(
        url="YouTube 或 YouTube Music 播放清單連結",
        name="儲存的清單名稱（省略則只預覽、不儲存）",
        limit="最多匯入幾首（省略＝全部）",
    )
    async def import_playlist(self, interaction: discord.Interaction,
                              url: str, name: str = None, limit: int = None):
        await interaction.response.defer(thinking=True)
        try:
            title, entries = await self.bot.loop.run_in_executor(
                None, quizgen.from_playlist, url, limit
            )
        except Exception as e:
            await interaction.followup.send(f"❌ 解析播放清單失敗：{e}", ephemeral=True)
            return
        if not entries:
            await interaction.followup.send(
                "❌ 抓不到任何歌曲。請確認是**公開**的播放清單連結。", ephemeral=True)
            return

        # 預覽前 10 首
        preview = "\n".join(
            f"`{i+1}.` {e['song']}" + (f" — {e['artist']}" if e["artist"] else "")
            for i, e in enumerate(entries[:10])
        )
        more = f"\n…等共 {len(entries)} 首" if len(entries) > 10 else ""

        # 附上可編輯的清單檔（連結 | 歌名 | 歌手）
        safe = re.sub(r"[^\w一-鿿-]+", "_", title)[:40] or "quiz"
        data = quizgen.to_text(title, entries).encode("utf-8")
        file = discord.File(io.BytesIO(data), filename=f"{safe}.txt")

        if name:
            quizstore.save(name, entries)
            head = (f"✅ 已從 **{title}** 匯入並儲存為清單 **{name}**（{len(entries)} 首）。\n"
                    f"用 `/quiz start name:{name}` 開始；自動拆解若有誤，可改附檔後 "
                    f"`/quiz save name:{name}` 覆蓋。")
        else:
            head = (f"📥 從 **{title}** 解析出 **{len(entries)} 首**（**尚未儲存**）。\n"
                    f"下載附檔檢查／修改後，用 `/quiz save name:<名稱>` 上傳即可儲存。")
        await interaction.followup.send(f"{head}\n\n{preview}{more}", file=file)

    @quiz.command(name="lists", description="列出已儲存的猜歌清單")
    async def lists(self, interaction: discord.Interaction):
        names = quizstore.list_names()
        if not names:
            await interaction.response.send_message("還沒有已儲存的清單。", ephemeral=True)
            return
        lines = "\n".join(f"• **{n}**（{len(quizstore.get(n))} 題）" for n in names)
        await interaction.response.send_message(lines, ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return
        game = self.games.get(message.guild.id)
        if not game or message.channel.id != game.text.id:
            return
        res = game.handle_guess(message.author, message.content)
        if res["song"]:
            try:
                await message.add_reaction("✅")
            except discord.HTTPException:
                pass
            await message.channel.send(announce_correct(message.author.mention, res))
        elif res["artist"]:
            # 只猜中歌手：訊息留著會讓其他人看到歌手是誰 → 有權限就刪掉
            hidden = False
            try:
                if message.channel.permissions_for(message.guild.me).manage_messages:
                    await message.delete()
                    hidden = True
            except discord.HTTPException:
                pass
            if hidden:
                await message.channel.send(
                    f"🎤 **{message.author.display_name}** 猜中了歌手！"
                    f"+{quizrules.ARTIST_POINTS} 分（已隱藏訊息避免劇透）")


async def setup(bot):
    await bot.add_cog(Quiz(bot))
