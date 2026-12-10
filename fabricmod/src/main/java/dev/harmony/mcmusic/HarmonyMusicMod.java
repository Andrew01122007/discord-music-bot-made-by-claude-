package dev.harmony.mcmusic;

import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.mojang.brigadier.CommandDispatcher;
import com.mojang.brigadier.arguments.IntegerArgumentType;
import com.mojang.brigadier.arguments.StringArgumentType;
import net.fabricmc.api.ModInitializer;
import net.fabricmc.fabric.api.command.v2.CommandRegistrationCallback;
import net.fabricmc.loader.api.FabricLoader;
import net.minecraft.ChatFormatting;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.commands.Commands;
import net.minecraft.network.chat.Component;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * HarmonyMusic（Fabric 版）— 讓 Minecraft 玩家用 /music 指令控制 Discord 音樂機器人。
 *
 * 和 Bukkit 版功能相同：插件不直接出聲，而是呼叫 bot 的本機 HTTP API
 * （預設 http://127.0.0.1:8080）把歌加進 Discord 語音佇列。
 *
 * 針對 Minecraft 26.1（第一個未混淆版本），使用 Mojang 官方對應名稱。
 */
public class HarmonyMusicMod implements ModInitializer {

    private static final Logger LOGGER = LoggerFactory.getLogger("harmonymusic");

