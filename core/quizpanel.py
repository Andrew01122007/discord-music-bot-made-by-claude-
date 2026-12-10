"""猜歌遊戲的 Discord 控制面板（嵌入訊息 + 按鈕 + 作答視窗）。

面板會隨遊戲進度自動更新：
  準備中 → 播放中（倒數、提示、答對者）→ 公布答案 → 下一題 … → 最終排行榜
每一題開始時會把面板重新貼到頻道最下方，避免被聊天訊息洗上去。
"""

import discord

from core import quizrules

MEDALS = ["🥇", "🥈", "🥉"]

COLOR_LOADING = 0x80848E
COLOR_PLAYING = 0x5865F2
COLOR_SOLVED = 0x23A55A
COLOR_REVEAL = 0xF0B232
COLOR_ENDED = 0x2B2D31


def _progress(done, total, width=10):
    """題數進度條，例如 ▰▰▰▱▱▱▱▱▱▱"""
    if total <= 0:
        return ""
    filled = round(width * done / total)
    return "▰" * filled + "▱" * (width - filled)


def _scoreboard_lines(game, limit=8):
    rows = sorted(game.scores.items(), key=lambda kv: kv[1], reverse=True)
    if not rows:
        return "還沒有人得分"
    lines = [
        f"{MEDALS[i] if i < 3 else f'`{i + 1}.`'} **{game.names.get(uid, '?')}** — {pts} 分"
        for i, (uid, pts) in enumerate(rows[:limit])
    ]
    if len(rows) > limit:
        lines.append(f"…還有 {len(rows) - limit} 人")
    return "\n".join(lines)


def build_embed(game):
    """依遊戲目前狀態產生面板嵌入訊息。"""
    header = f"第 **{game.round_no} / {game.rounds}** 題　{_progress(game.round_no, game.rounds)}"

    if game.phase == "ended":
        e = discord.Embed(title="🏁 猜歌結束", color=COLOR_ENDED,
                          description=f"共 {game.rounds} 題，感謝遊玩！")
        e.add_field(name="🏆 最終排行榜", value=_scoreboard_lines(game, limit=10), inline=False)
        if game.last_answer:
            e.add_field(name="最後一題", value=_answer_text(game.last_answer), inline=False)
        return e

    if game.loading or game.phase == "idle":
        e = discord.Embed(title="🎮 猜歌遊戲", color=COLOR_LOADING,
                          description=f"{header}\n\n⏳ 正在載入歌曲…")
    elif game.phase == "playing":
        solved = game.solved_by
        if solved:
            status = (f"✅ **{solved.display_name}** 答對了！"
                      f"**+{game.solved_points}** 分（{game.solved_elapsed:.1f} 秒）")
            color = COLOR_SOLVED
        else:
            ends = int(game.round_ends_at)
            audio = "🔇 片段已播完，繼續作答" if game._clip_done else "🔊 播放中"
            status = (f"{audio}，直接在頻道輸入**歌名**（或歌手）或按「✍️ 作答」\n"
                      f"⏱ <t:{ends}:R> 結束　·　越快答對分數越高")
            color = COLOR_PLAYING
        e = discord.Embed(title="🎮 猜歌遊戲", color=color, description=f"{header}\n\n{status}")
        if not game.hint_enabled:
            hint = "（本局不提供提示）"
        elif game.hint:
            hint = f"歌手：**{game.hint}**"
        else:
            hint = "（半場後公布歌手）"
        e.add_field(name="💡 提示", value=hint, inline=True)
        artists = len(game.artist_hits)
        e.add_field(name="🎤 猜中歌手",
                    value=f"{artists} 人（+{quizrules.ARTIST_POINTS}）" if artists
                    else ("提示公布後不計分" if game.hint else f"還沒有人（+{quizrules.ARTIST_POINTS}）"),
                    inline=True)
    else:  # reveal
        e = discord.Embed(title="🎮 猜歌遊戲", color=COLOR_REVEAL,
                          description=f"{header}\n\n{_answer_text(game.last_answer)}")
        thumb = (game.last_answer or {}).get("thumbnail")
        if thumb:
            e.set_thumbnail(url=thumb)   # 公布答案時才顯示封面，避免劇透

    e.add_field(name="📊 排行", value=_scoreboard_lines(game, limit=5), inline=False)
    host = f"主持人：{game.host_name}　·　" if game.host_name else ""
    e.set_footer(text=f"⚙️ {quizrules.describe(game.options)}\n"
                      f"{host}文字頻道 #{game.text.name}　·　語音 {game.voice_channel.name}")
    return e


def _answer_text(ans):
    if not ans:
        return "—"
    song = f"[**{ans['song']}**]({ans['url']})" if ans.get("url") else f"**{ans['song']}**"
    line = f"🎵 答案：{song}"
    if ans.get("artist"):
        line += f" — {ans['artist']}"
    if ans.get("skipped"):
        line += "\n⏭️ 本題已跳過"
    elif ans.get("solver"):
        took = f"（{ans['elapsed']:.1f} 秒）" if ans.get("elapsed") is not None else ""
        line += f"\n🏆 **{ans['solver']}** 答對 **+{ans.get('points', 0)}** 分{took}"
    else:
        line += "\n⏱ 沒有人答對歌名"
    if ans.get("artistBy"):
        names = "、".join(ans["artistBy"][:5]) + ("…" if len(ans["artistBy"]) > 5 else "")
        line += f"\n🎤 猜中歌手 +{quizrules.ARTIST_POINTS}：{names}"
    return line


