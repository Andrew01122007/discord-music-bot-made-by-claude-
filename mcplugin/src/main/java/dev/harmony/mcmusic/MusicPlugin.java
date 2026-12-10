package dev.harmony.mcmusic;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.bukkit.ChatColor;
import org.bukkit.command.Command;
import org.bukkit.command.CommandSender;
import org.bukkit.entity.Player;
import org.bukkit.plugin.java.JavaPlugin;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;

/**
 * HarmonyMusic — 讓 Minecraft 玩家用指令控制 Discord 音樂機器人。
 *
 * 插件本身不播放音訊（Minecraft 原版做不到串流任意音樂），而是呼叫 bot 的
 * 本機 HTTP API（預設 http://127.0.0.1:8080），把歌加進 Discord 語音佇列。
 * 同時掛在 Discord 語音裡的玩家就會聽到。
 */
public final class MusicPlugin extends JavaPlugin {

    private static final List<String> SUBS = Arrays.asList(
            "play", "skip", "pause", "np", "queue", "vol", "loop", "shuffle", "autoplay",
            "clear", "bind", "join", "help");

    private final HttpClient http = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(5))
            .build();

    private String apiBase;
    private String guildId;          // 設定檔指定；留空則自動偵測
    private volatile String cachedGuild;

    @Override
    public void onEnable() {
        saveDefaultConfig();
        apiBase = getConfig().getString("api-base", "http://127.0.0.1:8080").replaceAll("/+$", "");
        guildId = getConfig().getString("guild-id", "").trim();
        getLogger().info("HarmonyMusic 已啟用，bot API = " + apiBase
                + (guildId.isEmpty() ? "（自動選伺服器）" : "（伺服器 " + guildId + "）"));
    }

    // ---- 指令 --------------------------------------------------------------
    @Override
    public boolean onCommand(CommandSender sender, Command command, String label, String[] args) {
        if (args.length == 0) {
            usage(sender);
            return true;
        }
        String sub = args[0].toLowerCase(Locale.ROOT);
        String rest = args.length > 1
                ? String.join(" ", Arrays.copyOfRange(args, 1, args.length)) : "";

        switch (sub) {
            case "help":
                usage(sender);
                return true;
            case "play":
            case "p":
                if (rest.isEmpty()) {
                    msg(sender, "&c用法：/music play <歌名或 YouTube 連結>");
                    return true;
                }
                runAsync(() -> doAdd(sender, rest));
                return true;
            case "skip":
            case "next":
                runAsync(() -> doAction(sender, "skip", null, "&a⏭ 已跳過"));
                return true;
            case "pause":
            case "resume":
            case "toggle":
                runAsync(() -> doAction(sender, "togglePlay", null, "&a⏯ 已切換 播放/暫停"));
                return true;
            case "loop":
                runAsync(() -> doAction(sender, "loop", null, "&a🔁 已切換循環模式"));
                return true;
            case "shuffle":
                runAsync(() -> doAction(sender, "shuffle", null, "&a🔀 已切換隨機播放"));
                return true;
            case "autoplay":
            case "auto":
                runAsync(() -> doAutoplay(sender));
                return true;
            case "clear":
                runAsync(() -> doAction(sender, "clear", null, "&a🗑 已清空佇列（保留目前歌曲）"));
                return true;
            case "vol":
            case "volume": {
                if (rest.isEmpty()) {
                    msg(sender, "&c用法：/music vol <0-100>");
                    return true;
                }
                final double pct;
                try {
                    pct = Math.max(0, Math.min(100, Double.parseDouble(rest.trim())));
                } catch (NumberFormatException e) {
                    msg(sender, "&c請輸入 0 到 100 的數字");
                    return true;
                }
                runAsync(() -> doAction(sender, "volume", String.valueOf(pct / 100.0),
                        "&a🔊 音量設為 " + (int) pct + "%"));
                return true;
            }
            case "bind":
                if (!(sender instanceof Player)) {
                    msg(sender, "&c只有玩家能綁定 Discord 帳號。");
                    return true;
                }
                final String bindUuid = ((Player) sender).getUniqueId().toString();
                runAsync(() -> doBind(sender, bindUuid));
                return true;
            case "join":
                if (!(sender instanceof Player)) {
                    msg(sender, "&c只有玩家能使用這個指令。");
                    return true;
                }
                final String joinUuid = ((Player) sender).getUniqueId().toString();
                runAsync(() -> doJoin(sender, joinUuid, rest.trim()));
                return true;
            case "np":
            case "now":
                runAsync(() -> doNowPlaying(sender));
                return true;
            case "queue":
            case "q":
                runAsync(() -> doQueue(sender));
                return true;
            default:
                // 沒有對應子指令 → 把整串當搜尋關鍵字，方便 /music 周杰倫 晴天
                runAsync(() -> doAdd(sender, String.join(" ", args)));
                return true;
        }
    }

    @Override
    public List<String> onTabComplete(CommandSender sender, Command command, String alias, String[] args) {
        if (args.length == 1) {
            String p = args[0].toLowerCase(Locale.ROOT);
            List<String> out = new ArrayList<>();
            for (String s : SUBS) {
                if (s.startsWith(p)) out.add(s);
            }
            return out;
        }
        return new ArrayList<>();
    }

    // ---- 動作實作（都在非主執行緒執行）------------------------------------
    private void doAdd(CommandSender sender, String query) {
        try {
            JsonObject body = baseBody("add");
            body.addProperty("value", query);
            String resp = post("/api/action", body);
            JsonObject state = JsonParser.parseString(resp).getAsJsonObject();
            JsonArray tracks = state.getAsJsonArray("tracks");
            String title = (tracks != null && tracks.size() > 0)
                    ? tracks.get(tracks.size() - 1).getAsJsonObject().get("title").getAsString()
                    : query;
            broadcast("&d🎵 &f" + senderName(sender) + " &7點了：&f" + title);
        } catch (Exception e) {
            fail(sender, e);
        }
    }

    private void doBind(CommandSender sender, String uuid) {
        try {
            JsonObject body = new JsonObject();
            body.addProperty("token", "mc:" + uuid);
            String resp = post("/api/bind/start", body);
            String code = JsonParser.parseString(resp).getAsJsonObject().get("code").getAsString();
            msg(sender, "&d綁定代碼：&f&l" + code);
            msg(sender, "&7請到 Discord 輸入 &f/bind " + code + " &7完成綁定（5 分鐘內有效）。");
            msg(sender, "&7綁定後就能用 &f/music join &7讓機器人加入你所在的語音頻道。");
        } catch (Exception e) {
            fail(sender, e);
        }
    }

    private void doJoin(CommandSender sender, String uuid, String pick) {
        try {
            String token = "mc:" + uuid;
            JsonObject st = JsonParser.parseString(
                    getRaw("/api/voice-options?token=" + token)).getAsJsonObject();
            if (!st.get("bound").getAsBoolean()) {
                msg(sender, "&c你還沒綁定 Discord 帳號，請先用 &f/music bind&c。");
                return;
            }
            JsonArray opts = st.getAsJsonArray("options");
            if (opts.size() == 0) {
                msg(sender, "&c找不到你所在的語音頻道。請先在 Discord 加入一個語音頻道再試。");
                return;
            }
            int idx;
            if (opts.size() == 1) {
                idx = 0;
            } else if (pick.isEmpty()) {
                msg(sender, "&e你同時在多個伺服器的語音裡，請選擇：");
                for (int i = 0; i < opts.size(); i++) {
                    JsonObject o = opts.get(i).getAsJsonObject();
                    msg(sender, "&f" + (i + 1) + ". &7" + o.get("guildName").getAsString()
                            + " / 🔊" + o.get("channelName").getAsString());
                }
                msg(sender, "&7用 &f/music join <編號> &7選擇。");
                return;
            } else {
                try {
                    idx = Integer.parseInt(pick) - 1;
                } catch (NumberFormatException e) {
                    msg(sender, "&c請輸入正確的編號。");
                    return;
                }
                if (idx < 0 || idx >= opts.size()) {
                    msg(sender, "&c編號超出範圍。");
                    return;
                }
            }
            JsonObject chosen = opts.get(idx).getAsJsonObject();
            JsonObject body = new JsonObject();
            body.addProperty("token", token);
            body.addProperty("guild", chosen.get("guildId").getAsString());
            JsonObject r = JsonParser.parseString(post("/api/join", body)).getAsJsonObject();
            if (r.get("ok").getAsBoolean()) {
                broadcast("&a✅ 已把音樂機器人加入 &f" + chosen.get("guildName").getAsString()
                        + " / 🔊" + chosen.get("channelName").getAsString()
                        + " &7（由 " + senderName(sender) + "）");
            } else {
                msg(sender, "&c加入失敗：" + r.get("message").getAsString());
            }
        } catch (Exception e) {
            fail(sender, e);
        }
    }

    private void doAutoplay(CommandSender sender) {
        try {
            String resp = post("/api/action", baseBody("autoplay"));
            boolean on = JsonParser.parseString(resp).getAsJsonObject().get("autoplay").getAsBoolean();
            broadcast("&d♾ &f自動播放已" + (on ? "&a開啟 &7（佇列播完會自動接續相關歌曲）" : "&c關閉"));
        } catch (Exception e) {
            fail(sender, e);
        }
    }

    private void doAction(CommandSender sender, String action, String value, String okMsg) {
        try {
            JsonObject body = baseBody(action);
            if (value != null) body.addProperty("value", value);
            post("/api/action", body);
            msg(sender, okMsg);
        } catch (Exception e) {
            fail(sender, e);
        }
    }

    private void doNowPlaying(CommandSender sender) {
        try {
            JsonObject st = getState();
            JsonArray tracks = st.getAsJsonArray("tracks");
            int idx = st.has("index") ? st.get("index").getAsInt() : -1;
            if (tracks == null || idx < 0 || idx >= tracks.size()) {
                msg(sender, "&7目前沒有播放任何歌曲。");
                return;
            }
            JsonObject t = tracks.get(idx).getAsJsonObject();
            int pos = (int) st.get("position").getAsDouble();
            int dur = t.get("duration").getAsInt();
            boolean paused = st.get("paused").getAsBoolean();
            msg(sender, (paused ? "&e⏸ 已暫停　" : "&a▶ 正在播放　") + "&f" + t.get("title").getAsString());
            msg(sender, "&7" + clock(pos) + " / " + clock(dur)
                    + "　音量 " + (int) (st.get("volume").getAsDouble() * 100) + "%");
        } catch (Exception e) {
            fail(sender, e);
        }
    }

    private void doQueue(CommandSender sender) {
        try {
            JsonObject st = getState();
            JsonArray tracks = st.getAsJsonArray("tracks");
            int idx = st.has("index") ? st.get("index").getAsInt() : -1;
            if (tracks == null || tracks.size() == 0) {
                msg(sender, "&7佇列是空的。用 &f/music play <歌> &7加入。");
                return;
            }
            msg(sender, "&d♫ 播放佇列（共 " + tracks.size() + " 首）");
            int shown = 0;
            for (int i = 0; i < tracks.size() && shown < 10; i++, shown++) {
                JsonObject t = tracks.get(i).getAsJsonObject();
                String mark = i == idx ? "&a▶ " : "&7" + (i + 1) + ". ";
                msg(sender, mark + "&f" + t.get("title").getAsString()
                        + " &8(" + clock(t.get("duration").getAsInt()) + ")");
            }
            if (tracks.size() > 10) {
                msg(sender, "&8…還有 " + (tracks.size() - 10) + " 首");
            }
        } catch (Exception e) {
            fail(sender, e);
        }
    }

    // ---- HTTP / 共用 -------------------------------------------------------
    private JsonObject baseBody(String action) throws Exception {
        JsonObject body = new JsonObject();
        body.addProperty("guild", guild());
        body.addProperty("action", action);
        return body;
    }

    /** 取得要控制的 Discord 伺服器 ID（設定優先，否則自動抓第一個使用中的）。 */
    private String guild() throws Exception {
        if (!guildId.isEmpty()) return guildId;
        if (cachedGuild != null) return cachedGuild;
        HttpRequest req = HttpRequest.newBuilder(URI.create(apiBase + "/api/guilds"))
                .timeout(Duration.ofSeconds(10)).GET().build();
        HttpResponse<String> r = http.send(req, HttpResponse.BodyHandlers.ofString());
        JsonArray arr = JsonParser.parseString(r.body()).getAsJsonArray();
        if (arr.size() == 0) {
            throw new IllegalStateException(
                    "沒有使用中的 Discord 伺服器。請先在 Discord 用 /play 讓機器人加入語音頻道。");
        }
        cachedGuild = arr.get(0).getAsJsonObject().get("id").getAsString();
        return cachedGuild;
    }

    private String getRaw(String path) throws Exception {
        HttpRequest req = HttpRequest.newBuilder(URI.create(apiBase + path))
                .timeout(Duration.ofSeconds(10)).GET().build();
        return http.send(req, HttpResponse.BodyHandlers.ofString()).body();
    }

    private JsonObject getState() throws Exception {
        HttpRequest req = HttpRequest.newBuilder(
                URI.create(apiBase + "/api/state?guild=" + guild()))
                .timeout(Duration.ofSeconds(10)).GET().build();
        HttpResponse<String> r = http.send(req, HttpResponse.BodyHandlers.ofString());
        return JsonParser.parseString(r.body()).getAsJsonObject();
    }

    private String post(String path, JsonObject body) throws Exception {
        HttpRequest req = HttpRequest.newBuilder(URI.create(apiBase + path))
                .timeout(Duration.ofSeconds(120))   // 加歌要等 yt-dlp 解析
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(body.toString()))
                .build();
        HttpResponse<String> r = http.send(req, HttpResponse.BodyHandlers.ofString());
        if (r.statusCode() / 100 != 2) {
            throw new IllegalStateException("bot API 回應 " + r.statusCode() + "：" + r.body());
        }
        return r.body();
    }

    // ---- 小工具 ------------------------------------------------------------
    private void runAsync(Runnable r) {
        getServer().getScheduler().runTaskAsynchronously(this, r);
    }

    /** 回主執行緒送訊息給單一對象。 */
    private void msg(CommandSender sender, String m) {
        String out = ChatColor.translateAlternateColorCodes('&', m);
        getServer().getScheduler().runTask(this, () -> sender.sendMessage(out));
    }

    /** 回主執行緒對全伺服器廣播。 */
    private void broadcast(String m) {
        String out = ChatColor.translateAlternateColorCodes('&', m);
        getServer().getScheduler().runTask(this, () -> getServer().broadcastMessage(out));
    }

    private void fail(CommandSender sender, Exception e) {
        msg(sender, "&c音樂指令失敗：&f" + e.getMessage());
        getLogger().warning("音樂指令失敗：" + e);
    }

    private void usage(CommandSender sender) {
        msg(sender, "&d===== HarmonyMusic =====");
        msg(sender, "&f/music play <歌名或連結> &7- 加入並播放");
        msg(sender, "&f/music skip &7- 跳過　&f/music pause &7- 播放/暫停");
        msg(sender, "&f/music np &7- 目前播放　&f/music queue &7- 看佇列");
        msg(sender, "&f/music vol <0-100> &7- 音量　&f/music loop &7- 循環　&f/music shuffle &7- 隨機");
        msg(sender, "&f/music autoplay &7- 自動播放　&f/music clear &7- 清空佇列");
        msg(sender, "&f/music bind &7- 綁定 Discord　&f/music join &7- 讓機器人加入你的語音");
    }

    private String senderName(CommandSender sender) {
        return sender instanceof Player ? sender.getName() : "Console";
    }

    private static String clock(int sec) {
        if (sec <= 0) return "0:00";
        int m = sec / 60, s = sec % 60;
        int h = m / 60;
        m = m % 60;
        return h > 0 ? String.format("%d:%02d:%02d", h, m, s) : String.format("%d:%02d", m, s);
    }
}
