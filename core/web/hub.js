// HarmonyBot 網頁共用：登入憑證、Discord Activity 偵測、WebSocket 即時推送。
// 每個頁面都先載入這支，再載入 activity.js 與頁面自己的腳本。
window.HB = (() => {
  "use strict";

  const params = new URLSearchParams(location.search);
  // 在 Discord Activity（語音頻道裡的嵌入網頁）中執行？
  const inActivity = params.has("frame_id") || /\.discordsays\.com$/i.test(location.hostname);

  // ---------- 登入憑證 ----------
  // 一般瀏覽器用 cookie；Activity 內 cookie 常被擋，改用 Authorization: Bearer <sid>。
  // sid 存在 sessionStorage（不行就用 window.name），換頁（例如到猜歌頁）也不用重新登入。
  const SID_KEY = "hb_sid", ACT_KEY = "hb_activity";
  const store = {
    get(k) { try { return sessionStorage.getItem(k); } catch (_) { return null; } },
    set(k, v) { try { sessionStorage.setItem(k, v); return true; } catch (_) { return false; } },
  };
  const readName = () => {
    try { return JSON.parse(window.name || "{}"); } catch (_) { return {}; }
  };
  let sid = store.get(SID_KEY) || (inActivity ? readName().sid : null) || null;
  let activity = null;
  try { activity = JSON.parse(store.get(ACT_KEY) || "null") || (inActivity ? readName().activity : null); }
  catch (_) { activity = null; }

  const persist = () => {
    const okSid = sid ? store.set(SID_KEY, sid) : true;
    const okAct = activity ? store.set(ACT_KEY, JSON.stringify(activity)) : true;
    if (inActivity && (!okSid || !okAct)) window.name = JSON.stringify({ sid, activity });
  };
  const setSid = (s) => { sid = s; persist(); };
  const setActivity = (a) => { activity = a; persist(); };

  // 同源 fetch 自動帶上 Authorization
  const nativeFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    if (!sid) return nativeFetch(input, init);
    const url = typeof input === "string" ? input : (input && input.url) || "";
    const sameOrigin = url.startsWith("/") || url.startsWith(location.origin);
    if (!sameOrigin) return nativeFetch(input, init);
    const opts = Object.assign({}, init || {});
    const headers = new Headers(opts.headers || (typeof input !== "string" && input.headers) || {});
    if (!headers.has("Authorization")) headers.set("Authorization", "Bearer " + sid);
    opts.headers = headers;
    return nativeFetch(input, opts);
  };

  // Activity 內不能直接載入外部圖片（CSP）→ 經由 bot 的 /api/img 轉送
  const img = (u) => (inActivity && /^https?:\/\//i.test(u || "") ? "/api/img?u=" + encodeURIComponent(u) : u);

  // ---------- WebSocket ----------
  // connect({ topics, onMessage(msg), onStatus(connected) }) → { setTopics, pause, resume, connected }
  const connect = (opts) => {
    let ws = null, topics = opts.topics || [], retry = 0, timer = 0, paused = false, live = false;
    const url = () => (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws" +
      (sid ? "?sid=" + encodeURIComponent(sid) : "");
    const status = (on) => { if (on !== live) { live = on; opts.onStatus && opts.onStatus(on); } };
    const send = (o) => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); };
    const open = () => {
      clearTimeout(timer);
      if (paused || (ws && ws.readyState <= 1)) return;
      let sock;
      try { sock = new WebSocket(url()); } catch (_) { schedule(); return; }
      ws = sock;
      sock.onopen = () => { retry = 0; status(true); send({ op: "sub", topics }); };
      sock.onmessage = (e) => {
        let m;
        try { m = JSON.parse(e.data); } catch (_) { return; }
        opts.onMessage && opts.onMessage(m);
      };
      sock.onclose = () => { if (ws === sock) ws = null; status(false); schedule(); };
      sock.onerror = () => { try { sock.close(); } catch (_) {} };
    };
    const schedule = () => {
      if (paused) return;
      clearTimeout(timer);
      timer = setTimeout(open, Math.min(15000, 1000 * Math.pow(2, retry++)));
    };
    open();
    return {
      setTopics(t) { topics = t; send({ op: "sub", topics }); },
      pause() { paused = true; clearTimeout(timer); if (ws) { const s = ws; ws = null; s.close(); } status(false); },
      resume() { if (!paused) return; paused = false; retry = 0; open(); },
      get connected() { return live; },
    };
  };

  return {
    inActivity, img, connect, setSid, setActivity,
    get sid() { return sid; },
    get activity() { return activity; },
    activityReady: null,   // activity.js 會填入 Promise
  };
})();
