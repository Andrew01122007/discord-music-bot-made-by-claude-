"""帳號綁定指令：讓玩家在 Discord 確認來自 Minecraft / 網頁的綁定代碼。"""

import discord
from discord import app_commands
from discord.ext import commands

from core import bindings


class Account(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="bind", description="綁定你在 Minecraft 或網頁面板產生的代碼")
    @app_commands.describe(code="6 位數綁定代碼")
    async def bind(self, interaction: discord.Interaction, code: str):
        token = bindings.confirm(code.strip(), interaction.user.id, interaction.user.display_name)
        if not token:
            await interaction.response.send_message(
                "❌ 代碼無效或已過期，請回到 Minecraft / 網頁重新產生。", ephemeral=True
            )
            return
        where = "Minecraft" if token.startswith("mc:") else "網頁面板"
        await interaction.response.send_message(
            f"✅ 已綁定你的 **{where}**！\n"
            f"現在可以從那邊直接讓我加入你所在的語音頻道。", ephemeral=True
        )

    @app_commands.command(name="unbind", description="解除你的所有帳號綁定")
    async def unbind(self, interaction: discord.Interaction):
        n = bindings.unbind_by_discord(interaction.user.id)
        msg = f"已解除 {n} 個綁定。" if n else "你目前沒有任何綁定。"
        await interaction.response.send_message(msg, ephemeral=True)


async def setup(bot):
    await bot.add_cog(Account(bot))