class GuessModal(discord.ui.Modal, title="✍️ 猜歌作答"):
    answer = discord.ui.TextInput(label="歌名（也可以猜歌手，猜中有部分分數）",
                                  placeholder="輸入你猜的歌名或歌手…", max_length=100)

    def __init__(self, game):
        super().__init__()
        self.game = game

    async def on_submit(self, interaction: discord.Interaction):
        game = self.game
        if game.current is None or game.phase != "playing":
            await interaction.response.send_message("這一題已經結束了，等下一題吧！", ephemeral=True)
            return
        if game.solved_by is not None:
            await interaction.response.send_message(
                f"慢了一步！**{game.solved_by.display_name}** 已經答對了。", ephemeral=True)
            return
        res = game.handle_guess(interaction.user, str(self.answer))
        if res["song"]:
            extra = f"，還猜中歌手 +{quizrules.ARTIST_POINTS}" if res["artist"] else ""
            await interaction.response.send_message(
                f"✅ 答對了！+{res['points']} 分{extra}", ephemeral=True)
            from cogs.quiz import announce_correct   # 避免循環 import
            await game.text.send(announce_correct(interaction.user.mention, res))
        elif res["artist"]:
            await interaction.response.send_message(
                f"🎤 猜中歌手了！+{quizrules.ARTIST_POINTS} 分，繼續猜歌名吧！", ephemeral=True)
            await game.text.send(f"🎤 **{interaction.user.display_name}** 猜中了歌手！"
                                 f"+{quizrules.ARTIST_POINTS} 分")
        else:
            await interaction.response.send_message(
                f"❌ 「{self.answer}」不對，再試試！", ephemeral=True)


class QuizControls(discord.ui.View):
    """猜歌面板按鈕。作答／排行任何人可用；提示／跳過需在語音頻道內；
    結束需為主持人、具「管理伺服器」權限，或（網頁開局沒有主持人時）在語音頻道內。"""

    def __init__(self, game, stop_cb):
        super().__init__(timeout=None)
        self.game = game
        self.stop_cb = stop_cb          # async (guild_id) -> (ok, msg)
        playing = game.phase == "playing" and game.solved_by is None and not game.loading
        self.guess.disabled = not playing
        self.hint.disabled = (not playing or not game.hint_enabled or bool(game.hint)
                              or not (game.current or {}).get("artist"))
        self.skip.disabled = not playing

    # ---- 權限 -------------------------------------------------------------
    def _in_voice(self, user):
        vs = getattr(user, "voice", None)
        return bool(vs and vs.channel and vs.channel.id == self.game.voice_channel.id)

    def _is_manager(self, user):
        perms = getattr(user, "guild_permissions", None)
        return bool(perms and perms.manage_guild)

    def _can_manage(self, user):
        """跳過／結束：主持人、管理員；沒有主持人或主持人已離開語音時，語音內任何人。"""
        g = self.game
        if user.id == g.host_id or self._is_manager(user):
            return True
        return self._in_voice(user) and (g.host_id is None or not g.host_in_voice())

    async def _deny(self, interaction, msg):
        await interaction.response.send_message(msg, ephemeral=True)

    # ---- 按鈕 -------------------------------------------------------------
    @discord.ui.button(emoji="✍️", label="作答", style=discord.ButtonStyle.success)
    async def guess(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(GuessModal(self.game))

    @discord.ui.button(emoji="💡", label="提示", style=discord.ButtonStyle.primary)
    async def hint(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not (self._in_voice(interaction.user) or self._is_manager(interaction.user)):
            return await self._deny(interaction, "要在猜歌的語音頻道內才能要提示！")
        if not self.game.reveal_hint(interaction.user):
            return await self._deny(interaction, "現在沒有可公布的提示。")
        await interaction.response.defer()
        await self.game.text.send(f"💡 {interaction.user.display_name} 要了提示：歌手是 **{self.game.hint}**")

    @discord.ui.button(emoji="⏭️", label="跳過", style=discord.ButtonStyle.secondary)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        g = self.game
        if not self._can_manage(interaction.user):
            return await self._deny(interaction, "只有主持人（或管理員）能跳過題目。")
        if not g.skip_round():
            return await self._deny(interaction, "現在沒有可以跳過的題目。")
        await interaction.response.send_message(
            f"⏭️ {interaction.user.display_name} 跳過了這一題", ephemeral=False)

    @discord.ui.button(emoji="📊", label="排行榜", style=discord.ButtonStyle.secondary)
    async def board(self, interaction: discord.Interaction, button: discord.ui.Button):
        g = self.game
        mine = g.scores.get(interaction.user.id, 0)
        e = discord.Embed(title="📊 目前排行", color=COLOR_PLAYING,
                          description=_scoreboard_lines(g, limit=15))
        e.set_footer(text=f"你目前 {mine} 分　·　第 {g.round_no} / {g.rounds} 題")
        await interaction.response.send_message(embed=e, ephemeral=True)

    @discord.ui.button(emoji="⏹️", label="結束", style=discord.ButtonStyle.danger)
    async def end(self, interaction: discord.Interaction, button: discord.ui.Button):
        g = self.game
        if not self._can_manage(interaction.user):
            return await self._deny(interaction, "只有主持人（或管理員）能結束遊戲。")
        await interaction.response.defer()
        ok, msg = await self.stop_cb(g.guild.id)
        if ok:
            await g.text.send(f"⏹ {interaction.user.display_name} 結束了猜歌。")
        else:
            await interaction.followup.send(msg, ephemeral=True)

