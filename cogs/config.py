"""（限機器人擁有者）查看與更改執行期設定、檢查 / 更新 yt-dlp。"""

import asyncio
import time

import discord
from discord import app_commands
from discord.ext import commands

from core import settings, updater


def ytdlp_embed():
    st = updater.status
    if st["updating"]:
        color, head = 0x5865F2, "⏳ 正在更新…"
    elif st["restartRequired"]:
        color, head = 0xF0B232, "🔁 已更新，請重新啟動 bot 才會生效"
    elif st["outdated"]:
        color, head = 0xF0B232, "⬆️ 有新版本可以更新"
    elif st["latest"]:
        color, head = 0x23A55A, "✅ 已是最新版"
    else:
        color, head = 0x80848E, "❔ 尚未檢查"
    e = discord.Embed(title="yt-dlp 版本", description=head, color=color)
    e.add_field(name="執行中", value=st["running"], inline=True)
    e.add_field(name="已安裝", value=st["installed"], inline=True)
    e.add_field(name="最新版", value=st["latest"] or "—", inline=True)
    if st["checkedAt"]:
        e.add_field(name="上次檢查", value=f"<t:{st['checkedAt']}:R>", inline=True)
    if st["error"]:
        e.add_field(name="錯誤", value=st["error"][:1000], inline=False)
    e.set_footer(text="YouTube 改版時舊版 yt-dlp 常會播放失敗（例如 403），建議保持最新。")
    return e


class YtdlpView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=600)
        self.cog = cog
        st = updater.status
        self.update_btn.disabled = st["updating"]
        self.update_btn.label = "立即更新" if st["outdated"] or not st["latest"] else "重新安裝最新版"

    async def interaction_check(self, interaction):
        if not await self.cog.bot.is_owner(interaction.user):
            await interaction.response.send_message("🚫 只有機器人擁有者能操作。", ephemeral=True)
            return False
        return True

    @discord.ui.button(emoji="🔍", label="重新檢查", style=discord.ButtonStyle.secondary)
    async def recheck(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await updater.check()
        await interaction.edit_original_response(embed=ytdlp_embed(), view=YtdlpView(self.cog))

    @discord.ui.button(emoji="⬆️", label="立即更新", style=discord.ButtonStyle.primary)
    async def update_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(embed=ytdlp_embed().set_footer(text="⏳ pip 執行中…"),
                                                view=None)
        ok, msg = await updater.update()
        e = ytdlp_embed()
        e.add_field(name="結果", value=("✅ " if ok else "❌ ") + msg, inline=False)
        if updater.status["log"]:
            e.add_field(name="pip 輸出（最後幾行）",
                        value="```\n" + "\n".join(updater.status["log"].strip().splitlines()[-8:])[-900:] + "\n```",
                        inline=False)
        await interaction.edit_original_response(embed=e, view=YtdlpView(self.cog))


class Config(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._watch_task = None

    async def cog_load(self):
        # 背景：啟動後與每 12 小時檢查 yt-dlp 新版，有新版私訊擁有者
        self._watch_task = asyncio.create_task(updater.watch(self.bot))

    async def cog_unload(self):
        if self._watch_task:
            self._watch_task.cancel()

    config = app_commands.Group(name="config", description="（限擁有者）機器人設定")

    async def _check_owner(self, interaction: discord.Interaction) -> bool:
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message(
                "🚫 這個指令只有機器人擁有者能使用。", ephemeral=True)
            return False
        return True

    @config.command(name="view", description="查看目前設定")
    async def view(self, interaction: discord.Interaction):
        if not await self._check_owner(interaction):
            return
        s = settings.all()
        await interaction.response.send_message(
            f"⚙️ **目前設定**\n"
            f"• 沒播放音樂自動離開：**{s['idle_leave_seconds']}** 秒"
            f"（約 {s['idle_leave_seconds'] // 60} 分鐘）\n"
            f"• 頻道沒人自動離開：**{s['alone_leave_seconds']}** 秒",
            ephemeral=True,
        )

    @config.command(name="set", description="更改設定（只填要改的，單位：秒）")
    @app_commands.describe(
        idle_seconds="沒播放音樂多久自動離開（30–86400 秒）",
        alone_seconds="頻道沒人多久自動離開（10–3600 秒）",
    )
    async def set_(self, interaction: discord.Interaction,
                   idle_seconds: int = None, alone_seconds: int = None):
        if not await self._check_owner(interaction):
            return
        changes = []
        if idle_seconds is not None:
            v = settings.set("idle_leave_seconds", idle_seconds)
            changes.append(f"沒播放自動離開 → **{v}** 秒")
        if alone_seconds is not None:
            v = settings.set("alone_leave_seconds", alone_seconds)
            changes.append(f"頻道沒人自動離開 → **{v}** 秒")
        if not changes:
            await interaction.response.send_message(
                "沒有提供要更改的值。例：`/config set idle_seconds:300`", ephemeral=True)
            return
        await interaction.response.send_message(
            "✅ 已更新（立即生效）：\n" + "\n".join(changes), ephemeral=True)

    @config.command(name="ytdlp", description="檢查 / 更新 yt-dlp（YouTube 播放失敗時先試這個）")
    async def ytdlp(self, interaction: discord.Interaction):
        if not await self._check_owner(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not updater.status["checkedAt"] or time.time() - updater.status["checkedAt"] > 600:
            await updater.check()
        await interaction.followup.send(embed=ytdlp_embed(), view=YtdlpView(self), ephemeral=True)


async def setup(bot):
    await bot.add_cog(Config(bot))
