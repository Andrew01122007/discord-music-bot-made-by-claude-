// Discord Activity：在 Discord 語音頻道裡開啟 HarmonyBot 面板時，用 Embedded App SDK 登入。
// 一般瀏覽器開啟時這支什麼都不做。
// 流程：與 Discord 握手 → authorize 取得授權碼 → bot 換成登入 session → 之後的 API / WebSocket 都帶這個 session。
(() => {
  "use strict";
  if (!window.HB || !HB.inActivity) return;
  const params = new URLSearchParams(location.search);
  const hasFrame = params.has("frame_id");

  // SDK 只有在 Discord 裡才需要（約 150KB），用到時才載入
  const loadScript = (src) => new Promise((resolve, reject) => {
    const el = document.createElement("script");
    el.src = src;
    el.onload = resolve;
    el.onerror = () => reject(new Error("無法載入 " + src));
    document.head.appendChild(el);
  });

  HB.activityReady = (async () => {
    if (!hasFrame) {
      // 在 Activity 內換頁但網址沒帶參數：沿用已登入的 session
      if (HB.sid) return HB.activity || {};
      throw new Error("Activity 的登入狀態遺失了，請關閉後重新開啟 Activity。");
    }
    if (!window.HBDiscordSDK) await loadScript("/vendor/discord-sdk.js");
    if (!window.HBDiscordSDK) throw new Error("Discord SDK 載入失敗（/vendor/discord-sdk.js）");

    const cfg = await fetch("/api/activity/config").then((r) => r.json());
    if (!cfg.enabled) throw new Error("bot 尚未設定 DISCORD_CLIENT_ID / DISCORD_CLIENT_SECRET，無法在 Discord 內登入。");

    const sdk = new HBDiscordSDK.DiscordSDK(cfg.clientId);
    await sdk.ready();
    HB.sdk = sdk;
    const info = { guildId: sdk.guildId, channelId: sdk.channelId, instanceId: sdk.instanceId };
    if (!info.guildId) throw new Error("請在伺服器的語音頻道裡開啟這個 Activity（私訊 / 群組不支援）。");

    // 已經有有效的 session（例如在 Activity 內換頁）就不必再授權一次
    if (HB.sid) {
      try {
        const me = await fetch("/api/me").then((r) => r.json());
        if (me.loggedIn) { HB.setActivity(info); return info; }
      } catch (_) { /* 重新授權 */ }
    }

    const { code } = await sdk.commands.authorize({
      client_id: cfg.clientId,
      response_type: "code",
      state: "",
      prompt: "none",
      scope: ["identify"],
    });
    const r = await fetch("/api/activity/token", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok || !d.sid) throw new Error(d.error || "Discord 登入失敗");
    HB.setSid(d.sid);
    HB.setActivity(info);
    try { await sdk.commands.authenticate({ access_token: d.access_token }); } catch (_) { /* 非必要 */ }
    return info;
  })();

  // 站內連結保留 Activity 的網址參數，換頁後也能重新和 Discord 握手
  if (hasFrame) {
    document.addEventListener("click", (e) => {
      const a = e.target.closest && e.target.closest("a[href^='/']");
      if (!a || a.target || e.defaultPrevented) return;
      const href = a.getAttribute("href");
      if (href.startsWith("/auth/") || href.startsWith("//")) return;
      e.preventDefault();
      location.href = href + (href.includes("?") ? "&" : "?") + location.search.slice(1);
    });
  }
})();
