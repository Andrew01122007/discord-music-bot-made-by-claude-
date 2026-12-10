// HarmonyBot Admin：機器人設定（更改限擁有者，用綁定帳號驗證）。
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => (s || "").replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

  const idleMin = () => {
    const v = parseInt($("set-idle").value) || 0;
    $("set-idle-min").textContent = "約 " + Math.round(v / 60) + " 分鐘";
  };

  const load = async () => {
    try {
      const s = await fetch("/api/settings").then((r) => r.json());
      $("set-idle").value = s.idle_leave_seconds;
      $("set-alone").value = s.alone_leave_seconds;
      idleMin();
    } catch (e) { /* ignore */ }
    // 依登入身分顯示橫幅
    try {
      const me = await fetch("/api/me").then((r) => r.json());
      const banner = $("owner-banner");
      if (me.loggedIn && me.isOwner) {
        banner.className = "banner ok";
        banner.textContent = `✅ ${me.name}（機器人擁有者）可以更改設定。`;
      } else if (me.local) {
        banner.className = "banner ok";
        banner.textContent = "✅ 從這台電腦直接開啟，可以更改設定。";
      } else if (me.loggedIn) {
        banner.className = "banner warn";
        banner.textContent = `已用 ${me.name} 登入，但只有機器人擁有者能更改設定。`;
      } else {
        banner.className = "banner warn";
        banner.innerHTML = `更改設定僅限機器人擁有者。請先 <a href="/auth/login">用 Discord 登入</a>。`;
      }
    } catch (e) { /* ignore */ }
  };

  $("set-idle").addEventListener("input", idleMin);

  // ---------- yt-dlp ----------
  const renderYt = (s) => {
    $("yt-running").textContent = s.running || "—";
    $("yt-installed").textContent = s.installed || "—";
    $("yt-latest").textContent = s.latest || "—";
    const pill = $("yt-pill");
    let text, color;
    if (s.updating) { text = "⏳ 更新中…"; color = "#5865F2"; }
    else if (s.restartRequired) { text = "🔁 已更新，請重新啟動 bot 才會生效"; color = "#f0b232"; }
    else if (s.outdated) { text = "⬆️ 有新版本"; color = "#f0b232"; }
    else if (s.latest) { text = "✅ 已是最新版"; color = "#23a55a"; }
    else { text = "❔ 尚未檢查"; color = "#80848e"; }
    pill.textContent = text;
    pill.style.background = color + "33";
    pill.style.color = color;
    $("yt-checked").textContent = (s.checkedAt ? "上次檢查：" + new Date(s.checkedAt * 1000).toLocaleString() : "")
      + (s.error ? "　⚠️ " + s.error : "");
    const can = s.canUpdate !== false;
    $("yt-check").disabled = !can || s.updating;
    $("yt-update").disabled = !can || s.updating;
    $("yt-update").title = can ? "" : "只有機器人擁有者能更新";
    if (s.log) { $("yt-log").textContent = s.log; $("yt-log").classList.remove("hidden"); }
  };
  const loadYt = async () => {
    try { renderYt(await fetch("/api/ytdlp").then((r) => r.json())); } catch (e) { /* ignore */ }
  };
  const ytPost = async (path, busyText) => {
    $("yt-msg").textContent = busyText;
    $("yt-check").disabled = $("yt-update").disabled = true;
    try {
      const r = await fetch(path, { method: "POST" });
      const d = await r.json().catch(() => ({}));
      if (r.status === 403) { $("yt-msg").textContent = "🚫 " + (d.error || "只有擁有者能操作"); loadYt(); return; }
      renderYt({ ...d, canUpdate: true });
      $("yt-msg").textContent = d.message ? (d.ok ? "✅ " : "❌ ") + d.message : "";
    } catch (e) {
      $("yt-msg").textContent = "❌ " + e;
      loadYt();
    }
  };
  $("yt-check").onclick = () => ytPost("/api/ytdlp/check", "🔍 檢查中…");
  $("yt-update").onclick = () => ytPost("/api/ytdlp/update", "⏳ 正在執行 pip install -U yt-dlp…（可能需要一分鐘）");

  $("btn-save").onclick = async () => {
    const r = await fetch("/api/settings", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        idle_leave_seconds: parseInt($("set-idle").value),
        alone_leave_seconds: parseInt($("set-alone").value),
      }),
    });
    const data = await r.json().catch(() => ({}));
    const banner = $("owner-banner");
    if (r.status === 403) {
      banner.className = "banner warn";
      banner.innerHTML = `🚫 ${esc(data.error || "僅限擁有者")} → <a href="/auth/login">用 Discord 登入</a>`;
      $("msg").textContent = "";
    } else if (data.ok) {
      banner.className = "banner ok";
      banner.textContent = "✅ 你是機器人擁有者，可以更改設定。";
      $("set-idle").value = data.settings.idle_leave_seconds;
      $("set-alone").value = data.settings.alone_leave_seconds;
      idleMin();
      $("msg").textContent = "已更新，立即生效。";
      setTimeout(() => { $("msg").textContent = ""; }, 3000);
    } else {
      $("msg").textContent = data.error || "更新失敗";
    }
  };

  const boot = async () => {
    if (window.HB && HB.inActivity && HB.activityReady) {
      try { await HB.activityReady; } catch (_) { /* 未登入時下面會顯示提示 */ }
    }
    load();
    loadYt();
  };
  boot();
})();