    private final HttpClient http = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(5)).build();
    private final ExecutorService exec = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "HarmonyMusic-HTTP");
        t.setDaemon(true);
        return t;
    });

    private String apiBase = "http://127.0.0.1:8080";
    private String guildId = "";          // 設定指定；留空則自動偵測
    private volatile String cachedGuild;

    @Override
    public void onInitialize() {
        loadConfig();
        LOGGER.info("HarmonyMusic 已啟用，bot API = {}{}", apiBase,
                guildId.isEmpty() ? "（自動選伺服器）" : "（伺服器 " + guildId + "）");
        CommandRegistrationCallback.EVENT.register((dispatcher, registry, environment) -> register(dispatcher));
    }

    // ---- 指令註冊 ----------------------------------------------------------
    private void register(CommandDispatcher<CommandSourceStack> d) {
        d.register(Commands.literal("music")
                .executes(ctx -> {
                    usage(ctx.getSource());
                    return 1;
                })
                .then(Commands.literal("play")
                        .then(Commands.argument("query", StringArgumentType.greedyString())
                                .executes(ctx -> {
                                    CommandSourceStack s = ctx.getSource();
                                    String q = StringArgumentType.getString(ctx, "query");
                                    exec.submit(() -> doAdd(s, q));
                                    return 1;
                                })))
                .then(Commands.literal("skip")
                        .executes(ctx -> run(ctx.getSource(), () -> doAction(ctx.getSource(), "skip", null, "⏭ 已跳過"))))
                .then(Commands.literal("pause")
                        .executes(ctx -> run(ctx.getSource(), () -> doAction(ctx.getSource(), "togglePlay", null, "⏯ 已切換 播放/暫停"))))
                .then(Commands.literal("loop")
                        .executes(ctx -> run(ctx.getSource(), () -> doAction(ctx.getSource(), "loop", null, "🔁 已切換循環模式"))))
                .then(Commands.literal("shuffle")
                        .executes(ctx -> run(ctx.getSource(), () -> doAction(ctx.getSource(), "shuffle", null, "🔀 已切換隨機播放"))))
                .then(Commands.literal("autoplay")
                        .executes(ctx -> run(ctx.getSource(), () -> doAutoplay(ctx.getSource()))))
                .then(Commands.literal("clear")
                        .executes(ctx -> run(ctx.getSource(), () -> doAction(ctx.getSource(), "clear", null, "🗑 已清空佇列（保留目前歌曲）"))))
                .then(Commands.literal("bind")
                        .executes(ctx -> {
                            ServerPlayer pl = ctx.getSource().getPlayer();
                            if (pl == null) {
                                reply(ctx.getSource(), text("只有玩家能綁定 Discord 帳號。", ChatFormatting.RED));
                                return 1;
                            }
                            CommandSourceStack s = ctx.getSource();
                            String uuid = pl.getUUID().toString();
                            exec.submit(() -> doBind(s, uuid));
                            return 1;
                        }))
                .then(Commands.literal("join")
                        .executes(ctx -> joinCmd(ctx.getSource(), null))
                        .then(Commands.argument("number", IntegerArgumentType.integer(1))
                                .executes(ctx -> joinCmd(ctx.getSource(), IntegerArgumentType.getInteger(ctx, "number")))))
                .then(Commands.literal("np")
                        .executes(ctx -> run(ctx.getSource(), () -> doNowPlaying(ctx.getSource()))))
                .then(Commands.literal("queue")
                        .executes(ctx -> run(ctx.getSource(), () -> doQueue(ctx.getSource()))))
                .then(Commands.literal("vol")
                        .then(Commands.argument("percent", IntegerArgumentType.integer(0, 100))
                                .executes(ctx -> {
                                    CommandSourceStack s = ctx.getSource();
                                    int pct = IntegerArgumentType.getInteger(ctx, "percent");
                                    exec.submit(() -> doAction(s, "volume", String.valueOf(pct / 100.0),
                                            "🔊 音量設為 " + pct + "%"));
                                    return 1;
                                }))));
    }

    private int run(CommandSourceStack src, Runnable task) {
        exec.submit(task);
        return 1;
    }

    private int joinCmd(CommandSourceStack src, Integer pick) {
        ServerPlayer pl = src.getPlayer();
        if (pl == null) {
            reply(src, text("只有玩家能使用這個指令。", ChatFormatting.RED));
            return 1;
        }
        String uuid = pl.getUUID().toString();
        exec.submit(() -> doJoin(src, uuid, pick));
        return 1;
    }

    private void doBind(CommandSourceStack src, String uuid) {
        try {
            JsonObject body = new JsonObject();
            body.addProperty("token", "mc:" + uuid);
            String resp = post("/api/bind/start", body);
            String code = JsonParser.parseString(resp).getAsJsonObject().get("code").getAsString();
            reply(src, text("綁定代碼：" + code, ChatFormatting.LIGHT_PURPLE));
            reply(src, text("請到 Discord 輸入 /bind " + code + " 完成綁定（5 分鐘內有效）。", ChatFormatting.GRAY));
            reply(src, text("綁定後用 /music join 讓機器人加入你所在的語音頻道。", ChatFormatting.GRAY));
        } catch (Exception e) {
            fail(src, e);
        }
    }

    private void doJoin(CommandSourceStack src, String uuid, Integer pick) {
        try {
            String token = "mc:" + uuid;
            JsonObject st = JsonParser.parseString(
                    getRaw("/api/voice-options?token=" + token)).getAsJsonObject();
            if (!st.get("bound").getAsBoolean()) {
                reply(src, text("你還沒綁定 Discord 帳號，請先用 /music bind。", ChatFormatting.RED));
                return;
            }
            JsonArray opts = st.getAsJsonArray("options");
            if (opts.size() == 0) {
                reply(src, text("找不到你所在的語音頻道。請先在 Discord 加入一個語音頻道。", ChatFormatting.RED));
                return;
            }
            int idx;
            if (opts.size() == 1) {
                idx = 0;
            } else if (pick == null) {
                reply(src, text("你同時在多個伺服器的語音裡，請選擇：", ChatFormatting.YELLOW));
                for (int i = 0; i < opts.size(); i++) {
                    JsonObject o = opts.get(i).getAsJsonObject();
                    reply(src, text((i + 1) + ". " + o.get("guildName").getAsString()
                            + " / 🔊" + o.get("channelName").getAsString(), ChatFormatting.WHITE));
                }
                reply(src, text("用 /music join <編號> 選擇。", ChatFormatting.GRAY));
                return;
            } else {
                idx = pick - 1;
                if (idx < 0 || idx >= opts.size()) {
                    reply(src, text("編號超出範圍。", ChatFormatting.RED));
                    return;
                }
            }
            JsonObject chosen = opts.get(idx).getAsJsonObject();
            JsonObject body = new JsonObject();
            body.addProperty("token", token);
            body.addProperty("guild", chosen.get("guildId").getAsString());
            JsonObject r = JsonParser.parseString(post("/api/join", body)).getAsJsonObject();
            if (r.get("ok").getAsBoolean()) {
                broadcast(src, text("✅ 已把音樂機器人加入 " + chosen.get("guildName").getAsString()
                        + " / 🔊" + chosen.get("channelName").getAsString(), ChatFormatting.GREEN));
            } else {
                reply(src, text("加入失敗：" + r.get("message").getAsString(), ChatFormatting.RED));
            }
        } catch (Exception e) {
            fail(src, e);
        }
    }

    // ---- 動作實作（在 HTTP 執行緒）----------------------------------------
    private void doAdd(CommandSourceStack src, String query) {
        try {
            JsonObject body = baseBody("add");
            body.addProperty("value", query);
            String resp = post("/api/action", body);
            JsonArray tracks = JsonParser.parseString(resp).getAsJsonObject().getAsJsonArray("tracks");
            String title = (tracks != null && tracks.size() > 0)
                    ? tracks.get(tracks.size() - 1).getAsJsonObject().get("title").getAsString() : query;
            broadcast(src, text("🎵 ", ChatFormatting.LIGHT_PURPLE)
                    .append(text(senderName(src) + " ", ChatFormatting.WHITE))
                    .append(text("點了：", ChatFormatting.GRAY))
                    .append(text(title, ChatFormatting.WHITE)));
        } catch (Exception e) {
            fail(src, e);
        }
    }

    private void doAutoplay(CommandSourceStack src) {
        try {
            String resp = post("/api/action", baseBody("autoplay"));
            boolean on = JsonParser.parseString(resp).getAsJsonObject().get("autoplay").getAsBoolean();
            broadcast(src, text("♾ 自動播放已", ChatFormatting.LIGHT_PURPLE)
                    .append(on ? text("開啟（佇列播完會自動接續相關歌曲）", ChatFormatting.GREEN)
                            : text("關閉", ChatFormatting.RED)));
        } catch (Exception e) {
            fail(src, e);
        }
    }

    private void doAction(CommandSourceStack src, String action, String value, String okMsg) {
        try {
            JsonObject body = baseBody(action);
            if (value != null) body.addProperty("value", value);
            post("/api/action", body);
            reply(src, text(okMsg, ChatFormatting.GREEN));
        } catch (Exception e) {
            fail(src, e);
        }
    }

    private void doNowPlaying(CommandSourceStack src) {
        try {
            JsonObject st = getState();
            JsonArray tracks = st.getAsJsonArray("tracks");
            int idx = st.has("index") ? st.get("index").getAsInt() : -1;
            if (tracks == null || idx < 0 || idx >= tracks.size()) {
                reply(src, text("目前沒有播放任何歌曲。", ChatFormatting.GRAY));
                return;
            }
            JsonObject t = tracks.get(idx).getAsJsonObject();
            int pos = (int) st.get("position").getAsDouble();
            int dur = t.get("duration").getAsInt();
            boolean paused = st.get("paused").getAsBoolean();
            reply(src, text(paused ? "⏸ 已暫停　" : "▶ 正在播放　", paused ? ChatFormatting.YELLOW : ChatFormatting.GREEN)
                    .append(text(t.get("title").getAsString(), ChatFormatting.WHITE)));
            reply(src, text(clock(pos) + " / " + clock(dur)
                    + "　音量 " + (int) (st.get("volume").getAsDouble() * 100) + "%", ChatFormatting.GRAY));
        } catch (Exception e) {
            fail(src, e);
        }
    }

    private void doQueue(CommandSourceStack src) {
        try {
            JsonObject st = getState();
            JsonArray tracks = st.getAsJsonArray("tracks");
            int idx = st.has("index") ? st.get("index").getAsInt() : -1;
            if (tracks == null || tracks.size() == 0) {
                reply(src, text("佇列是空的。用 /music play <歌> 加入。", ChatFormatting.GRAY));
                return;
            }
            reply(src, text("♫ 播放佇列（共 " + tracks.size() + " 首）", ChatFormatting.LIGHT_PURPLE));
            for (int i = 0; i < tracks.size() && i < 10; i++) {
                JsonObject t = tracks.get(i).getAsJsonObject();
                boolean cur = i == idx;
                reply(src, text((cur ? "▶ " : (i + 1) + ". "), cur ? ChatFormatting.GREEN : ChatFormatting.GRAY)
                        .append(text(t.get("title").getAsString() + " (" + clock(t.get("duration").getAsInt()) + ")",
                                ChatFormatting.WHITE)));
            }
            if (tracks.size() > 10) {
                reply(src, text("…還有 " + (tracks.size() - 10) + " 首", ChatFormatting.DARK_GRAY));
            }
        } catch (Exception e) {
            fail(src, e);
        }
    }

    // ---- HTTP / 共用 -------------------------------------------------------
    private JsonObject baseBody(String action) throws Exception {
        JsonObject body = new JsonObject();
        body.addProperty("guild", guild());
        body.addProperty("action", action);
        return body;
    }

    private String guild() throws Exception {
        if (!guildId.isEmpty()) return guildId;
        if (cachedGuild != null) return cachedGuild;
        HttpRequest req = HttpRequest.newBuilder(URI.create(apiBase + "/api/guilds"))
                .timeout(Duration.ofSeconds(10)).GET().build();
        HttpResponse<String> r = http.send(req, HttpResponse.BodyHandlers.ofString());
        JsonArray arr = JsonParser.parseString(r.body()).getAsJsonArray();
        if (arr.size() == 0) {
            throw new IllegalStateException("沒有使用中的 Discord 伺服器。請先在 Discord 用 /play 讓機器人加入語音頻道。");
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
        HttpRequest req = HttpRequest.newBuilder(URI.create(apiBase + "/api/state?guild=" + guild()))
                .timeout(Duration.ofSeconds(10)).GET().build();
        HttpResponse<String> r = http.send(req, HttpResponse.BodyHandlers.ofString());
        return JsonParser.parseString(r.body()).getAsJsonObject();
    }

    private String post(String path, JsonObject body) throws Exception {
        HttpRequest req = HttpRequest.newBuilder(URI.create(apiBase + path))
                .timeout(Duration.ofSeconds(120))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(body.toString()))
                .build();
        HttpResponse<String> r = http.send(req, HttpResponse.BodyHandlers.ofString());
        if (r.statusCode() / 100 != 2) {
            throw new IllegalStateException("bot API 回應 " + r.statusCode() + "：" + r.body());
        }
        return r.body();
    }

    // ---- 設定 --------------------------------------------------------------
    private void loadConfig() {
        Path p = FabricLoader.getInstance().getConfigDir().resolve("harmonymusic.json");
        try {
            if (Files.exists(p)) {
                JsonObject o = JsonParser.parseString(Files.readString(p)).getAsJsonObject();
                if (o.has("api-base")) apiBase = o.get("api-base").getAsString();
                if (o.has("guild-id")) guildId = o.get("guild-id").getAsString().trim();
            } else {
                JsonObject o = new JsonObject();
                o.addProperty("api-base", apiBase);
                o.addProperty("guild-id", "");
                Files.writeString(p, new GsonBuilder().setPrettyPrinting().create().toJson(o));
            }
        } catch (Exception e) {
            LOGGER.warn("讀取設定失敗，使用預設值：{}", e.toString());
        }
        apiBase = apiBase.replaceAll("/+$", "");
    }

    // ---- 小工具 ------------------------------------------------------------
    private static net.minecraft.network.chat.MutableComponent text(String s, ChatFormatting color) {
        return Component.literal(s).withStyle(color);
    }

    private void reply(CommandSourceStack src, Component msg) {
        src.getServer().execute(() -> src.sendSuccess(() -> msg, false));
    }

    private void broadcast(CommandSourceStack src, Component msg) {
        MinecraftServer server = src.getServer();
        server.execute(() -> server.getPlayerList().broadcastSystemMessage(msg, false));
    }

    private void fail(CommandSourceStack src, Exception e) {
        src.getServer().execute(() -> src.sendFailure(text("音樂指令失敗：" + e.getMessage(), ChatFormatting.RED)));
        LOGGER.warn("音樂指令失敗：{}", e.toString());
    }

    private void usage(CommandSourceStack src) {
        reply(src, text("===== HarmonyMusic =====", ChatFormatting.LIGHT_PURPLE));
        reply(src, text("/music play <歌名或連結>  加入並播放", ChatFormatting.WHITE));
        reply(src, text("/music skip · pause · np · queue", ChatFormatting.GRAY));
        reply(src, text("/music vol <0-100> · loop · shuffle · autoplay · clear", ChatFormatting.GRAY));
        reply(src, text("/music bind  綁定 Discord　/music join  讓機器人加入你的語音", ChatFormatting.GRAY));
    }

    private static String senderName(CommandSourceStack src) {
        try {
            return src.getTextName();
        } catch (Throwable t) {
            return "Console";
        }
    }

    private static String clock(int sec) {
        if (sec <= 0) return "0:00";
        int m = sec / 60, s = sec % 60, h = m / 60;
        m = m % 60;
        return h > 0 ? String.format("%d:%02d:%02d", h, m, s) : String.format("%d:%02d", m, s);
    }
}
