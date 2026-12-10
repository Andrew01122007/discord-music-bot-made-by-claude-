# Discord YouTube 音樂機器人

用 Python 寫的 Discord 音樂機器人，可播放 YouTube 音樂（也支援 Spotify 連結），
並用 Discord 內建按鈕面板、網頁控制台，或直接在 Discord 語音頻道裡的 Activity 操控播放。

## 功能

- `/play <歌名或網址>`：搜尋並播放音樂（自動加入你所在的語音頻道）。支援：
  - 歌名關鍵字、YouTube 影片 / 播放清單連結
  - **Spotify** 歌曲、專輯、歌單、藝人連結 — 會讀出「歌手 - 歌名」再到 YouTube 搜尋播放
    （Spotify 音訊有 DRM 無法直接播放）。不需金鑰即可讀公開連結（歌單最多約 100 首）；
    設定 `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` 可完整讀取長歌單。
- `/panel`：重新叫出控制面板
- Discord 按鈕面板：⏸️ 暫停/繼續、⏮️ 上一首、⏭️ 跳過、⏹️ 停止離開、🔀 隨機、🔁 循環、♾️ 自動播放
  - 面板會顯示 **播放進度條**（`▬▬▬🔘▬▬ 1:23 / 3:45`，每 15 秒更新）與預計結束時間
  - **📜 播放清單**：一頁 10 首、左右翻頁；用下拉選單選一首，可直接 **▶️ 播放這首** 或 **🗑️ 移除**
- 播放清單（自動排隊播放；自動播放最多保留 250 首，超過會移除最舊的歌）
- **🌐 網頁控制面板**：bot 啟動時會在本機 `http://127.0.0.1:8080` 開一個網頁控制台
  （設計來自 Claude Design 的 HarmonyBot 面板）

### 🎤 猜歌遊戲

在語音頻道播放歌曲、玩家在文字頻道（或網頁）輸入歌名搶答。

- **計分**：答對歌名 3～10 分，**越快答對分數越高**；在歌手提示公布前**猜中歌手 +2 分**
  （每人每題一次）。只猜中歌手的聊天訊息，bot 有「管理訊息」權限時會自動刪除，避免劇透。
- **難度**：`/quiz start difficulty:` 選簡單 / 普通 / 困難，或個別覆寫：
  | 難度 | 每題秒數 | 播放 | 歌手提示 |
  |---|---|---|---|
  | 簡單 | 40 秒 | 完整 | 半場公布 |
  | 普通（預設）| 30 秒 | 完整 | 半場公布 |
  | 困難 | 25 秒 | 只播 10 秒片段 | 無 |
  `seconds`（每題秒數）、`clip`（只播前幾秒，0＝完整）、`hint`（是否提示）可單獨設定。
- `/quiz import <播放清單連結> [name] [limit]`：把 **YouTube / YouTube Music 播放清單**
  或 **Spotify 歌單 / 專輯**自動轉成猜歌清單 — YouTube 會把每首影片標題拆成「歌名 / 歌手」，
  Spotify 則直接使用正確的歌名與歌手。給 `name` 直接存檔，不給就只回傳預覽並附上可編輯的清單檔。
- `/quiz save <name> <檔案>`：上傳清單檔（JSON 或每行 `連結 | 歌名 | 歌手`）存起來。
- `/quiz start [file] [name] [rounds] [difficulty] [seconds] [clip] [hint]`：開始猜歌。
- `/quiz lists` / `/quiz stop`：列出清單 / 結束遊戲。
- `/quiz panel`：把猜歌控制面板重新貼到目前頻道（之後也在這個頻道搶答）。
- **Discord 猜歌面板**：遊戲開始後會自動出現一則會即時更新的嵌入訊息，顯示題號進度、
  倒數、提示、答對者、答案封面與排行，每題自動移到頻道最下方。按鈕：
  - ✍️ 作答：跳出輸入框作答（猜錯只有自己看得到）
  - 💡 提示：提早公布歌手（需在語音頻道內）
  - ⏭️ 跳過 / ⏹️ 結束：限主持人或「管理伺服器」權限；網頁開局或主持人離開語音時，語音內的人都能用
  - 📊 排行榜：只給自己看的完整排行
- 網頁 `http://127.0.0.1:8080/quiz` 也能匯入播放清單、管理清單與即時搶答。

> 自動拆解靠標題慣例（`歌手 - 歌名`、`歌手【歌名】`、YouTube Music 的 `- Topic`
> 頻道等），不會百分百正確；可下載附檔微調後重新匯入。

### 網頁控制面板

bot 一啟動就會在 `http://127.0.0.1:8080` 提供一個漂亮的網頁控制台，可即時：

