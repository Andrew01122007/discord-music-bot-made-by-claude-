// HarmonyBot 網頁控制面板 — 向 bot 內建 API 取狀態並送出控制動作。
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const fmt = (sec) => {
    sec = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    const ss = String(s).padStart(2, "0");
    return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
  };

  // ---------- 小工具 ----------
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // 只允許 http(s) 圖片網址，避免把奇怪字串塞進 CSS url()
  const cssUrl = (u) => {
    if (!/^https?:\/\//i.test(u || "")) return "";
    const src = window.HB ? HB.img(u) : u;     // Discord Activity 內改走 /api/img 代理
    return `url("${String(src).replace(/["\\\n\r]/g, "")}")`;
  };
  const toggleClass = (el, cls, on) => { if (el) el.classList.toggle(cls, !!on); };
  const isTyping = (el) => el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable);

  // 由字串穩定產生顏色（給點歌人頭像 / 無縮圖時的封面漸層）
  const hue = (str) => {
    str = String(str || "");
    let h = 0;
    for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) % 360;
    return h;
  };
  const avatarColor = (name) => `hsl(${hue(name)},55%,52%)`;
  const gradient = (name) =>
    `linear-gradient(135deg,hsl(${hue(name)},60%,55%),hsl(${(hue(name) + 50) % 360},55%,28%))`;
  const initial = (name) => esc((name || "?").replace(/^@/, "").slice(0, 1).toUpperCase());
  const artStyle = (url, title) => (cssUrl(url) ? `background-image:${cssUrl(url)}` : `background:${gradient(title)}`);

  const store = {
    get: (k, d) => { try { return localStorage.getItem(k) ?? d; } catch (_) { return d; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch (_) {} },
  };

  const LOOKS = {
    blurple: { a: "#5865F2", g: "rgba(88,101,242,.45)", s: "rgba(88,101,242,.16)" },
    violet:  { a: "#9d6bff", g: "rgba(157,107,255,.45)", s: "rgba(157,107,255,.16)" },
    aqua:    { a: "#2fbdf0", g: "rgba(47,189,240,.42)", s: "rgba(47,189,240,.16)" },
  };

  // 固定的假波形（純視覺，可拖曳 seek）
  const WAVE = Array.from({ length: 84 }, (_, i) =>
    0.18 + 0.82 * Math.abs(Math.sin(i * 0.9) * Math.cos(i * 0.37) + 0.4 * Math.sin(i * 0.21))
  );

  const DEFAULT_TITLE = document.title;
  let guildId = store.get("hb_guild", null);
  let activityGuild = null;   // 在 Discord Activity 內 → 固定為該語音頻道所在的伺服器
  let hub = null, wsLive = false;
  let look = store.get("hb_look", "blurple");
  let accent = LOOKS.blurple.a;   // 快取目前主題色，避免每幀 getComputedStyle

  let state = null;          // 最近一次 /api/state
  let posBase = 0, posAt = 0; // 用來在輪詢之間平滑推進進度
  let dragging = null;        // 'seek' | 'vol'
  let dragVol = 0;
  let lastVolume = 0.5;       // 靜音前的音量

  // ---------- Toast 提示 ----------
  const toast = (msg, kind = "info") => {
    const wrap = $("toasts");
    if (!wrap || !msg) return;
    const t = document.createElement("div");
    t.className = "toast " + kind;
    t.setAttribute("role", kind === "error" ? "alert" : "status");
    t.textContent = msg;
    wrap.appendChild(t);
    requestAnimationFrame(() => t.classList.add("show"));
    setTimeout(() => { t.classList.remove("show"); setTimeout(() => t.remove(), 250); }, kind === "error" ? 4200 : 2600);
  };

  // ---------- API ----------
  const post = async (path, body) => {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    let data = null;
    try { data = await r.json(); } catch (_) {}
    if (r.status === 401) showLoginGate();
    if (!r.ok || (data && data.error)) throw new Error((data && (data.error || data.message)) || `HTTP ${r.status}`);
    return data;
  };

  const api = async (action, value) => {
    if (!guildId) { toast("請先讓機器人加入語音頻道", "error"); return null; }
    try {
      const data = await post("/api/action", { guild: guildId, action, value });
      if (data && !data.playlist) applyState(data);
      return data;
    } catch (e) {
      toast(e.message, "error");
      return null;
    }
  };

  // 加入歌曲/連結：若後端回報是播放清單，先彈出詢問框
  const addQuery = async (q) => {
    if (!q) return;
    toast("正在加入…");
    const data = await api("add", q);
    if (!data) return;
    if (data.playlist) showPlaylistPrompt(q, data.playlist);
    else if (data.added) toast("已加入：" + data.added, "ok");
  };

  // 播放清單詢問框（整個加入 / 只加單曲 / 取消）
  const showPlaylistPrompt = (url, pl) => {
    const ov = document.createElement("div");
    ov.className = "modal-ov";
    ov.innerHTML = `
      <div class="modal" role="dialog" aria-modal="true" aria-labelledby="pl-title">
        <div class="modal-t" id="pl-title">偵測到播放清單</div>
        <div class="modal-d"><b>${esc(pl.title)}</b><br>共 ${+pl.count || 0} 首歌曲，要全部加入播放清單嗎？</div>
        <div class="modal-btns">
          <button class="m-btn ghost" data-act="cancel">取消</button>
          <button class="m-btn ghost" data-act="one">只加單曲</button>
          <button class="m-btn primary" data-act="all">全部加入（${+pl.count || 0}）</button>
        </div>
      </div>`;
    const close = () => ov.remove();
    ov.addEventListener("click", (e) => { if (e.target === ov) close(); });
    ov.querySelector('[data-act="cancel"]').onclick = close;
    ov.querySelector('[data-act="one"]').onclick = async () => {
      close();
      const d = await api("addOne", url);
      if (d && d.added) toast("已加入：" + d.added, "ok");
    };
    ov.querySelector('[data-act="all"]').onclick = async () => {
      close();
      const d = await api("addPlaylist", url);
      if (d) toast(`正在加入 ${d.addedCount || pl.count} 首歌曲…`, "ok");
    };
    document.body.appendChild(ov);
    ov.querySelector('[data-act="all"]').focus();
  };

  // ---------- 主題 ----------
  const applyLook = () => {
    const L = LOOKS[look] || LOOKS.blurple;
    accent = L.a;
    const root = document.documentElement.style;
    root.setProperty("--accent", L.a);
    root.setProperty("--glow", L.g);
    root.setProperty("--soft", L.s);
    document.querySelectorAll("[data-look]").forEach((b) => {
      const on = b.dataset.look === look;
      b.setAttribute("aria-pressed", on);
      b.firstChild.style.boxShadow = on ? `0 0 0 3px ${LOOKS[b.dataset.look].g}` : "none";
    });
    waveLit = -1;            // 主題換了，波形全部重新上色
    renderWave();
    drawPing();
  };

  const renderLooks = () => {
    const wrap = $("looks");
    wrap.innerHTML = "";
    Object.keys(LOOKS).forEach((k) => {
      const b = document.createElement("button");
      b.className = "look-btn";
      b.dataset.look = k;
      b.title = "主題色：" + k;
      b.setAttribute("aria-label", "主題色 " + k);
      b.innerHTML = `<span class="look-dot" style="background:${LOOKS[k].a};"></span>`;
      b.onclick = () => { look = k; store.set("hb_look", k); applyLook(); };
      wrap.appendChild(b);
    });
    applyLook();
  };

  // ---------- 伺服器切換 ----------
  let guildsKey = "";
  const renderServers = (guilds) => {
    if (activityGuild) guildId = activityGuild;
    else if (!guildId || !guilds.find((g) => g.id === guildId)) guildId = guilds.length ? guilds[0].id : null;
    const key = guildId + "|" + guilds.map((g) => g.id + g.name).join(",");
    if (key === guildsKey) return;
    guildsKey = key;
    const wrap = $("servers");
    wrap.innerHTML = "";
    if (!guilds.length) {
      wrap.innerHTML = `<span class="srv-empty">尚無使用中的伺服器</span>`;
      return;
    }
    guilds.forEach((g) => {
      const b = document.createElement("button");
      b.className = "srv-btn" + (g.id === guildId ? " active" : "");
      b.setAttribute("aria-pressed", g.id === guildId);
      b.innerHTML = `<span class="srv-ico" style="background:${avatarColor(g.name)};">${initial(g.name)}</span><span class="srv-name">${esc(g.name)}</span>`;
      b.onclick = () => {
        guildId = g.id; store.set("hb_guild", g.id);
        renderServers(guilds); resubscribe(); refresh();
      };
      wrap.appendChild(b);
    });
  };

  let guildList = [];
  const loadGuilds = async () => {
    try {
      const r = await fetch("/api/guilds");
      if (r.status === 401) { showLoginGate(); return; }
      guildList = await r.json();
      const before = guildId;
      renderServers(guildList);
      if (guildId !== before) resubscribe();
    } catch (e) { /* bot 還沒起來 */ }
  };

  // ---------- WebSocket 即時推送（連不上時退回輪詢）----------
  const topics = () => ["guilds", "ping"].concat(guildId ? ["state:" + guildId] : []);
  const resubscribe = () => { if (hub) hub.setTopics(topics()); };
  const onHub = (m) => {
    if (m.type === "state") {
      if (m.guild === guildId) { applyState(m.data); setOnline(true); }
    } else if (m.type === "guilds") {
      guildList = m.data || [];
      const before = guildId;
      renderServers(guildList);
      if (guildId !== before) resubscribe();
    } else if (m.type === "ping") {
      pingWindowSec = m.windowSeconds || pingWindowSec;
      if (Array.isArray(m.history)) pingData = m.history;
      else if (m.point) {
        pingData.push(m.point);
        const cut = Date.now() - pingWindowSec * 1000;
        while (pingData.length && pingData[0].t < cut) pingData.shift();
      }
      updatePingStats(m.current);
      drawPing();
    } else if (m.type === "error" && m.login) {
      showLoginGate();
    }
  };
  const onHubStatus = (on) => {
    wsLive = on;
    syncJobs();
    if (on) setOnline(true);
  };

  // ---------- 顯示位置（兩次輪詢間平滑推進）----------
  const curTrack = () => (state && state.index >= 0 ? state.tracks[state.index] : null);
  const displayPos = () => {
    if (!state) return 0;
    let p = posBase;
    if (state.playing && !state.paused && dragging !== "seek") p += (performance.now() - posAt) / 1000;
    const cur = curTrack();
    const dur = cur ? cur.duration : 0;
    return dur ? Math.min(p, dur) : p;
  };

  // ---------- 套用狀態並渲染 ----------
  const applyState = (s) => {
    state = s;
    if (dragging !== "seek") {
      posBase = s.position || 0;
      posAt = performance.now();
    }
    if (s.volume > 0) lastVolume = s.volume;
    render();
  };

  let refreshing = false;
  const refresh = async () => {
    if (!guildId) { state = null; render(); return; }
    if (refreshing) return;          // 上一次還沒回來就跳過，避免請求堆積
    refreshing = true;
    try {
      const r = await fetch("/api/state?guild=" + encodeURIComponent(guildId));
      if (r.status === 401) { showLoginGate(); return; }
      if (!r.ok) return;
      applyState(await r.json());
      setOnline(true);
    } catch (e) {
      setOnline(false);
    } finally {
      refreshing = false;
    }
  };

  let online = true;
  const setOnline = (on) => {
    if (on === online) return;
    online = on;
    if (!on) toast("與機器人的連線中斷，重試中…", "error");
    else toast("已重新連上機器人", "ok");
  };

  // ---------- 渲染（只更新有變動的部分）----------
  let queueKey = "", listenersKey = "", npKey = "", pausedKey = null;

  const renderListeners = (list) => {
    const key = list.map((m) => (m.name || m) + (m.avatar || "")).join("|");
    if (key === listenersKey) return;
    listenersKey = key;
    const lwrap = $("listeners");
    lwrap.innerHTML = "";
    list.slice(0, 5).forEach((m, i) => {
      const name = typeof m === "string" ? m : m.name;
      const avatar = typeof m === "string" ? null : m.avatar;
      const d = document.createElement("div");
      d.className = "avatar listener";
      d.title = name;
      if (i > 0) d.style.marginLeft = "-7px";
      setAvatar(d, name, avatar);
      lwrap.appendChild(d);
    });
    if (list.length > 5) {
      const more = document.createElement("div");
      more.className = "avatar listener more";
      more.style.marginLeft = "-7px";
      more.textContent = "+" + (list.length - 5);
      lwrap.appendChild(more);
    }
  };

  const renderQueue = (tracks, index) => {
    $("q-count").textContent = tracks.length;
    $("q-total").textContent = fmt(tracks.reduce((a, t) => a + (t.duration || 0), 0));
    const key = index + "#" + tracks.map((t) => t.url + "\u0001" + t.requester).join("\u0002");
    if (key === queueKey) return;
    queueKey = key;
    const ql = $("queue");
    if (!tracks.length) {
      ql.innerHTML = `<div class="q-empty">佇列是空的<br><span>在上方搜尋或貼上 YouTube 連結</span></div>`;
      return;
    }
    const frag = document.createDocumentFragment();
    tracks.forEach((t, i) => {
      const isCur = i === index;
      const row = document.createElement("div");
      row.className = "q-row" + (isCur ? " cur" : "");
      row.dataset.i = i;
      row.tabIndex = 0;
      row.setAttribute("role", "button");
      row.setAttribute("aria-label", `播放第 ${i + 1} 首：${t.title}`);
      row.innerHTML = `
        <div class="q-num">${isCur
          ? `<div class="eq" aria-hidden="true"><span></span><span></span><span></span></div>`
          : `<span class="mono">${String(i + 1).padStart(2, "0")}</span>`}</div>
        <div class="art" style="width:42px;height:42px;${esc(artStyle(t.thumbnail, t.title))}"></div>
        <div class="q-text">
          <div class="q-title${isCur ? " cur" : ""}">${esc(t.title)}</div>
          <div class="q-sub">${esc(t.artist || "")}</div>
        </div>
        <div class="q-tail">
          ${avatarHTML(t.requester, t.requesterAvatar, 21, 9.5)}
          <span class="mono q-dur">${fmt(t.duration)}</span>
          <button class="x-btn" data-rm="${i}" title="移除" aria-label="移除 ${esc(t.title)}">×</button>
        </div>`;
      frag.appendChild(row);
    });
    ql.innerHTML = "";
    ql.appendChild(frag);
    // 讓目前播放的歌保持在佇列可視範圍內（只捲動佇列本身，不捲整頁）
    const curRow = ql.querySelector(".q-row.cur");
    if (curRow && !ql.matches(":hover") && ql.scrollHeight > ql.clientHeight) {
      const top = curRow.offsetTop - ql.offsetTop, bottom = top + curRow.offsetHeight;
      if (top < ql.scrollTop) ql.scrollTop = top - 8;
      else if (bottom > ql.scrollTop + ql.clientHeight) ql.scrollTop = bottom - ql.clientHeight + 8;
    }
  };

  const render = () => {
    const s = state;
    const connected = !!(s && s.connected);

    // 連線狀態
    $("conn-dot").style.background = connected ? "#23a55a" : "#80848e";
    $("conn-text").textContent = connected ? `連線中 · ${s.latency}ms` : "未連線";
    $("vc-name").textContent = connected && s.channel ? s.channel : "—";

    renderListeners(connected ? s.listeners || [] : []);

    const tracks = s ? s.tracks || [] : [];
    const cur = curTrack();
    renderQueue(tracks, s ? s.index : -1);

    // 佇列工具列狀態
    setActive($("btn-autoplay"), s && s.autoplay);
    setActive($("btn-shuffle"), s && s.shuffle);
    setActive($("btn-loop"), s && s.loopMode > 0);
    toggleClass($("loop-one"), "hidden", !(s && s.loopMode === 2));

    // 正在播放區
    const hasCur = connected && cur;
    toggleClass($("np-empty"), "hidden", hasCur);
    toggleClass($("btn-join-here"), "hidden", connected || !(activityGuild || me.loggedIn));
    toggleClass($("np-body"), "hidden", !hasCur);
    if (!hasCur) {
      if (npKey) document.title = DEFAULT_TITLE;
      npKey = ""; stopWaveLoop(); return;
    }

    const k = cur.url + "|" + cur.thumbnail + "|" + cur.title;
    if (k !== npKey) {
      npKey = k;
      const bg = artStyle(cur.thumbnail, cur.title);
      $("np-backdrop").style.cssText = bg;
      $("np-art").style.cssText = bg;
      $("np-title").textContent = cur.title;
      $("np-artist").textContent = cur.artist || "";
      $("np-req").textContent = cur.requester || "—";
      setAvatar($("np-req-av"), cur.requester, cur.requesterAvatar);
      document.title = `${cur.title} · HarmonyBot`;
      waveLit = -1;
    }
    $("np-state").textContent = s.downloading ? "緩衝中…（下載以便跳轉）"
      : s.paused ? "已暫停" : "正在播放";
    toggleClass($("np-art"), "paused", s.paused);

    // 播放/暫停按鈕圖示
    if (pausedKey !== s.paused) {
      pausedKey = s.paused;
      const btn = $("btn-play");
      btn.innerHTML = s.paused
        ? `<svg width="30" height="30" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5v14l11-7z"/></svg>`
        : `<svg width="28" height="28" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="5" width="4" height="14" rx="1.3"/><rect x="14" y="5" width="4" height="14" rx="1.3"/></svg>`;
      btn.setAttribute("aria-label", s.paused ? "播放" : "暫停");
    }
    setActive($("btn-shuffle2"), s.shuffle);
    toggleClass($("btn-shuffle2"), "dim", !s.shuffle);
    setActive($("btn-loop2"), s.loopMode > 0);
    toggleClass($("btn-loop2"), "dim", s.loopMode === 0);
    toggleClass($("loop-one2"), "hidden", s.loopMode !== 2);
    const loopTitle = ["循環：關", "循環：整列", "循環：單曲"][s.loopMode] || "循環";
    $("btn-loop").title = $("btn-loop2").title = loopTitle;

    renderVolume();
    renderWave();
    if (s.playing && !s.paused) startWaveLoop(); else stopWaveLoop();
  };

  const setActive = (el, on) => {
    if (!el) return;
    el.classList.toggle("active", !!on);
    el.setAttribute("aria-pressed", !!on);
  };

  const renderVolume = () => {
    const vol = dragging === "vol" ? dragVol : state ? state.volume : 0;
    const pct = (vol * 100).toFixed(1) + "%";
    $("vol-fill").style.width = pct;
    $("vol-thumb").style.left = pct;
    $("vol-pct").textContent = Math.round(vol * 100) + "%";
    $("vol-track").setAttribute("aria-valuenow", Math.round(vol * 100));
    toggleClass($("btn-mute"), "muted", vol === 0);
  };

  // ---------- 波形：只重新上色有變動的 bar ----------
  let waveLit = -1;   // 目前有幾個 bar 是亮的（-1 = 需全部重畫）
  const renderWave = () => {
    const cur = curTrack();
    if (!cur) return;
    const wave = $("wave");
    if (wave.querySelectorAll(".bar").length !== WAVE.length) {
      wave.querySelectorAll(".bar").forEach((b) => b.remove());
      const frag = document.createDocumentFragment();
      WAVE.forEach((h) => {
        const b = document.createElement("div");
        b.className = "bar";
        b.style.height = (h * 100).toFixed(0) + "%";
        frag.appendChild(b);
      });
      wave.prepend(frag);
      waveLit = -1;
    }
    const dur = cur.duration || 0;
    const pos = displayPos();
    const lit = dur ? Math.round(Math.min(1, pos / dur) * WAVE.length) : 0;
    if (lit !== waveLit) {
      const bars = wave.querySelectorAll(".bar");
      const from = waveLit < 0 ? 0 : Math.min(lit, waveLit);
      const to = waveLit < 0 ? WAVE.length : Math.max(lit, waveLit);
      for (let i = from; i < to; i++) bars[i].style.background = i < lit ? accent : "";
      waveLit = lit;
    }
    $("t-cur").textContent = fmt(pos);
    $("t-total").textContent = dur ? fmt(dur) : "直播";
    wave.setAttribute("aria-valuenow", Math.floor(pos));
    wave.setAttribute("aria-valuemax", Math.floor(dur));
    wave.setAttribute("aria-valuetext", `${fmt(pos)} / ${fmt(dur)}`);
  };

  // 播放中用 rAF 推進進度（每 ~250ms 更新一次即可）
  let rafId = 0, lastWave = 0;
  const waveTick = (t) => {
    rafId = requestAnimationFrame(waveTick);
    if (t - lastWave < 250) return;
    lastWave = t;
    if (dragging !== "seek") renderWave();
  };
  const startWaveLoop = () => { if (!rafId) rafId = requestAnimationFrame(waveTick); };
  const stopWaveLoop = () => { if (rafId) cancelAnimationFrame(rafId); rafId = 0; };

  // ---------- Ping 折線圖（近 10 分鐘）----------
  let pingData = [];          // [{t: epochMs, ms}]
  let pingWindowSec = 600;

  // 把 #rrggbb 轉成帶透明度的 rgba（給折線下方漸層填色）
  const hexA = (hex, a) => {
    const m = (hex || "").replace("#", "");
    const n = m.length === 3 ? m.split("").map((c) => c + c).join("") : m;
    const r = parseInt(n.slice(0, 2), 16) || 88;
    const g = parseInt(n.slice(2, 4), 16) || 101;
    const b = parseInt(n.slice(4, 6), 16) || 242;
    return `rgba(${r},${g},${b},${a})`;
  };

  // 取一個比 v 大的「漂亮」整數（10/20/50/100…），讓 y 軸刻度好看
  const niceCeil = (v) => {
    if (v <= 0) return 10;
    const pow = Math.pow(10, Math.floor(Math.log10(v)));
    const n = v / pow;
    const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10;
    return step * pow;
  };

  const fetchPing = async () => {
    try {
      const d = await fetch("/api/ping").then((r) => r.json());
      pingData = Array.isArray(d.history) ? d.history : [];
      pingWindowSec = d.windowSeconds || 600;
      updatePingStats(d.current);
      drawPing();
    } catch (e) { /* ignore */ }
  };

  const updatePingStats = (current) => {
    const set = (id, v) => { const el = $(id); if (el) el.textContent = v == null ? "—" : v + "ms"; };
    set("ping-now", current);
    if (pingData.length) {
      let sum = 0, mn = Infinity, mx = -Infinity;
      for (const d of pingData) { sum += d.ms; if (d.ms < mn) mn = d.ms; if (d.ms > mx) mx = d.ms; }
      set("ping-avg", Math.round(sum / pingData.length));
      set("ping-min", mn);
      set("ping-max", mx);
    } else {
      set("ping-avg", null); set("ping-min", null); set("ping-max", null);
    }
  };

  const drawPing = () => {
    const cv = $("ping-chart");
    if (!cv) return;
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth, h = cv.clientHeight;
    if (!w || !h) return;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
      cv.width = Math.round(w * dpr);
      cv.height = Math.round(h * dpr);
    }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const padL = 40, padR = 12, padT = 10, padB = 18;
    const plotW = w - padL - padR, plotH = h - padT - padB;
    if (plotW <= 0 || plotH <= 0) return;

    const now = Date.now();
    const windowMs = pingWindowSec * 1000;
    const t0 = now - windowMs;

    let maxV = 100;
    if (pingData.length) { maxV = 0; for (const d of pingData) if (d.ms > maxV) maxV = d.ms; }
    const hi = niceCeil(Math.max(maxV * 1.15, 20)), lo = 0;
    const X = (t) => padL + ((t - t0) / windowMs) * plotW;
    const Y = (v) => padT + (1 - (v - lo) / (hi - lo)) * plotH;

    // 水平格線 + ms 標籤
    ctx.font = "10px 'JetBrains Mono', monospace";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const v = lo + (hi - lo) * (i / 4), y = Y(v);
      ctx.strokeStyle = "rgba(255,255,255,0.06)";
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.fillStyle = "#6c7079";
      ctx.textAlign = "right"; ctx.textBaseline = "middle";
      ctx.fillText(Math.round(v), padL - 6, y);
    }

    // 垂直時間格線（每 2 分鐘；窄螢幕每 5 分鐘）
    const stepMin = plotW < 360 ? 5 : 2;
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    for (let m = 0; m <= 10; m += stepMin) {
      const x = X(now - m * 60000);
      ctx.strokeStyle = "rgba(255,255,255,0.04)";
      ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, padT + plotH); ctx.stroke();
      ctx.fillStyle = "#6c7079";
      ctx.fillText(m === 0 ? "現在" : "-" + m + "分", x, padT + plotH + 4);
    }

    if (!pingData.length) {
      ctx.fillStyle = "#6c7079";
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      ctx.font = "12px sans-serif";
      ctx.fillText("尚無延遲資料", padL + plotW / 2, padT + plotH / 2);
      return;
    }

    const pts = pingData.map((d) => [X(d.t), Y(d.ms)]);
    ctx.save();
    ctx.beginPath(); ctx.rect(padL, padT, plotW, plotH); ctx.clip();

    // 折線下方漸層
    const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
    grad.addColorStop(0, hexA(accent, 0.28));
    grad.addColorStop(1, hexA(accent, 0));
    ctx.beginPath();
    ctx.moveTo(pts[0][0], padT + plotH);
    pts.forEach((p) => ctx.lineTo(p[0], p[1]));
    ctx.lineTo(pts[pts.length - 1][0], padT + plotH);
    ctx.closePath();
    ctx.fillStyle = grad; ctx.fill();

    // 折線本體
    ctx.beginPath();
    pts.forEach((p, i) => (i ? ctx.lineTo(p[0], p[1]) : ctx.moveTo(p[0], p[1])));
    ctx.strokeStyle = accent; ctx.lineWidth = 1.8;
    ctx.lineJoin = "round"; ctx.stroke();
    ctx.restore();

    // 目前點
    const last = pts[pts.length - 1];
    ctx.fillStyle = accent;
    ctx.beginPath(); ctx.arc(last[0], last[1], 3, 0, Math.PI * 2); ctx.fill();
  };

  // 點歌人頭像：有 Discord 頭貼就顯示圖片，否則退回彩色字母圓圈
  const setAvatar = (el, name, url) => {
    if (!el) return;
    el.title = name || "";
    const u = cssUrl(url);
    if (u) {
      el.style.background = "";
      el.style.backgroundImage = u;
      el.style.backgroundSize = "cover";
      el.style.backgroundPosition = "center";
      el.textContent = "";
    } else {
      el.style.backgroundImage = "";
      el.style.background = avatarColor(name);
      el.innerHTML = initial(name);
    }
  };
  const avatarHTML = (name, url, size, fontSize) => {
    const base = `width:${size}px;height:${size}px;font-size:${fontSize}px;`;
    const u = cssUrl(url);
    if (u) {
      return `<div class="avatar" title="${esc(name)}" style="${base}background-image:${esc(u)};background-size:cover;background-position:center;"></div>`;
    }
    return `<div class="avatar" title="${esc(name)}" style="${base}background:${avatarColor(name)};">${initial(name)}</div>`;
  };

  // ---------- 拖曳：進度 / 音量 ----------
  const fracX = (el, e) => {
    const r = el.getBoundingClientRect();
    return Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
  };

  const setVolume = (v) => {
    v = Math.min(1, Math.max(0, v));
    if (state) { state.volume = v; renderVolume(); }
    return api("volume", v);
  };

  const seekTo = (sec) => {
    const cur = curTrack();
    if (!cur || !cur.duration) return;
    sec = Math.min(cur.duration, Math.max(0, sec));
    posBase = sec; posAt = performance.now(); waveLit = -1; renderWave();
    return api("seek", sec);
  };

  const wireDrag = (el, kind) => {
    const down = (e) => {
      if (e.button !== undefined && e.button !== 0) return;
      dragging = kind;
      try { el.setPointerCapture(e.pointerId); } catch (_) {}
      move(e);
    };
    const move = (e) => {
      if (kind === "seek") showWaveTip(e);
      if (dragging !== kind) return;
      const f = fracX(el, e);
      if (kind === "seek") {
        const cur = curTrack();
        if (cur) { posBase = f * (cur.duration || 0); posAt = performance.now(); renderWave(); }
      } else {
        dragVol = f; renderVolume();
      }
    };
    const up = (e) => {
      if (dragging !== kind) return;
      const f = fracX(el, e);
      dragging = null;
      if (kind === "seek") {
        const cur = curTrack();
        if (cur) seekTo(f * (cur.duration || 0));
      } else {
        setVolume(f);
      }
    };
    el.addEventListener("pointerdown", down);
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up);
    el.addEventListener("pointercancel", () => { dragging = null; render(); });
    if (kind === "seek") el.addEventListener("pointerleave", () => { $("wave-tip").hidden = true; });
  };

  // 波形 hover：顯示要跳到的時間
  const showWaveTip = (e) => {
    const cur = curTrack();
    const tip = $("wave-tip");
    if (!cur || !cur.duration || e.pointerType === "touch" && !dragging) { tip.hidden = true; return; }
    const f = fracX($("wave"), e);
    tip.textContent = fmt(f * cur.duration);
    tip.style.left = (f * 100).toFixed(2) + "%";
    tip.hidden = false;
  };

  // ---------- 搜尋 ----------
  let searching = false;
  const showResults = (list, msg) => {
    const box = $("results");
    box.classList.remove("hidden");
    if (msg) { box.innerHTML = `<div class="results-msg">${esc(msg)}</div>`; return; }
    box.innerHTML = `<div class="results-h">搜尋結果</div>`;
    list.forEach((r) => {
      const row = document.createElement("div");
      row.className = "res-row";
      row.tabIndex = 0;
      row.setAttribute("role", "button");
      row.innerHTML = `
        <div class="art" style="width:36px;height:36px;${esc(artStyle(r.thumbnail, r.title))}"></div>
        <div class="q-text">
          <div class="res-title">${esc(r.title)}</div>
          <div class="q-sub">${esc(r.artist)}</div>
        </div>
        <span class="mono res-dur">${fmt(r.duration)}</span>
        <div class="add-pill" aria-hidden="true">+</div>`;
      const pick = async () => {
        hideResults();
        $("search").value = "";
        $("search-clear").classList.add("hidden");
        await addQuery(r.url);
      };
      row.onclick = pick;
      row.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } };
      box.appendChild(row);
    });
  };
  const hideResults = () => $("results").classList.add("hidden");

  const runSearch = async () => {
    const q = $("search").value.trim();
    if (!q || searching) return;
    // 直接是網址就加入，否則做搜尋
    if (/^https?:\/\//i.test(q)) {
      $("search").value = ""; $("search-clear").classList.add("hidden");
      await addQuery(q);
      return;
    }
    searching = true;
    $("search-box").classList.add("busy");
    showResults([], "搜尋中…");
    try {
      const list = await post("/api/search", { query: q });
      if (Array.isArray(list) && list.length) showResults(list);
      else showResults([], "找不到結果，換個關鍵字試試");
    } catch (e) {
      showResults([], e.message);
    } finally {
      searching = false;
      $("search-box").classList.remove("busy");
    }
  };

  // ---------- 帳號綁定 / 加入語音 ----------
  let lastFocus = null;
  const modalShow = (html) => {
    if ($("modal").classList.contains("hidden")) lastFocus = document.activeElement;
    $("modal-body").innerHTML = html;
    $("modal").classList.remove("hidden");
    $("modal-close").focus();
  };
  const modalClose = () => {
    $("modal").classList.add("hidden");
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  };

  let me = { loggedIn: false };

  const refreshAccount = async () => {
    try {
      me = await fetch("/api/me").then((r) => r.json());
      $("account-label").textContent = me.loggedIn ? me.name : "Discord 登入";
      toggleClass($("btn-account"), "logged-in", me.loggedIn);
      if (me.loggedIn || me.local) gate(null);
      render();
    } catch (e) { /* ignore */ }
    return me;
  };

  // ---------- 登入提示（從外部網路 / Discord Activity 開啟時）----------
  const gate = (html) => {
    const g = $("gate");
    if (!g) return;
    if (!html) { g.classList.add("hidden"); return; }
    $("gate-body").innerHTML = html;
    g.classList.remove("hidden");
  };
  const showLoginGate = () => {
    if (HB.inActivity) {
      gate(`<h3>🔒 登入已失效</h3><p>請關閉這個 Activity 後重新開啟。</p>`);
    } else {
      gate(`<h3>🔒 請先用 Discord 登入</h3>
        <p>從外部網路開啟控制面板時需要先登入；登入後，要和機器人在同一個語音頻道裡才能操作播放。</p>
        <a class="btn-primary gate-btn" href="/auth/login">用 Discord 登入</a>`);
    }
  };

  const startActivity = async () => {
    gate(`<h3>🎧 正在連線 Discord…</h3>
      <p>第一次開啟時，Discord 會詢問是否允許 HarmonyBot 讀取你的使用者名稱。</p>`);
    try {
      const a = await HB.activityReady;
      activityGuild = (a && a.guildId) || null;
      if (activityGuild) guildId = activityGuild;
      document.body.classList.add("in-activity");
      gate(null);
      return true;
    } catch (e) {
      gate(`<h3>無法在 Discord 內登入</h3><p>${esc(e && e.message ? e.message : e)}</p>`);
      return false;
    }
  };

  const openAccount = async () => {
    if (!me.loggedIn) {
      if (HB.inActivity) { showLoginGate(); return; }
      window.location.href = "/auth/login"; return;
    }
    showVoiceOptions();
  };

  // 「讓機器人加入我的語音」：Activity 內直接加入這個語音頻道，否則列出可加入的頻道
  const joinHere = () => (activityGuild ? joinGuild(activityGuild) : openAccount());

  const showVoiceOptions = async () => {
    modalShow(`<h3 id="modal-title">加入我的語音</h3><p>搜尋你所在的語音頻道…</p>`);
    try {
      const d = await fetch("/api/voice-options").then((r) => r.json());
      if (!d.bound) { window.location.href = "/auth/login"; return; }
      let html = `<h3 id="modal-title">嗨，${esc(me.name)}</h3>`;
      if (!d.options.length) {
        html += `<p>找不到你所在的語音頻道。請先在 Discord 加入一個語音頻道，再回來點一次。</p>`;
      } else {
        html += `<p>選一個伺服器，機器人會加入你所在的語音頻道：</p>`;
        d.options.forEach((o) => {
          html += `<button class="opt-row" data-gid="${esc(o.guildId)}">
            <span class="srv-ico" style="background:${avatarColor(o.guildName)};">${initial(o.guildName)}</span>
            <div class="q-text">
              <div class="opt-name">${esc(o.guildName)}</div>
              <div class="q-sub">🔊 ${esc(o.channelName)}</div>
            </div></button>`;
        });
      }
      if (!HB.inActivity) html += `<button class="btn-ghost" id="acct-logout">登出</button>`;
      modalShow(html);
      $("modal-body").querySelectorAll("[data-gid]").forEach((el) => {
        el.onclick = () => joinGuild(el.dataset.gid);
      });
      if ($("acct-logout")) $("acct-logout").onclick = async () => {
        await fetch("/auth/logout", { method: "POST" });
        await refreshAccount();
        modalClose();
        toast("已登出");
      };
    } catch (e) {
      modalShow(`<h3>失敗</h3><p>${esc(String(e))}</p>`);
    }
  };

  const joinGuild = async (gid) => {
    modalShow(`<h3>加入中…</h3><p>正在把機器人加入你的語音頻道…</p>`);
    try {
      const d = await fetch("/api/join", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ guild: gid }),
      }).then((r) => r.json());
      if (d.ok) {
        guildId = gid; store.set("hb_guild", gid);
        modalClose();
        toast(d.message ? "已加入：" + d.message : "已加入語音頻道", "ok");
        resubscribe();
        await loadGuilds();
        await refresh();
      } else {
        modalShow(`<h3>加入失敗</h3><p>${esc(d.message || d.error || "未知錯誤")}</p>
          <button class="btn-ghost" data-close>關閉</button>`);
        $("modal-body").querySelector("[data-close]").onclick = modalClose;
      }
    } catch (e) {
      modalShow(`<h3>加入失敗</h3><p>${esc(String(e))}</p>`);
    }
  };

  // ---------- 輪詢排程 ----------
  // fallback=true 的工作只在 WebSocket 連不上時才跑；分頁隱藏時全部暫停。
  const jobs = [];
  const every = (fn, ms, fallback = false) => jobs.push({ fn, ms, fallback, id: 0 });
  const syncJobs = () => jobs.forEach((j) => {
    const want = !document.hidden && (!j.fallback || !wsLive);
    if (want && !j.id) { j.id = setInterval(j.fn, j.ms); j.fn(); }
    if (!want && j.id) { clearInterval(j.id); j.id = 0; }
  });
  const onVisibility = () => {
    if (document.hidden) {
      if (hub) hub.pause();
      stopWaveLoop();
    } else {
      refreshAccount();
      if (hub) hub.resume();
    }
    syncJobs();
  };

  // ---------- 鍵盤快捷鍵 ----------
  const onKey = (e) => {
    if (e.key === "Escape") {
      const ov = document.querySelector(".modal-ov");
      if (ov) { ov.remove(); return; }
      if (!$("modal").classList.contains("hidden")) { modalClose(); return; }
      hideResults();
      if (document.activeElement === $("search")) $("search").blur();
      return;
    }
    if (isTyping(document.activeElement) || e.ctrlKey || e.metaKey || e.altKey) return;
    if (document.querySelector(".modal-ov") || !$("modal").classList.contains("hidden")) return;
    const onBtn = document.activeElement && document.activeElement.closest("button,[role=button]");
    switch (e.key) {
      case " ":
        if (onBtn) return;          // 讓空白鍵照常觸發聚焦中的按鈕
        e.preventDefault(); api("togglePlay"); break;
      case "ArrowRight":
        if (e.shiftKey) { e.preventDefault(); seekTo(displayPos() + 10); } else api("next");
        break;
      case "ArrowLeft":
        if (e.shiftKey) { e.preventDefault(); seekTo(displayPos() - 10); } else api("prev");
        break;
      case "ArrowUp":
        e.preventDefault(); if (state) setVolume(state.volume + 0.05); break;
      case "ArrowDown":
        e.preventDefault(); if (state) setVolume(state.volume - 0.05); break;
      case "m": case "M":
        toggleMute(); break;
      case "/":
        e.preventDefault(); $("search").focus(); break;
      case "?":
        $("shortcuts").classList.toggle("hidden"); break;
      default: return;
    }
  };

  const toggleMute = () => {
    if (!state) return;
    setVolume(state.volume > 0 ? 0 : (lastVolume || 0.5));
  };

  const init = () => {
    renderLooks();

    $("btn-account").onclick = openAccount;
    $("modal-close").onclick = modalClose;
    $("modal").addEventListener("click", (e) => { if (e.target.id === "modal") modalClose(); });

    $("btn-play").onclick = () => api("togglePlay");
    $("btn-prev").onclick = () => api("prev");
    $("btn-next").onclick = () => api("next");
    $("btn-loop").onclick = $("btn-loop2").onclick = () => api("loop");
    $("btn-shuffle").onclick = $("btn-shuffle2").onclick = () => api("shuffle");
    $("btn-autoplay").onclick = () => api("autoplay");
    $("btn-clear").onclick = () => {
      const b = $("btn-clear");
      if (!b.classList.contains("confirm")) {   // 二次確認，避免誤刪整個佇列
        b.classList.add("confirm");
        b.title = "再按一次確認清空";
        toast("再按一次清空佇列");
        setTimeout(() => { b.classList.remove("confirm"); b.title = "清空佇列"; }, 2500);
        return;
      }
      b.classList.remove("confirm");
      api("clear");
    };
    $("btn-mute").onclick = toggleMute;
    $("btn-help").onclick = () => $("shortcuts").classList.toggle("hidden");
    $("shortcuts").addEventListener("click", () => $("shortcuts").classList.add("hidden"));

    // 佇列：事件委派（不用每次重建都綁事件）
    const ql = $("queue");
    ql.addEventListener("click", (e) => {
      const rm = e.target.closest("[data-rm]");
      if (rm) { e.stopPropagation(); api("remove", +rm.dataset.rm); return; }
      const row = e.target.closest(".q-row");
      if (row) api("jump", +row.dataset.i);
    });
    ql.addEventListener("keydown", (e) => {
      const row = e.target.closest(".q-row");
      if (!row || e.target.closest("[data-rm]")) return;
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); api("jump", +row.dataset.i); }
      if (e.key === "Delete") { e.preventDefault(); api("remove", +row.dataset.i); }
    });

    wireDrag($("wave"), "seek");
    wireDrag($("vol-track"), "vol");
    $("wave").addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight") { e.preventDefault(); e.stopPropagation(); seekTo(displayPos() + 5); }
      if (e.key === "ArrowLeft") { e.preventDefault(); e.stopPropagation(); seekTo(displayPos() - 5); }
    });
    $("vol-track").addEventListener("keydown", (e) => {
      if (!state) return;
      if (e.key === "ArrowRight" || e.key === "ArrowUp") { e.preventDefault(); e.stopPropagation(); setVolume(state.volume + 0.05); }
      if (e.key === "ArrowLeft" || e.key === "ArrowDown") { e.preventDefault(); e.stopPropagation(); setVolume(state.volume - 0.05); }
    });

    const search = $("search");
    search.addEventListener("input", () => {
      $("search-clear").classList.toggle("hidden", !search.value);
      if (!search.value) hideResults();
    });
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); runSearch(); }
      if (e.key === "ArrowDown") {
        const first = $("results").querySelector(".res-row");
        if (first) { e.preventDefault(); first.focus(); }
      }
    });
    $("results").addEventListener("keydown", (e) => {
      const row = e.target.closest(".res-row");
      if (!row) return;
      if (e.key === "ArrowDown" && row.nextElementSibling) { e.preventDefault(); row.nextElementSibling.focus(); }
      if (e.key === "ArrowUp") { e.preventDefault(); (row.previousElementSibling?.classList.contains("res-row") ? row.previousElementSibling : search).focus(); }
    });
    $("search-clear").onclick = () => {
      search.value = ""; $("search-clear").classList.add("hidden");
      hideResults(); search.focus();
    };
    document.addEventListener("click", (e) => {
      if (!e.target.closest(".search-wrap")) hideResults();
    });
    document.addEventListener("keydown", onKey);

    $("btn-join-here").onclick = joinHere;

    let resizeT = 0;
    window.addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(drawPing, 120); });
    boot();
  };

  const boot = async () => {
    if (HB.inActivity && !(await startActivity())) return;
    await refreshAccount();
    if (me.authRequired && !me.loggedIn) { showLoginGate(); return; }

    // WebSocket 推送為主；連不上時才用輪詢（fallback）
    every(refresh, 1000, true);        // 播放狀態
    every(loadGuilds, 5000, true);     // 伺服器清單
    every(fetchPing, 3000, true);      // Ping 折線圖
    every(refreshAccount, 30000);
    hub = HB.connect({ topics: topics(), onMessage: onHub, onStatus: onHubStatus });
    // 給 WebSocket 一點時間連上；連不上才開始輪詢
    setTimeout(syncJobs, 1500);
    refresh();
    loadGuilds();
    fetchPing();
    document.addEventListener("visibilitychange", onVisibility);
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
