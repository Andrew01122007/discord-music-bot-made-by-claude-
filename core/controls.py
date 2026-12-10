"""按鈕控制面板（discord.ui.View）。"""

import discord

from core.player import fmt_duration

QUEUE_PAGE_SIZE = 10
LOOP_LABELS = ["循環：關", "循環：整列", "循環：單曲"]
LOOP_EMOJIS = ["🔁", "🔁", "🔂"]


class MusicControls(discord.ui.View):
    """音樂面板按鈕。第一列：播放控制；第二列：模式切換與播放清單。
    可切換的按鈕會依目前狀態變色（綠色＝開啟）。"""

    def __init__(self, player):
        super().__init__(timeout=None)
        self.player = player
        self._sync_state()

    def _sync_state(self):
        p = self.player
        paused = bool(p.voice and p.voice.is_paused())
        self.play_pause.emoji = "▶️" if paused else "⏸️"
        self.play_pause.label = "繼續" if paused else "暫停"

        self.shuffle.style = discord.ButtonStyle.success if p.shuffle else discord.ButtonStyle.secondary
        self.shuffle.label = "隨機：開" if p.shuffle else "隨機：關"

        self.loop.style = discord.ButtonStyle.success if p.loop_mode else discord.ButtonStyle.secondary
        self.loop.label = LOOP_LABELS[p.loop_mode]
        self.loop.emoji = LOOP_EMOJIS[p.loop_mode]

        self.autoplay.style = discord.ButtonStyle.success if p.autoplay else discord.ButtonStyle.secondary
        self.autoplay.label = "自動播放：開" if p.autoplay else "自動播放：關"

        self.queue.label = f"播放清單（{len(p.tracks)}）"
        self.queue.disabled = not p.tracks

    async def _check(self, interaction):
        """確保操作者和機器人在同一個語音頻道。"""
        return await same_voice(interaction, self.player)

    # ---- 第一列：播放控制 ---------------------------------------------------
    @discord.ui.button(emoji="⏸️", label="暫停", style=discord.ButtonStyle.primary, row=0)
    async def play_pause(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        if self.player.voice.is_paused():
            self.player.resume()
        else:
            self.player.pause()
        await interaction.response.defer()
        await self.player.update_panel()

    @discord.ui.button(emoji="⏮️", label="上一首", style=discord.ButtonStyle.secondary, row=0)
    async def prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        self.player.prev()
        await interaction.response.send_message("⏮️ 上一首", ephemeral=True)

    @discord.ui.button(emoji="⏭️", label="跳過", style=discord.ButtonStyle.secondary, row=0)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        self.player.skip()
        await interaction.response.send_message("⏭️ 已跳過", ephemeral=True)

    @discord.ui.button(emoji="⏹️", label="停止", style=discord.ButtonStyle.danger, row=0)
    async def stop(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        await interaction.response.send_message("⏹️ 已停止並離開語音頻道", ephemeral=True)
        await self.player.stop()

    # ---- 第二列：模式與清單 -------------------------------------------------
    @discord.ui.button(emoji="🔀", label="隨機：關", style=discord.ButtonStyle.secondary, row=1)
    async def shuffle(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        self.player.toggle_shuffle()
        state = "開啟" if self.player.shuffle else "關閉"
        await interaction.response.send_message(f"🔀 隨機播放：{state}", ephemeral=True)
        await self.player.update_panel()

    @discord.ui.button(emoji="🔁", label="循環：關", style=discord.ButtonStyle.secondary, row=1)
    async def loop(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        self.player.cycle_loop()
        label = ["關閉", "整列循環", "單曲循環"][self.player.loop_mode]
        await interaction.response.send_message(f"🔁 循環模式：{label}", ephemeral=True)
        await self.player.update_panel()

    @discord.ui.button(emoji="♾️", label="自動播放：關", style=discord.ButtonStyle.secondary, row=1)
    async def autoplay(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check(interaction):
            return
        self.player.toggle_autoplay()
        state = "開啟" if self.player.autoplay else "關閉"
        await interaction.response.send_message(f"♾️ 自動播放：{state}", ephemeral=True)
        await self.player.update_panel()

    @discord.ui.button(emoji="📜", label="播放清單", style=discord.ButtonStyle.primary, row=1)
    async def queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        # 看清單不需要在語音頻道內；只有自己看得到
        view = QueueView(self.player, owner_id=interaction.user.id)
        await interaction.response.send_message(embed=view.make_embed(), view=view, ephemeral=True)


class QueueView(discord.ui.View):
    """播放清單（只有自己看得到）：
      第 1 列：下拉選單，選一首歌（本頁 10 首）
      第 2 列：◀️ 上一頁 ｜ 第 x / y 頁（不可按）｜ 下一頁 ▶️ ｜ 🔄 重新整理
      第 3 列：▶️ 播放這首 ｜ 🗑️ 移除這首（需和機器人在同一個語音頻道）
    每次操作都讀取播放器的最新清單；預設打開目前播放歌曲所在的那一頁。"""

    def __init__(self, player, owner_id=None):
        super().__init__(timeout=300)
        self.player = player
        self.owner_id = owner_id
        self.selected = None      # 選中的 Track 物件（用物件比對，清單變動也找得到）
        self.notice = None        # 上一個動作的結果，顯示在清單上方
        self.page = max(player.index, 0) // QUEUE_PAGE_SIZE
        self._sync()

    @property
    def pages(self):
        return max(1, -(-len(self.player.tracks) // QUEUE_PAGE_SIZE))

    def _selected_index(self):
        if self.selected is None:
            return None
        return next((i for i, t in enumerate(self.player.tracks) if t is self.selected), None)

    def _sync(self):
        p = self.player
        self.page = max(0, min(self.page, self.pages - 1))
        self.prev_page.disabled = self.page <= 0
        self.next_page.disabled = self.page >= self.pages - 1
        self.indicator.label = f"第 {self.page + 1} / {self.pages} 頁"

        if self._selected_index() is None:
            self.selected = None
        start = self.page * QUEUE_PAGE_SIZE
        options = []
        for i, t in enumerate(p.tracks[start:start + QUEUE_PAGE_SIZE], start):
            options.append(discord.SelectOption(
                label=_clip(f"{i + 1}. {t.title}", 100),
                value=str(i),
                description=_clip(f"{fmt_duration(t.duration)} · {t.requester_name}", 100),
                emoji="▶️" if i == p.index else None,
                default=t is self.selected,
            ))
        if options:
            self.pick.options = options
            self.pick.disabled = False
            self.pick.placeholder = "選擇一首歌來播放或移除…"
        else:
            self.pick.options = [discord.SelectOption(label="（清單是空的）", value="-1")]
            self.pick.disabled = True
            self.pick.placeholder = "清單是空的"
        no_sel = self.selected is None
        self.play_sel.disabled = no_sel
        self.remove_sel.disabled = no_sel

    def make_embed(self):
        p = self.player
        tracks = p.tracks
        e = discord.Embed(title="📜 播放清單", color=0x5865F2)
        head = f"{self.notice}\n\n" if self.notice else ""
        if not tracks:
            e.description = head + "清單是空的，用 `/play` 加入歌曲吧！"
            return e
        start = self.page * QUEUE_PAGE_SIZE
        lines = []
        for i, t in enumerate(tracks[start:start + QUEUE_PAGE_SIZE], start):
            title = t.title if len(t.title) <= 60 else t.title[:57] + "…"
            title = title.replace("[", "［").replace("]", "］")   # 避免破壞 [文字](連結) 格式
            dur = fmt_duration(t.duration)
            mark = "👉 " if t is self.selected else ""
            if i == p.index:
                lines.append(f"{mark}▶️ **`{i + 1:>2}.` [{title}]({t.webpage_url})** `{dur}`")
            else:
                lines.append(f"{mark}`{i + 1:>2}.` [{title}]({t.webpage_url}) `{dur}` · {t.requester_name}")
        e.description = head + "\n".join(lines)

        total = sum(t.duration or 0 for t in tracks)
        modes = []
        if p.shuffle:
            modes.append("🔀 隨機播放中（下一首不依順序）")
        if p.loop_mode:
            modes.append(["", "🔁 整列循環", "🔂 單曲循環"][p.loop_mode])
        if p.autoplay:
            modes.append("♾️ 自動播放")
        if modes:
            e.add_field(name="播放模式", value="　".join(modes), inline=False)
        e.set_footer(text=f"共 {len(tracks)} 首 · 總長 {fmt_duration(total)} · ▶️ = 正在播放 · 👉 = 已選擇")
        return e

    async def _refresh(self, interaction):
        self._sync()
        await interaction.response.edit_message(embed=self.make_embed(), view=self)

    # ---- 第 1 列：選歌 --------------------------------------------------------
    @discord.ui.select(placeholder="選擇一首歌來播放或移除…", row=0,
                       options=[discord.SelectOption(label="—", value="-1")])
    async def pick(self, interaction: discord.Interaction, select: discord.ui.Select):
        i = int(select.values[0])
        tracks = self.player.tracks
        self.selected = tracks[i] if 0 <= i < len(tracks) else None
        self.notice = None
        await self._refresh(interaction)

    # ---- 第 2 列：翻頁 --------------------------------------------------------
    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary, row=1)
    async def prev_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page -= 1
        await self._refresh(interaction)

    @discord.ui.button(label="第 1 / 1 頁", style=discord.ButtonStyle.secondary, disabled=True, row=1)
    async def indicator(self, interaction: discord.Interaction, button: discord.ui.Button):
        pass   # 只顯示頁碼，不能按

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary, row=1)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page += 1
        await self._refresh(interaction)

    @discord.ui.button(emoji="🔄", style=discord.ButtonStyle.secondary, row=1)
    async def reload(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.notice = None
        await self._refresh(interaction)

    # ---- 第 3 列：對選中的歌動作 ------------------------------------------------
    @discord.ui.button(emoji="▶️", label="播放這首", style=discord.ButtonStyle.success, row=2, disabled=True)
    async def play_sel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await same_voice(interaction, self.player):
            return
        i = self._selected_index()
        if i is None:
            self.notice = "⚠️ 這首已經不在播放清單裡了"
        else:
            self.player.jump(i)
            self.notice = f"▶️ 已切換到：**{_clip(self.selected.title, 80)}**"
            self.page = i // QUEUE_PAGE_SIZE
        await self._refresh(interaction)
        await self.player.update_panel()

    @discord.ui.button(emoji="🗑️", label="移除這首", style=discord.ButtonStyle.danger, row=2, disabled=True)
    async def remove_sel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await same_voice(interaction, self.player):
            return
        i = self._selected_index()
        if i is None:
            self.notice = "⚠️ 這首已經不在播放清單裡了"
        else:
            title = self.selected.title
            self.player.remove(i)
            self.notice = f"🗑️ 已移除：**{_clip(title, 80)}**"
        self.selected = None
        await self._refresh(interaction)
        await self.player.update_panel()


def _clip(text, n):
    text = str(text or "")
    return text if len(text) <= n else text[: n - 1] + "…"


async def same_voice(interaction, player):
    """操作者要和機器人在同一個語音頻道；不是的話回覆提示並回傳 False。"""
    vc = getattr(interaction.user, "voice", None)
    if not vc or not player.voice or vc.channel != player.voice.channel:
        await interaction.response.send_message("你必須和機器人在同一個語音頻道！", ephemeral=True)
        return False
    return True
