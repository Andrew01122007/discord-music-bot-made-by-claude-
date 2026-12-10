"""
Discord 音樂機器人 — 進入點。

負責讀取設定、載入 cogs、啟動機器人。
實際功能在 cogs/ 與 core/ 模組中。

需求:
  pip install -r requirements.txt
  系統需安裝 FFmpeg 並加入 PATH
設定:
  將 Bot Token 放到環境變數 DISCORD_TOKEN，或寫進同目錄的 .env 檔。
"""

import os

import discord
from discord.ext import commands


# ---- 讀取 .env（簡易版，不需額外套件）-------------------------------------
def _load_dotenv():
    path = os.path.join(os.path.dirname(__file__), ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_load_dotenv()
TOKEN = os.environ.get("DISCORD_TOKEN")

# 要載入的 cogs
INITIAL_EXTENSIONS = ["cogs.music", "cogs.account", "cogs.quiz", "cogs.config"]


intents = discord.Intents.default()
intents.voice_states = True
# 綁定後要查「某 Discord 使用者目前在哪個語音頻道」，需要成員快取。
# 注意：這是特權 intent，請到 Discord Developer Portal → Bot → 開啟
#       「Server Members Intent」，否則找不到使用者的語音狀態。
intents.members = True
# 猜歌遊戲要讀取聊天室的搶答內容，需要訊息內容 intent。
# 同樣是特權 intent，請在 Developer Portal 開啟「Message Content Intent」。
intents.message_content = True


class MusicBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        for ext in INITIAL_EXTENSIONS:
            await self.load_extension(ext)
            print(f"已載入 cog：{ext}")
        synced = await self.tree.sync()
        print(f"已同步 {len(synced)} 個斜線指令")

    async def on_ready(self):
        print(f"已登入：{self.user}")


def main():
    if not TOKEN:
        raise SystemExit("找不到 DISCORD_TOKEN，請設定環境變數或建立 .env 檔。")
    MusicBot().run(TOKEN)


if __name__ == "__main__":
    main()
