// HarmonyBot 猜歌網頁：即時遊戲狀態（WebSocket）+ 網頁搶答 + 管理介面。
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  let guildId = null;
  try { guildId = localStorage.getItem("hb_guild"); } catch (_) {}
  let activityGuild = null;
  let tab = "play";
  let hub = null, wsLive = false;

  const jget = async (p) => {
    const r = await fetch(p);
    if (r.status === 401) { needLogin(); throw new Error("login"); }
    return r.json();
  };
  const jpost = (p, body) => fetch(p, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then(async (r) => {
    const data = await r.json().catch(() => ({}));
    if (r.status === 401) needLogin();
    return { status: r.status, data };
  });

  const needLogin = () => {
    const b = $("login-banner");
    b.classList.remove("hidden");
    b.innerHTML = HB.inActivity
      ? "🔒 登入已失效，請關閉後重新開啟 Activity。"
      : `🔒 從外部網路開啟需要先 <a href="/auth/login">用 Discord 登入</a>。`;
  };

  // ---------- 伺服器選單 ----------
  const renderGuilds = (gs) => {
    const sel = $("guild");
    const prev = guildId;
    sel.innerHTML = "";
    if (activityGuild) {
      guildId = activityGuild;
      sel.classList.add("hidden");
    }
    if (!gs.length) {
      sel.innerHTML = `<option value="">（尚無使用中的伺服器）</option>`;
      if (!activityGuild) guildId = null;
    } else {
      gs.forEach((g) => {
        const o = document.createElement("option");
        o.value = g.id; o.textContent = g.name;
        sel.appendChild(o);
      });
      if (!activityGuild && (!prev || !gs.find((g) => g.id === prev))) guildId = gs[0].id;
      sel.value = guildId;
    }
    if (guildId !== prev) resubscribe();
  };
  const loadGuilds = async () => {
    try { renderGuilds(await jget("/api/guilds")); } catch (e) { /* 未登入或 bot 還沒起來 */ }
  };
  $("guild").onchange = (e) => {
    guildId = e.target.value;
    try { localStorage.setItem("hb_guild", guildId); } catch (_) {}
    resubscribe(); pollState();
  };

  // ---------- 分頁 ----------
  document.querySelectorAll(".tab").forEach((b) => {
    b.onclick = () => {
      tab = b.dataset.tab;
      document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
      $("tab-play").classList.toggle("hidden", tab !== "play");
      $("tab-admin").classList.toggle("hidden", tab !== "admin");
      if (tab === "admin") { loadLists(); refreshAdminStatus(); }
    };
  });

  // ---------- 遊戲 ----------
  const PHASE = {
    playing: { t: "🔊 播放中", c: "#23a55a" },
    reveal: { t: "✅ 公布答案", c: "#5865F2" },
    idle: { t: "準備中", c: "#80848e" },
    ended: { t: "已結束", c: "#80848e" },
  };

  let lastState = null;
  const renderState = (s) => {
    lastState = s;
    const live = s && s.active;
    $("play-idle").classList.toggle("hidden", live);
    $("play-live").classList.toggle("hidden", !live);
    renderScoreboard(s ? s.scoreboard : []);
    if (!live) return;

    const ph = PHASE[s.phase] || PHASE.idle;
    $("phase").textContent = ph.t;
    $("phase").style.background = ph.c + "33";
    $("phase").style.color = ph.c;
    $("round").textContent = `第 ${s.round} / ${s.rounds} 題`;
    $("mode").textContent = s.mode ? "⚙️ " + s.mode : "";
    $("scoring").textContent = s.scoring ? "📏 " + s.scoring : "";

    const main = $("play-main");
    if (s.phase === "playing") {
      let html = `<div class="timer">${s.timeLeft ?? ""}</div>
        <div class="muted">${s.clipDone ? "🔇 片段已播完，" : ""}秒數倒數中 — 在下方輸入歌名（或歌手）搶答，越快分數越高</div>`;
      if (s.solved) {
        html += `<div class="big-status" style="color:#23a55a;">✅ ${esc(s.solved)} 答對了！+${s.solvedPoints ?? ""} 分</div>`;
      } else if (s.hint) {
        html += `<div class="big-status">💡 歌手：${esc(s.hint)}</div>`;
      }
      if (s.artistHits) html += `<div class="muted">🎤 已有 ${s.artistHits} 人猜中歌手</div>`;
      main.innerHTML = html;
    } else if (s.phase === "reveal" && s.answer) {
      const a = s.answer;
      let html = `<div class="answer">🎵 ${esc(a.song)}${a.artist ? " — " + esc(a.artist) : ""}</div>`;
      if (a.skipped) html += `<div class="muted">⏭️ 本題已跳過</div>`;
      else if (a.solver) {
        const took = a.elapsed != null ? `（${Number(a.elapsed).toFixed(1)} 秒）` : "";
        html += `<div class="big-status" style="color:#23a55a;">🏆 ${esc(a.solver)} +${a.points || 0} 分${took}</div>`;
      } else html += `<div class="muted">這題沒有人答對歌名</div>`;
      if (a.artistBy && a.artistBy.length) html += `<div class="muted">🎤 猜中歌手：${a.artistBy.map(esc).join("、")}</div>`;
      main.innerHTML = html;
    } else {
      main.innerHTML = `<div class="muted">準備下一題…</div>`;
    }
  };

  const renderScoreboard = (sb) => {
    const el = $("scoreboard");
    if (!sb || !sb.length) { el.innerHTML = `<div class="muted">尚無分數。</div>`; return; }
    const medal = ["🥇", "🥈", "🥉"];
    el.innerHTML = sb.map((r, i) =>
      `<div class="sb-row"><span class="rank">${medal[i] || (i + 1)}</span>
       <span>${esc(r.name)}</span><span class="pts">${r.score}</span></div>`).join("");
  };

  const pollState = async () => {
    if (!guildId) { renderState(null); return; }
    try { renderState(await jget("/api/quiz/state?guild=" + encodeURIComponent(guildId))); }
    catch (e) { /* ignore */ }
  };

  const sendGuess = async () => {
    const text = $("guess").value.trim();
    if (!text || !guildId) return;
    $("guess").value = "";
    const { status, data } = await jpost("/api/quiz/guess", { guild: guildId, text });
    const hint = $("guess-hint");
    if (status === 403 || status === 401) {
      hint.innerHTML = HB.inActivity ? `⚠️ ${esc(data.error || "")}`
        : `⚠️ ${esc(data.error || "")} → <a href="/auth/login">用 Discord 登入</a>`;
      return;
    }
    if (data.ok) {
      if (data.correct) hint.textContent = `✅ 答對了！+${data.points} 分` + (data.artist ? "（含歌手）" : "");
      else if (data.artist) hint.textContent = `🎤 猜中歌手！+${data.points} 分，繼續猜歌名吧`;
      else hint.textContent = "❌ 不對，再試試";
      setTimeout(() => { hint.textContent = ""; }, 2500);
    } else {
      hint.textContent = data.error || "";
    }
  };
  $("guess-send").onclick = sendGuess;
  $("guess").addEventListener("keydown", (e) => { if (e.key === "Enter") sendGuess(); });

  // ---------- 管理 ----------
  const refreshAdminStatus = async () => {
    if (!guildId) { $("admin-status").textContent = "請先選擇伺服器。"; return; }
    const s = lastState || await jget("/api/quiz/state?guild=" + encodeURIComponent(guildId)).catch(() => null);
    if (!s) return;
    $("admin-status").textContent = s.active
      ? `🟢 進行中：第 ${s.round}/${s.rounds} 題 · ${s.mode || ""}` : "⚪ 目前沒有進行中的遊戲。";
  };

  const loadLists = async () => {
    let lists = [];
    try { lists = await jget("/api/quiz/lists"); } catch (e) { return; }
    // 開始用的下拉
    const sel = $("start-list");
    sel.innerHTML = lists.map((l) => `<option value="${esc(l.name)}">${esc(l.name)}（${l.count} 題）</option>`).join("")
      + `<option value="__custom__">— 貼上自訂清單 —</option>`;
    $("custom-wrap").classList.toggle("hidden", sel.value !== "__custom__");
    // 管理清單列表
    const box = $("lists");
    if (!lists.length) { box.innerHTML = `<div class="muted">還沒有已儲存的清單。</div>`; return; }
    box.innerHTML = lists.map((l) =>
      `<div class="list-item"><span class="nm">${esc(l.name)}</span>
        <span class="muted">${l.count} 題</span><div style="flex:1;"></div>
        <button class="btn danger" data-del="${esc(l.name)}">刪除</button></div>`).join("");
    box.querySelectorAll("[data-del]").forEach((b) => {
      b.onclick = async () => {
        if (b.dataset.armed !== "1") {       // 二次確認（Activity 內沒有 confirm 對話框）
          b.dataset.armed = "1"; b.textContent = "再按一次刪除";
          setTimeout(() => { b.dataset.armed = ""; b.textContent = "刪除"; }, 2500);
          return;
        }
        const { data } = await jpost("/api/quiz/delete", { name: b.dataset.del });
        if (!data.ok && data.error) $("save-msg").textContent = data.error;
        loadLists();
      };
    });
  };
  $("start-list").onchange = (e) =>
    $("custom-wrap").classList.toggle("hidden", e.target.value !== "__custom__");

  // 難度預設值（與 core/quizrules.py 一致），選難度時把秒數 / 片段 / 提示的提示文字更新
  const PRESETS = {
    easy: { seconds: 40, clip: 0, hint: true },
    normal: { seconds: 30, clip: 0, hint: true },
    hard: { seconds: 25, clip: 10, hint: false },
  };
  const syncPreset = () => {
    const p = PRESETS[$("start-difficulty").value] || PRESETS.normal;
    $("start-seconds").placeholder = p.seconds;
    $("start-clip").placeholder = p.clip ? p.clip : "完整";
    $("start-hint").options[0].textContent = `依難度（${p.hint ? "有" : "無"}提示）`;
  };
  $("start-difficulty").onchange = syncPreset;
  syncPreset();

  $("btn-import").onclick = async () => {
    const url = $("imp-url").value.trim();
    if (!url) { $("imp-msg").textContent = "請貼上播放清單連結"; return; }
    const name = $("imp-name").value.trim();
    const limit = parseInt($("imp-limit").value) || null;
    $("imp-msg").textContent = "⏳ 匯入中…（清單較長需數秒）";
    const { data } = await jpost("/api/quiz/import", { url, name, limit });
    if (!data.ok) { $("imp-msg").textContent = "⚠️ " + (data.error || "失敗"); return; }
    $("imp-msg").textContent = `✅ 解析 ${data.count} 首` +
      (data.saved ? "，已儲存" : "（已填到下方，微調後按「儲存清單」）");
    $("save-text").value = data.text;
    if (!$("save-name").value.trim()) $("save-name").value = name || data.title || "";
    if (data.saved) loadLists();
  };

  $("btn-save").onclick = async () => {
    const name = $("save-name").value.trim();
    const text = $("save-text").value;
    if (!name || !text.trim()) { $("save-msg").textContent = "請填名稱與內容"; return; }
    const { data } = await jpost("/api/quiz/save", { name, text });
    $("save-msg").textContent = data.ok ? `已儲存（${data.count} 題）` : (data.error || "失敗");
    if (data.ok) { $("save-text").value = ""; loadLists(); }
  };

  $("btn-start").onclick = async () => {
    if (!guildId) { $("admin-status").textContent = "⚠️ 請先選擇伺服器"; return; }
    const sel = $("start-list").value;
    const hintSel = $("start-hint").value;
    const body = {
      guild: guildId,
      rounds: parseInt($("start-rounds").value) || 10,
      difficulty: $("start-difficulty").value,
      seconds: parseInt($("start-seconds").value) || null,
      clip: $("start-clip").value === "" ? null : parseInt($("start-clip").value),
      hint: hintSel === "" ? null : hintSel === "1",
    };
    if (sel === "__custom__") body.text = $("start-text").value;
    else body.name = sel;
    const { data } = await jpost("/api/quiz/start", body);
    $("admin-status").textContent = data.ok ? "🟢 " + (data.message || "已開始") : "⚠️ " + (data.error || data.message || "失敗");
    if (data.ok) { tab = "play"; document.querySelector('.tab[data-tab="play"]').click(); }
  };

  $("btn-stop").onclick = async () => {
    if (!guildId) return;
    const { data } = await jpost("/api/quiz/stop", { guild: guildId });
    $("admin-status").textContent = data.ok ? "⚪ " + (data.message || "已結束") : (data.error || data.message || "");
  };

  // ---------- 即時更新：WebSocket 為主，連不上才輪詢 ----------
  const topics = () => ["guilds"].concat(guildId ? ["quiz:" + guildId] : []);
  const resubscribe = () => { if (hub) hub.setTopics(topics()); };
  let timers = [];
  const syncPolling = () => {
    const want = !document.hidden && !wsLive;
    if (want && !timers.length) {
      loadGuilds(); pollState();
      timers = [setInterval(pollState, 1000), setInterval(loadGuilds, 6000)];
    } else if (!want && timers.length) {
      timers.forEach(clearInterval); timers = [];
    }
  };
  const onHub = (m) => {
    if (m.type === "quiz" && m.guild === guildId) {
      renderState(m.data);
      if (tab === "admin") refreshAdminStatus();
    } else if (m.type === "guilds") renderGuilds(m.data || []);
    else if (m.type === "error" && m.login) needLogin();
  };

  const boot = async () => {
    if (HB.inActivity && HB.activityReady) {
      try {
        const a = await HB.activityReady;
        activityGuild = (a && a.guildId) || null;
        if (activityGuild) guildId = activityGuild;
      } catch (e) {
        $("login-banner").classList.remove("hidden");
        $("login-banner").textContent = "無法在 Discord 內登入：" + (e && e.message ? e.message : e);
        return;
      }
    }
    try {
      const me = await fetch("/api/me").then((r) => r.json());
      if (me.authRequired && !me.loggedIn) { needLogin(); return; }
    } catch (_) { /* ignore */ }
    loadGuilds();
    pollState();
    hub = HB.connect({
      topics: topics(), onMessage: onHub,
      onStatus: (on) => { wsLive = on; syncPolling(); },
    });
    setTimeout(syncPolling, 1500);
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) hub.pause(); else hub.resume();
      syncPolling();
    });
  };
  boot();
})();
