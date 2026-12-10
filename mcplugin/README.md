# HarmonyMusic — Minecraft 音樂插件

讓 Minecraft 玩家用 `/music` 指令控制 Discord 音樂機器人（這個專案的 bot）播放 YouTube 音樂。

- **適用**：Paper / Spigot，Minecraft **26.1.2**（新版號制，`api-version: '26.1.2'`）
- **需要**：Java 21 以上（伺服器本身）

## 它怎麼運作

Minecraft 原版**無法**在遊戲裡串流任意音樂，所以這個插件不直接出聲，而是去呼叫
bot 的本機 HTTP API（預設 `http://127.0.0.1:8080`）把歌加進 **Discord 語音佇列**。
一邊玩 Minecraft 一邊掛在 Discord 語音裡的玩家就會聽到。

```
玩家打 /music play 晴天
        │
        ▼
HarmonyMusic 插件 ──HTTP──> bot 的 /api/action ──> Discord 語音播放
```

## 安裝

### 方式 A：直接用已編好的 jar

專案內已附 `HarmonyMusic.jar`。把它丟進伺服器的 `plugins/` 資料夾，重啟伺服器即可。

### 方式 B：自己編譯（只需要 JDK，不用 Maven）

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

腳本會自動下載相依的 jar、用你的 JDK 編譯出 `HarmonyMusic.jar`。
（有 Maven 的人也可以直接 `mvn package`，設定在 `pom.xml`。）

## 設定

第一次啟動後會產生 `plugins/HarmonyMusic/config.yml`：

```yaml
api-base: "http://127.0.0.1:8080"   # bot 的網頁 API 位址
guild-id: ""                          # 留空＝自動用第一個正在播放的 Discord 伺服器
```

- bot 和 MC 伺服器**在同一台機器** → 用預設值即可。
- 不同機器 → 把 `api-base` 改成 bot 機器的 IP，並在 bot 端設 `WEB_HOST=0.0.0.0`
  （注意：這會讓區網其他人也能控制 bot）。

## 指令

| 指令 | 說明 |
|------|------|
| `/music play <歌名或連結>` | 搜尋並加入佇列（也可直接 `/music 周杰倫 晴天`） |
| `/music skip` | 跳過 |
| `/music pause` | 播放／暫停 |
| `/music np` | 顯示目前播放 |
| `/music queue` | 顯示佇列 |
| `/music vol <0-100>` | 設定音量 |
| `/music loop` | 切換循環（關／整列／單曲） |
| `/music shuffle` | 切換隨機 |
| `/music autoplay` | 切換自動播放（佇列播完自動接續相關歌曲） |
| `/music clear` | 清空佇列（保留目前歌曲） |
| `/music bind` | 綁定 Discord 帳號（會給代碼，去 Discord 輸入 `/bind <代碼>`） |
| `/music join` | 讓機器人加入你目前所在的語音頻道（綁定後免用 Discord /play） |

別名：`/m`、`/dj`。權限節點 `harmonymusic.use`（預設所有人可用）。

## 綁定 Discord，讓機器人自己進語音

不想每次都先去 Discord `/play`？綁定一次帳號就能直接從遊戲內叫機器人進你的語音：

1. 遊戲內輸入 `/music bind` → 會給你一組 6 位數代碼。
2. 到 Discord 任何頻道輸入 `/bind <代碼>` 確認（這一步證明你的 Discord 身分）。
3. 之後在語音頻道裡輸入 `/music join`，機器人就會加入你**目前所在**的語音頻道。
   （同時在多個伺服器的語音裡時，會列出來讓你 `/music join <編號>` 選。）

> 需要在 Discord Developer Portal → Bot 開啟 **Server Members Intent**，
> 機器人才查得到你在哪個語音頻道。

## 重要前提

若還沒綁定，插件控制的是「機器人**已經在語音頻道播放**的伺服器」，可先在 Discord 用
`/play` 讓 bot 進語音；或用上面的綁定流程直接從遊戲內 `/music join`。

## 疑難排解

- **插件載入失敗、說 api-version 無效** → 你的伺服器不是 26.1.x。告訴我實際版本我再調整。
- **`/music` 回「沒有使用中的 Discord 伺服器」** → 先在 Discord `/play` 一首讓 bot 進語音。
- **連線逾時 / Connection refused** → bot 沒開，或 `api-base` 位址不對。
