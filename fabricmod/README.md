# HarmonyMusic（Fabric 版）

和 Bukkit/Paper 版功能相同的 **Fabric 模組**：讓 Minecraft 玩家用 `/music` 指令控制
Discord 音樂機器人播放 YouTube 音樂。

- **適用**：Fabric，Minecraft **26.1.2**（第一個未混淆版本，使用 Mojang 官方對應）
- **需要**：Fabric Loader ≥ 0.19.3、Fabric API、Java 25

## 它怎麼運作

和 Bukkit 版一樣，模組不直接出聲（Minecraft 原版無法串流任意音樂），而是呼叫 bot 的
本機 HTTP API（預設 `http://127.0.0.1:8080`）把歌加進 Discord 語音佇列。掛在語音裡的
玩家就會聽到。

## 編譯

需要網路（會自動下載 Gradle / Minecraft / Fabric）。在這個資料夾執行：

```powershell
.\gradlew.bat build
```

產出在 `build/libs/HarmonyMusic-1.0.0.jar`（忽略檔名含 `-sources` 的那個）。
版本號定義在 `gradle.properties`，可在 <https://fabricmc.net/develop> 查最新對應版本。

## 安裝

1. 伺服器先裝好 **Fabric Loader** 與 **Fabric API**。
2. 把 `HarmonyMusic-x.x.x.jar` 和 Fabric API 的 jar 一起放進伺服器的 `mods/` 資料夾。
3. 啟動伺服器。

## 設定

第一次啟動會在伺服器的 `config/harmonymusic.json` 產生：

```json
{
  "api-base": "http://127.0.0.1:8080",
  "guild-id": ""
}
```

- `api-base`：bot 的網頁 API 位址（對應 bot 的 `WEB_HOST`/`WEB_PORT`）。
- `guild-id`：留空＝自動用第一個正在播放的 Discord 伺服器；多伺服器同時播才需填。

不同機器時把 `api-base` 改成 bot 機器 IP，並在 bot 端設 `WEB_HOST=0.0.0.0`
（注意：會讓區網其他人也能控制）。

## 指令

| 指令 | 說明 |
|------|------|
| `/music play <歌名或連結>` | 搜尋並加入佇列 |
| `/music skip` | 跳過 |
| `/music pause` | 播放／暫停 |
| `/music np` | 顯示目前播放 |
| `/music queue` | 顯示佇列 |
| `/music vol <0-100>` | 設定音量 |
| `/music loop` | 切換循環（關／整列／單曲） |
| `/music shuffle` | 切換隨機 |
| `/music autoplay` | 切換自動播放（佇列播完自動接續相關歌曲） |
| `/music clear` | 清空佇列（保留目前歌曲） |
| `/music bind` | 綁定 Discord 帳號（去 Discord 輸入 `/bind <代碼>` 確認） |
| `/music join` | 讓機器人加入你目前所在的語音頻道 |

## 綁定 Discord，讓機器人自己進語音

1. 遊戲內 `/music bind` → 取得 6 位數代碼。
2. Discord 輸入 `/bind <代碼>` 確認。
3. 在語音頻道裡 `/music join`，機器人加入你所在的語音（多個語音時 `/music join <編號>`）。

> 需在 Discord Developer Portal → Bot 開啟 **Server Members Intent**。

## 重要前提

模組控制的是「機器人**已經在語音頻道播放**的伺服器」。請先在 Discord 用 `/play`
讓 bot 進語音頻道，Minecraft 端才點得了歌。