- 搜尋 YouTube（輸入關鍵字按 Enter）或貼上連結加入佇列
- 播放/暫停、上一首/下一首、隨機、循環（關/整列/單曲）
- 拖曳波形進度條 **跳轉播放位置 (seek)**
- 拖曳調整音量
- 點佇列任一首直接跳播、移除單曲、清空佇列
- 切換伺服器、切換主題色
- 顯示語音頻道內真實聽眾
- 鍵盤快捷鍵（按 `?` 查看）：Space 播放/暫停、←/→ 上下首、Shift+←/→ 快轉 10 秒、↑/↓ 音量、M 靜音、`/` 搜尋
- 支援手機 / 平板寬度
- **即時更新用 WebSocket**：狀態有變才推送，不再每秒輪詢；連不上時自動退回輪詢。切到別的分頁時會暫停。
- Admin 頁可查看 / 一鍵更新 **yt-dlp**（也可用 `/config ytdlp`）。bot 每 12 小時檢查一次新版，
  有新版會私訊機器人擁有者；更新後需重新啟動 bot 才會生效。

**登入與權限**：從這台電腦直接開啟（`127.0.0.1`）不需登入，與以前相同。
若透過 cloudflared / ngrok / Discord Activity 等方式**從外面連進來**，一律要先用 Discord 登入，而且：

- 只能看到自己所在伺服器的播放狀態
- 要和機器人在**同一個語音頻道**才能操作播放（有「管理伺服器」權限或機器人擁有者不受限）
- 刪除猜歌清單、更改設定、更新 yt-dlp 限機器人擁有者

可用環境變數 `WEB_HOST` / `WEB_PORT` 調整綁定位址與埠號。若你用的反向代理不會加
`X-Forwarded-For` 標頭，請設 `WEB_TRUST_LOCAL=0`，讓所有人都必須登入。

> 注意：網頁面板控制的是「機器人已經在播放的伺服器」。請先在 Discord 用
> `/play` 讓機器人加入語音頻道，網頁的伺服器清單才會出現。EQ 等化器與歌詞
> 因為 Python bot 沒有對應功能，已從面板移除。

### 🎧 Discord Activity（在 Discord 語音頻道裡開網頁面板）

設定後，語音頻道裡的人可以直接從 Discord 的「活動」按鈕打開 HarmonyBot 面板（電腦版、手機版都可以），
不用另外開瀏覽器。登入由 Discord 自動完成，只有在同一個語音頻道裡的人能操作。

Discord 只接受**公開的 HTTPS 網址**，所以需要把本機的面板透過通道公開出去：

1. **公開網址**：最簡單是 Cloudflare 的免費通道（不用帳號）：
   ```powershell
   winget install Cloudflare.cloudflared
   cloudflared tunnel --url http://localhost:8080
   ```
   會得到一個 `https://xxxx.trycloudflare.com` 網址（每次重開都會變；想固定網址可用 Cloudflare 帳號建立具名通道）。
2. **Developer Portal → 你的 Application**：
   - **OAuth2**：確認有 Client Secret，並在 `.env` 填好 `DISCORD_CLIENT_ID`、`DISCORD_CLIENT_SECRET`
   - **Activities → Settings**：開啟 **Enable Activities**
   - **Activities → URL Mappings**：`PREFIX` 填 `/`，`TARGET` 填通道網址去掉 `https://`（例如 `xxxx.trycloudflare.com`）
3. 重新啟動 bot。到語音頻道點「活動」（🚀 圖示）→ 選你的機器人即可開啟。第一次會詢問授權讀取使用者名稱。

> Activity 內不能直接載入外部圖片，縮圖會經由 bot 的 `/api/img` 轉送（只允許 YouTube / Discord / Spotify 圖片網域）。
> 通道網址換了，記得回 URL Mappings 更新。

## 安裝步驟

### 1. 安裝 Python 套件

```powershell
pip install -r requirements.txt
```

### 2. 安裝 FFmpeg（必要！）

播放音訊一定要 FFmpeg。Windows 最簡單的方式：

```powershell
winget install ffmpeg
```

裝完**重開終端機**，用 `ffmpeg -version` 確認可執行。
（或到 https://www.gyan.dev/ffmpeg/builds/ 下載，解壓後把 `bin` 資料夾加進系統 PATH。）

### 3. 建立 Discord Bot 並取得 Token

1. 到 https://discord.com/developers/applications 建立 Application
2. 左側 **Bot** → Reset Token → 複製 Token
3. 在 **Bot** 頁面開啟 **Server Members Intent** 不需要，但 voice 需正常即可
4. 左側 **OAuth2 → URL Generator**：勾選 `bot` 和 `applications.commands`，
   權限勾選 `Connect`、`Speak`、`Send Messages`，用產生的網址把機器人邀進伺服器

### 4. 設定 Token

把 `.env.example` 複製成 `.env`，填入你的 Token：

```
DISCORD_TOKEN=你的token
```

### 5. 啟動

```powershell
python bot.py
```

## 使用

1. 自己先加入一個語音頻道
2. 在文字頻道輸入 `/play 周杰倫 晴天`
3. 用出現的按鈕面板控制播放

## 注意

- 第一次啟動後斜線指令可能需要幾分鐘才會在 Discord 顯示。
- 若播放沒聲音，幾乎都是 FFmpeg 沒裝好或不在 PATH。
- 若 YouTube 播放失敗（403 等），先用 `/config ytdlp` 或 Admin 頁更新 yt-dlp，再重新啟動 bot。
- Minecraft 插件 / 模組若不是跟 bot 在同一台電腦，請求會被當成「外部」而需要登入；
  建議讓它們連 `http://127.0.0.1:8080`。
