"""音樂指令 Cog（含網頁控制面板伺服器）。"""

import discord
from discord import app_commands
from discord.ext import commands

from core import storage
from core.player import GuildPlayer, Track, is_collection, fetch_collection
from core.controls import MusicControls
from core.webserver import start_webserver, HOST, PORT


class PlaylistPrompt(discord.ui.View):
    """偵測到播放清單連結時，詢問要全部加入還是只加單曲。"""

    def __init__(self, cog, player, user, query, title, entries, channel):
        super().__init__(timeout=60)
        self.cog = cog
        self.player = player
        self.user = user
        self.query = query
        self.entries = entries
        self.channel = channel
        self.children[0].label = f"加入整個清單（{len(entries)} 首）"

    async def interaction_check(self, interaction):
        if interaction.user.id != self.user.id:
            await interaction.response.send_message(
                "這個詢問不是給你的喔。", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="加入整個清單", style=discord.ButtonStyle.primary)
    async def add_all(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(
            content=f"📥 正在加入整個清單（{len(self.entries)} 首）…", view=None
        )
        self.cog.bot.loop.create_task(
            self.player.add_playlist(self.entries, self.user)
        )
        await self.player.send_panel(self.channel)
        self.stop()

    @discord.ui.button(label="只加這一首", style=discord.ButtonStyle.secondary)
    async def add_one(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="➕ 只加入這一首…", view=None)
        try:
            track = await Track.from_query(self.query, self.user, self.cog.bot.loop)
        except Exception as e:
            await interaction.followup.send(f"找不到或無法播放：`{e}`")
            return
        self.player.add(track)
        await interaction.followup.send(f"➕ 已加入播放清單：**{track.title}**")
        await self.player.send_panel(self.channel)
        self.stop()


class Music(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}
        self._web_runner = None

    async def cog_load(self):
        # 啟動本機網頁控制面板（把整個 cog 傳進去，讓網頁也能用綁定/加入語音）
        self._web_runner = await start_webserver(self.bot, self)

    # ---- 綁定後：找使用者的語音、把 bot 加進去 ----------------------------
    def voice_options(self, discord_id):
        """回傳該 Discord 使用者目前所在語音頻道的清單（跨所有共同伺服器）。"""
        out = []
        try:
            uid = int(discord_id)
        except (TypeError, ValueError):
            return out
        for g in self.bot.guilds:
            m = g.get_member(uid)
            if m and m.voice and m.voice.channel:
                out.append({
                    "guildId": str(g.id),
                    "guildName": g.name,
                    "channelId": str(m.voice.channel.id),
                    "channelName": m.voice.channel.name,
                })
        return out

    async def join_user_voice(self, guild_id, discord_id):
        """把 bot 加入該使用者在指定伺服器的語音頻道。回傳 (成功?, 訊息)。"""
        g = self.bot.get_guild(int(guild_id))
        if not g:
            return False, "找不到伺服器"
        m = g.get_member(int(discord_id))
        if not m or not m.voice or not m.voice.channel:
            return False, "你目前不在這個伺服器的語音頻道"
        ch = m.voice.channel
        vc = g.voice_client
        if vc and vc.channel == ch:
            pass
        elif vc:
            await vc.move_to(ch)
        else:
            await ch.connect()
        self.get_player(g)   # 確保有對應的播放器
        return True, ch.name

    async def cog_unload(self):
        if self._web_runner:
            await self._web_runner.cleanup()

    def get_player(self, guild) -> GuildPlayer:
        if guild.id not in self.players:
            self.players[guild.id] = GuildPlayer(self.bot, guild, MusicControls)
        return self.players[guild.id]

    async def _ensure_voice(self, interaction) -> bool:
        """確認使用者在語音頻道，並把機器人連到該頻道。失敗回傳 False。"""
        if not interaction.user.voice:
            msg = "請先加入一個語音頻道！"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            return False
        channel = interaction.user.voice.channel
        if not interaction.guild.voice_client:
            await channel.connect()
        elif interaction.guild.voice_client.channel != channel:
            await interaction.guild.voice_client.move_to(channel)
        return True

    @app_commands.command(name="play", description="播放音樂（歌名、YouTube 或 Spotify 連結）")
    @app_commands.describe(query="歌名關鍵字、YouTube 連結，或 Spotify 歌曲／專輯／歌單連結")
    async def play(self, interaction: discord.Interaction, query: str):
        if not interaction.user.voice:
            await interaction.response.send_message("請先加入一個語音頻道！", ephemeral=True)
            return

        await interaction.response.defer()
        if not await self._ensure_voice(interaction):
            return

        player = self.get_player(interaction.guild)

        # 是播放清單 / Spotify 專輯歌單 → 先詢問要不要整個加入
        if is_collection(query):
            try:
                title, entries = await self.bot.loop.run_in_executor(
                    None, fetch_collection, query
                )
            except Exception as e:
                print(f"[清單讀取失敗] {query}: {type(e).__name__}: {e}")
                entries = []
            if entries:
                view = PlaylistPrompt(
                    self, player, interaction.user, query, title, entries,
                    interaction.channel,
                )
                await interaction.followup.send(
                    f"🎶 偵測到播放清單 **{title}**（{len(entries)} 首）。"
                    f"要全部加入播放清單嗎？",
                    view=view,
                )
                return

        try:
            track = await Track.from_query(query, interaction.user, self.bot.loop)
        except Exception as e:
            await interaction.followup.send(f"找不到或無法播放：`{e}`")
            return

        player.add(track)
        await interaction.followup.send(
            f"➕ 已加入播放清單：**{track.title}**\n"
            f"🌐 網頁控制面板： http://{HOST}:{PORT}"
        )
        await player.send_panel(interaction.channel)

    @app_commands.command(name="panel", description="重新顯示音樂控制面板")
    async def panel(self, interaction: discord.Interaction):
        player = self.get_player(interaction.guild)
        await interaction.response.send_message(
            f"已開啟面板 · 網頁版： http://{HOST}:{PORT}", ephemeral=True
        )
        await player.send_panel(interaction.channel)

    # ---- 個人播放清單（依使用者記憶儲存）----------------------------------
    playlist = app_commands.Group(name="playlist", description="管理你的個人播放清單")

    @playlist.command(name="save", description="把目前的播放佇列存成你的清單")
    @app_commands.describe(name="清單名稱")
    async def playlist_save(self, interaction: discord.Interaction, name: str):
        player = self.players.get(interaction.guild.id)
        if not player or not player.tracks:
            await interaction.response.send_message(
                "目前佇列是空的，沒有東西可以儲存。", ephemeral=True
            )
            return
        entries = [
            {"title": t.title, "url": t.webpage_url}
            for t in player.tracks if t.webpage_url
        ]
        storage.save(interaction.user.id, name, entries)
        await interaction.response.send_message(
            f"💾 已儲存清單 **{name}**（{len(entries)} 首）。"
            f"用 `/playlist load {name}` 載入。",
            ephemeral=True,
        )

    @playlist.command(name="load", description="載入你儲存的清單到佇列")
    @app_commands.describe(name="清單名稱")
    async def playlist_load(self, interaction: discord.Interaction, name: str):
        entries = storage.get(interaction.user.id, name)
        if not entries:
            await interaction.response.send_message(
                f"找不到清單 **{name}**。用 `/playlist list` 看看你有哪些清單。",
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        if not await self._ensure_voice(interaction):
            return
        player = self.get_player(interaction.guild)
        self.bot.loop.create_task(player.add_playlist(entries, interaction.user))
        await interaction.followup.send(
            f"📥 正在載入清單 **{name}**（{len(entries)} 首）…\n"
            f"🌐 網頁控制面板： http://{HOST}:{PORT}"
        )
        await player.send_panel(interaction.channel)

    @playlist.command(name="list", description="列出你儲存的所有清單")
    async def playlist_list(self, interaction: discord.Interaction):
        names = storage.list_names(interaction.user.id)
        if not names:
            await interaction.response.send_message(
                "你還沒有儲存任何清單。先用 `/playlist save <名稱>` 建立。",
                ephemeral=True,
            )
            return
        lines = "\n".join(
            f"• **{n}**（{len(storage.get(interaction.user.id, n))} 首）"
            for n in names
        )
        await interaction.response.send_message(
            f"🎵 你的播放清單：\n{lines}", ephemeral=True
        )

    @playlist.command(name="delete", description="刪除你儲存的清單")
    @app_commands.describe(name="清單名稱")
    async def playlist_delete(self, interaction: discord.Interaction, name: str):
        ok = storage.delete(interaction.user.id, name)
        msg = f"🗑️ 已刪除清單 **{name}**。" if ok else f"找不到清單 **{name}**。"
        await interaction.response.send_message(msg, ephemeral=True)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        # 機器人被踢出或離開語音頻道時清理
        if member.id == self.bot.user.id and after.channel is None:
            p = self.players.pop(member.guild.id, None)
            if p:
                p.cleanup()


async def setup(bot):
    await bot.add_cog(Music(bot))
