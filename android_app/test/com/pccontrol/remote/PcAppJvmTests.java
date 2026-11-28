package com.pccontrol.remote;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.Executors;

/**
 * JVM tests of the native app's non-UI logic: JSON, i18n, connection model (URLs, deep links,
 * routing, tokens, Wake-on-LAN), HTTP client against a real local HTTP server, icon data.
 * Run by tests/test_android_app_jvm.py. Prints APP_TESTS_PASSED=n FAILED=m.
 */
public class PcAppJvmTests {
    static int passed = 0;
    static final List<String> failures = new ArrayList<>();

    static void check(boolean ok, String name) {
        if (ok) passed++;
        else failures.add(name);
    }

    static void eq(Object want, Object got, String name) {
        if (want == null ? got == null : want.equals(got)) passed++;
        else failures.add(name + "\n     want: " + want + "\n     got:  " + got);
    }

    // ------------------------------------------------------------------ JSON
    static void testJson() {
        Object v = PcJson.parse("{\"a\":1,\"b\":[true,false,null,2.5,-3e2],\"c\":{\"d\":\"x\\\"y\\u0416\\n\"},\"e\":\"\"}");
        PcJson.O o = new PcJson.O(castMap(v));
        eq(1, o.integer("a", 0), "json int");
        eq(Long.valueOf(1), o.raw("a"), "json long type");
        eq(5, o.list("b").size(), "json array size");
        eq(-300.0, ((Number) o.list("b").get(4)).doubleValue(), "json exponent");
        eq("x\"yЖ\n", o.obj("c").str("d"), "json escapes + unicode");
        check(!o.has("missing") && o.str("missing", "dflt").equals("dflt"), "json missing default");
        eq("", o.obj("a").str("zz"), "json obj() on number -> empty");
        eq(0, o.objs("a").size(), "json objs() on number -> empty");
        eq(7, new PcJson.O(PcJson.map("n", "7")).integer("n", 0), "json numeric string");
        check(new PcJson.O(PcJson.map("b", 1L)).bool("b", false), "json bool from number");
        String s = PcJson.stringify(PcJson.map("k", "v\u0001\"", "n", 2.0, "f", 2.5, "l", Arrays.asList(1, "a", null), "t", true));
        eq("{\"k\":\"v\\u0001\\\"\",\"n\":2,\"f\":2.5,\"l\":[1,\"a\",null],\"t\":true}", s, "json stringify");
        eq(s, PcJson.stringify(PcJson.parse(s)), "json round trip");
        eq(0, PcJson.parseObj("<html>").map.size(), "json garbage -> empty object");
        eq(0, PcJson.parseObj("[1,2]").map.size(), "json array -> empty object");
        boolean threw = false;
        try { PcJson.parse("{\"a\":1,}"); } catch (IllegalArgumentException e) { threw = true; }
        check(threw, "json trailing comma rejected");
        threw = false;
        try { PcJson.parse("{\"a\":1} x"); } catch (IllegalArgumentException e) { threw = true; }
        check(threw, "json trailing data rejected");
        eq(2, PcJson.objsOf(PcJson.parse("[{\"a\":1},2,{\"b\":2}]")).size(), "json objsOf skips non-objects");
        eq(12345678901234L, new PcJson.O(castMap(PcJson.parse("{\"x\":12345678901234}"))).lng("x", 0), "json big long");
    }

    @SuppressWarnings("unchecked")
    static Map<String, Object> castMap(Object o) {
        return (Map<String, Object>) o;
    }

    // ------------------------------------------------------------------ i18n
    static void testI18n() {
        PcI18n ru = new PcI18n("ru"), uk = new PcI18n("uk"), en = new PcI18n("en");
        eq("Звук ПК", ru.t("btn_pc_audio"), "i18n ru");
        eq("PC Audio", en.t("btn_pc_audio"), "i18n en");
        check(!uk.t("btn_pc_audio").equals("btn_pc_audio") && !uk.t("btn_pc_audio").isEmpty(), "i18n uk present");
        eq("Включение: Song...", ru.t("msg_play_track", "title", "Song"), "i18n placeholder");
        eq("Дом (1.2.3.4) ↔ Интернет (5.6.7.8)", ru.t("server_mode_auto_sub", "lan", "1.2.3.4", "vpn", "5.6.7.8"), "i18n two placeholders");
        eq("no_such_key_xyz", en.t("no_such_key_xyz"), "i18n unknown key -> key");
        eq("en", new PcI18n("de").lang(), "i18n unknown lang -> en (QA T-3)");
        eq("en", PcI18n.resolve("en", new Locale("uk")), "i18n saved wins");
        eq("uk", PcI18n.resolve(null, new Locale("uk", "UA")), "i18n device uk");
        eq("en", PcI18n.resolve("", Locale.US), "i18n device en");
        eq("en", PcI18n.resolve("xx", Locale.GERMANY), "i18n other -> en (QA T-3)");
        // every key of the web dictionary exists in all three languages
        int missing = 0;
        for (int i = 0; i < PcStrings.RU.length; i += 2) {
            if (!PcI18n.has("uk", PcStrings.RU[i]) || !PcI18n.has("en", PcStrings.RU[i])) missing++;
        }
        eq(0, missing, "i18n keys present in uk/en");
        check(PcStrings.RU.length > 600, "i18n dictionary size");
        // keys used by the native screens
        String[] used = {"brand_title", "brand_sub", "status_checking", "status_offline", "offline_title", "offline_retry",
                "offline_btn", "media_empty_title", "media_empty_sub", "mode_normal", "mode_repeat", "mode_shuffle",
                "msg_screenshot_gallery", "msg_screenshot_gallery_err", "media_queue_btn", "tab_queue", "tab_history", "queue_empty", "history_empty", "history_listened_suffix",
                "badge_now", "card_audio_streaming", "btn_pc_audio", "btn_pc_audio_on", "btn_mic", "btn_mic_on",
                "btn_bg_mode_off", "btn_bg_mode_on", "btn_pc_control", "btn_screen_share", "btn_start_screen",
                "btn_stop_screen", "screen_prelaunch_title", "screen_lbl_monitor", "screen_mon_1", "screen_mon_2",
                "screen_mon_all", "screen_lbl_resolution", "screen_res_source", "screen_lbl_fps", "screen_lbl_bitrate",
                "screen_qual_auto", "btn_app_mixer", "app_mixer_empty", "btn_mute_on", "btn_mute_off",
                "card_input_system", "btn_kb_lang", "btn_screenshot", "btn_processes", "btn_presets", "btn_terminate",
                "proc_search_ph", "proc_not_found", "proc_empty", "card_power", "btn_wol", "btn_sleep", "btn_lock",
                "btn_reboot", "btn_shutdown", "timer_placeholder", "btn_timer_start", "btn_timer_cancel",
                "timer_countdown_prefix", "settings_title", "tab_settings_lang", "tab_settings_server",
                "tab_settings_about", "login_title", "login_subtitle", "login_pwd_placeholder", "login_remember",
                "login_btn", "login_server_lbl", "login_conn_settings", "msg_no_server", "msg_retrying",
                "msg_pair_ok", "msg_pair_fail", "btn_ok", "lang_ua_sub", "presets_modal_title", "preset_btn_add",
                "preset_btn_save", "preset_btn_discard", "preset_btn_cancel", "msg_wol_sent", "msg_confirm_kill",
                "msg_timeout", "msg_audio_reconnecting", "about_desc", "server_stop_desc"};
        int absent = 0;
        StringBuilder which = new StringBuilder();
        for (String k : used) {
            for (String l : PcI18n.LANGS) {
                if (!PcI18n.has(l, k)) { absent++; which.append(l).append(':').append(k).append(' '); }
            }
        }
        eq(0, absent, "i18n keys used by native UI " + which);
    }

    // ------------------------------------------------------------------ connection model
    static void testConnUrls() {
        eq("http://192.168.0.5:5000", PcConn.normalizeHostUrl(" 192.168.0.5 "), "normalize bare ip");
        eq("http://192.168.0.5:8080", PcConn.normalizeHostUrl("192.168.0.5:8080/"), "normalize keeps port");
        eq("https://pc.example.com:5000", PcConn.normalizeHostUrl("https://pc.example.com//"), "normalize https");
        eq("HTTP://host:1", PcConn.normalizeHostUrl("HTTP://host:1"), "normalize upper scheme");
        eq("", PcConn.normalizeHostUrl("   "), "normalize empty");
        eq("100.64.0.1", PcConn.hostOnly("http://100.64.0.1:5000"), "hostOnly");
        eq("a%20b%2B%D0%B6!~*'()-_.", PcConn.encodeURIComponent("a b+ж!~*'()-_."), "encodeURIComponent");
        eq("abc123", PcConn.encodeURIComponent("abc123"), "encodeURIComponent plain");
        Map<String, String> q = PcConn.parseQuery("lan=http%3A%2F%2F192.168.0.5%3A5000&token=p%40ss+w&ticket=T1&empty=&x");
        eq("http://192.168.0.5:5000", q.get("lan"), "parseQuery decode");
        eq("p@ss w", q.get("token"), "parseQuery plus");
        eq("", q.get("x"), "parseQuery bare key");
        check(PcConn.requestId().matches("req_[0-9a-f]{32}"), "requestId format");
        check(!PcConn.requestId().equals(PcConn.requestId()), "requestId unique");
    }

    static void testConnModel() {
        PcConn.MapStore st = new PcConn.MapStore();
        Map<String, String> defs = new LinkedHashMap<>();
        defs.put("lan", "http://192.168.0.10:5000");
        defs.put("token", "embedded");
        defs.put("mac", "AA-BB-CC-DD-EE-FF");
        PcConn c = new PcConn(st, defs);
        eq("auto", c.mode(), "default mode");
        eq("http://192.168.0.10:5000", c.lanHost(), "default lan from build");
        eq("http://192.168.0.10:5000", c.apiBase(), "auto base = lan when nothing active");
        eq("embedded", c.token(), "embedded token");
        c.setToken("session", false);
        eq("session", c.token(), "session token wins");
        check(st.get(PcConn.K_TOKEN) == null, "not remembered");
        c.setToken("saved", true);
        eq("saved", st.get(PcConn.K_TOKEN), "remembered token stored");
        c.dropToken();
        eq("embedded", c.token(), "after 401 falls back to embedded");
        // Second 401 while already on embedded token must clear it instead of looping forever
        c.dropToken();
        eq("", c.token(), "401 on embedded token suppresses fallback");
        // Explicit logout clears embedded fallback until user logs back in
        c.setToken("fresh", true);
        eq("fresh", c.token(), "fresh login restores token");
        c.setToken("", false);
        eq("", c.token(), "explicit logout suppresses embedded fallback");

        Map<String, String> q = new LinkedHashMap<>();
        q.put("lan", "http://192.168.1.7:5000/");
        q.put("vpn", "http://100.64.0.9:5000");
        q.put("token", "qrtok");
        q.put("mac", "11:22:33:44:55:66");
        q.put("relay", "http://100.64.0.2:5050/");
        q.put("ticket", "TICK");
        eq("TICK", c.applyConnectParams(q), "deep link returns ticket");
        eq("http://192.168.1.7:5000", c.lanHost(), "deep link lan");
        eq("http://192.168.1.7:5000", c.activeServer(), "deep link sets active");
        eq("qrtok", c.token(), "deep link token");
        eq("http://100.64.0.2:5050", c.relay(), "deep link relay");
        eq("11:22:33:44:55:66", c.mac(), "deep link mac");

        st.put(PcConn.K_CUSTOM, "http://10.0.0.1:5000/");
        List<PcConn.Candidate> cand = c.candidates();
        eq("[label_custom_ip=http://10.0.0.1:5000, label_home=http://192.168.1.7:5000, Tailscale=http://100.64.0.9:5000]",
                cand.toString(), "auto candidates order");
        c.setMode("vpn");
        eq("http://100.64.0.9:5000", c.apiBase(), "vpn base");
        eq("[Tailscale=http://100.64.0.9:5000]", c.candidates().toString(), "vpn candidates");
        c.setMode("custom");
        eq("http://10.0.0.1:5000", c.apiBase(), "custom base");
        c.setMode("lan");
        eq("http://192.168.1.7:5000", c.apiBase(), "lan base");
        c.setMode("bogus");
        eq("auto", c.mode(), "unknown mode -> auto");
        c.setActiveServer("http://100.64.0.9:5000");
        eq("http://100.64.0.9:5000", c.apiBase(), "auto base = probe winner");
        st.put(PcConn.K_CUSTOM, "http://192.168.1.7:5000");
        eq(2, c.candidates().size(), "duplicate candidates removed");
    }

    static void testWolAndFormat() {
        eq(Arrays.asList("255.255.255.255", "192.168.1.7", "192.168.1.255"), PcConn.wolTargets("http://192.168.1.7:5000"), "wol targets");
        eq(Arrays.asList("255.255.255.255", "192.168.0.255", "192.168.1.255"), PcConn.wolTargets("pc.local"), "wol targets fallback");
        eq(Arrays.asList("203.0.113.5", "9"), Arrays.asList(PcConn.parseDirectWolRelay("udp://203.0.113.5")), "direct udp wol default port");
        eq(Arrays.asList("home.example.com", "40009"), Arrays.asList(PcConn.parseDirectWolRelay("wol://home.example.com:40009")), "direct wol custom port");
        check(PcConn.parseDirectWolRelay("http://100.64.0.2:5050") == null, "http relay not direct udp");
        check(PcConn.parseDirectWolRelay("udp://bad:99999") == null, "invalid direct udp port rejected");
        byte[] p = PcConn.magicPacket("aa-bb-cc-dd-ee-ff");
        check(p != null && p.length == 102 && p[0] == (byte) 0xFF && p[5] == (byte) 0xFF && p[6] == (byte) 0xAA
                && p[101] == (byte) 0xFF && p[96] == (byte) 0xAA, "magic packet layout");
        check(PcConn.magicPacket("AA:BB") == null && PcConn.magicPacket(null) == null, "bad mac rejected");
        check(PcConn.isIpv4("10.0.0.255") && !PcConn.isIpv4("10.0.0.256") && !PcConn.isIpv4("host"), "isIpv4");
        eq("0:00", PcConn.fmtTime(0), "fmtTime 0");
        eq("3:05", PcConn.fmtTime(185.9), "fmtTime");
        eq("61:01", PcConn.fmtTime(3661), "fmtTime hour");
        eq("0:00", PcConn.fmtTime(Double.NaN), "fmtTime NaN");
        eq("2:07", PcConn.fmtCountdown(127), "countdown");
        eq("", PcConn.fmtClock(0), "fmtClock empty");
        check(PcConn.fmtClock(1700000000).matches("\\d\\d:\\d\\d"), "fmtClock format");

        List<PcJson.O> procs = new ArrayList<>();
        procs.add(new PcJson.O(PcJson.map("name", "chrome.exe", "pid", 100L)));
        procs.add(new PcJson.O(PcJson.map("name", "Steam_Web-Helper.exe", "pid", 2345L)));
        procs.add(new PcJson.O(PcJson.map("name", "explorer.exe", "pid", 77L)));
        eq(3, PcConn.filterProcesses(procs, "").size(), "proc filter empty");
        eq(1, PcConn.filterProcesses(procs, "CHROME").size(), "proc filter case");
        eq(1, PcConn.filterProcesses(procs, "234").size(), "proc filter pid");
        eq(1, PcConn.filterProcesses(procs, "steamweb").size(), "proc filter normalized");
        eq(0, PcConn.filterProcesses(procs, "zzz").size(), "proc filter none");

        eq("Discord", PcConn.appStepName("", "C:\\Users\\me\\Desktop\\Discord.lnk"), "app step name from path");
        eq("Game", PcConn.appStepName(" Game ", "C:/x.exe"), "app step explicit name");
        eq("https://youtube.com", PcConn.normalizeStepUrl("youtube.com"), "url step normalize");
        eq("http://x.y", PcConn.normalizeStepUrl("http://x.y"), "url step keeps scheme");
        eq("youtube.com", PcConn.urlStepName("", "https://www.youtube.com/watch?v=1"), "url step name");
        eq(1, PcConn.clampDelay("0"), "delay min");
        eq(300, PcConn.clampDelay("999"), "delay max");
        eq(3, PcConn.clampDelay("abc"), "delay default");
    }

    // ------------------------------------------------------------------ HTTP
    static void testHttp() throws Exception {
        HttpServer srv = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        srv.setExecutor(Executors.newCachedThreadPool());
        final String token = "pa ss+ж";
        srv.createContext("/status", ex -> reply(ex, 200, "{\"status\":\"online\",\"hostname\":\"TESTPC\"}"));
        srv.createContext("/volume", ex -> {
            String hdr = ex.getRequestHeaders().getFirst("X-Auth-Token");
            if (!PcConn.encodeURIComponent(token).equals(hdr)) { reply(ex, 401, "{\"message\":\"bad\"}"); return; }
            reply(ex, 200, "{\"percent\":42,\"muted\":false}");
        });
        srv.createContext("/echo", ex -> {
            byte[] in = PcHttp.readAll(ex.getRequestBody(), 1 << 20);
            String rid = ex.getRequestHeaders().getFirst("X-Request-Id");
            String ct = ex.getRequestHeaders().getFirst("Content-Type");
            reply(ex, 200, PcJson.stringify(PcJson.map("body", new String(in, StandardCharsets.UTF_8),
                    "rid", rid == null ? "" : rid, "ct", ct == null ? "" : ct, "method", ex.getRequestMethod())));
        });
        srv.createContext("/slow", ex -> {
            try { Thread.sleep(1500); } catch (InterruptedException ignored) {}
            reply(ex, 200, "{}");
        });
        srv.createContext("/list", ex -> reply(ex, 200, "[{\"pid\":1,\"name\":\"a\"},{\"pid\":2,\"name\":\"b\"}]"));
        srv.start();
        String base = "http://127.0.0.1:" + srv.getAddress().getPort();
        try {
            PcHttp.Resp r = PcHttp.get(base + "/", "/volume", token, 3000);
            check(r.ok(), "http GET with encoded token: " + r.code + " " + r.error);
            eq(42, r.json().integer("percent", -1), "http json body");
            PcHttp.Resp bad = PcHttp.get(base, "/volume", "wrong", 3000);
            check(bad.unauthorized() && "bad".equals(bad.message()), "http 401 detected with message");
            PcHttp.Resp post = PcHttp.request(base, "POST", "echo", token, PcJson.map("action", "seek", "position", 12.5),
                    3000, 3000, null);
            PcJson.O e = post.json();
            eq("{\"action\":\"seek\",\"position\":12.5}", e.str("body"), "http POST json body");
            check(e.str("rid").matches("req_[0-9a-f]{32}"), "http POST X-Request-Id");
            eq("application/json", e.str("ct"), "http POST content type");
            PcHttp.Resp empty = PcHttp.request(base, "POST", "/echo", token, null, 3000, 3000, null);
            check(empty.ok() && empty.json().str("body").isEmpty() && "POST".equals(empty.json().str("method")), "http POST without body");
            PcHttp.Resp slow = PcHttp.request(base, "GET", "/slow", token, null, 1000, 400, null);
            check(!slow.ok() && slow.timedOut(), "http read timeout reported");
            eq(2, PcHttp.get(base, "/list", token, 3000).jsonArray().size(), "http top-level array");
            PcHttp.Resp none = PcHttp.get("", "/status", token, 1000);
            check(!none.ok() && none.error != null, "http no server address -> error");

            int dead = freePort();
            List<PcConn.Candidate> cands = new ArrayList<>();
            cands.add(new PcConn.Candidate("http://127.0.0.1:" + dead, "label_custom_ip"));
            cands.add(new PcConn.Candidate(base, "label_home"));
            long t0 = System.currentTimeMillis();
            PcHttp.ProbeResult w = PcHttp.probe(cands, token, 2500);
            check(w != null && w.candidate.url.equals(base) && "TESTPC".equals(w.status.str("hostname")), "probe picks the live server");
            check(System.currentTimeMillis() - t0 < 2500, "probe returns on first success");
            List<PcConn.Candidate> deadOnly = new ArrayList<>();
            deadOnly.add(new PcConn.Candidate("http://127.0.0.1:" + dead, "x"));
            check(PcHttp.probe(deadOnly, token, 800) == null, "probe all dead -> null");
            check(PcHttp.probe(new ArrayList<PcConn.Candidate>(), token, 800) == null, "probe empty -> null");
        } finally {
            srv.stop(0);
        }
    }

    static void reply(HttpExchange ex, int code, String body) throws java.io.IOException {
        byte[] b = body.getBytes(StandardCharsets.UTF_8);
        ex.getResponseHeaders().set("Content-Type", "application/json");
        ex.sendResponseHeaders(code, b.length);
        try (OutputStream os = ex.getResponseBody()) {
            os.write(b);
        }
    }

    static int freePort() throws java.io.IOException {
        try (ServerSocket s = new ServerSocket(0)) {
            return s.getLocalPort();
        }
    }

    // ------------------------------------------------------------------ icons
    static void testIcons() {
        int ok = 0;
        for (String[] icon : PcAppIcons.all()) {
            check("F".equals(icon[0]) || "S".equals(icon[0]), "icon style marker");
            final float[] b = {Float.MAX_VALUE, Float.MAX_VALUE, -Float.MAX_VALUE, -Float.MAX_VALUE};
            PcSvgPath.Sink sink = new PcSvgPath.Sink() {
                void p(float x, float y) {
                    b[0] = Math.min(b[0], x); b[1] = Math.min(b[1], y);
                    b[2] = Math.max(b[2], x); b[3] = Math.max(b[3], y);
                }
                @Override public void moveTo(float x, float y) { p(x, y); }
                @Override public void lineTo(float x, float y) { p(x, y); }
                @Override public void cubicTo(float x1, float y1, float x2, float y2, float x, float y) { p(x, y); }
                @Override public void close() {}
            };
            try {
                for (int i = 1; i < icon.length; i++) PcSvgPath.parse(icon[i], sink);
            } catch (RuntimeException e) {
                failures.add("icon parse failed: " + e + " " + icon[1]);
                continue;
            }
            if (b[0] >= -0.5f && b[1] >= -0.5f && b[2] <= 24.5f && b[3] <= 24.5f) ok++;
            else failures.add("icon out of viewBox: " + icon[1] + " " + Arrays.toString(b));
        }
        eq(PcAppIcons.all().length, ok, "all app icons parse and fit 24x24");
        check(PcAppIcons.preset("GAME") == PcAppIcons.P_GAME && PcAppIcons.preset("??") == PcAppIcons.P_BOLT, "preset icon lookup");
        check(PcAppIcons.isPresetKey("rocket") && !PcAppIcons.isPresetKey("x"), "preset key check");
    }

    // ------------------------------------------------------------------ player layout math
    /** Проверка строки управления плеером на отсутствие наложений (px при плотности d). */
    static void checkTransport(int widthDp, int pillDp, float d, String name) {
        int px40 = Math.round(40 * d), px56 = Math.round(56 * d);
        int pill = Math.round(pillDp * d), pillIcon = Math.round(40 * d);
        int w = Math.round(widthDp * d), side = Math.round(4 * d);
        int[] r = PcLayoutMath.transport(w, px40, px40, px56, pill, pillIcon,
                Math.round(14 * d), Math.round(8 * d), side);
        int gap = r[PcLayoutMath.T_GAP], left = r[PcLayoutMath.T_CENTER_LEFT];
        int pw = r[PcLayoutMath.T_PILL_W], cw = r[PcLayoutMath.T_CENTER_W];
        eq(2 * px40 + px56 + 2 * gap, cw, name + ": center width");
        check(gap >= Math.round(8 * d) && gap <= Math.round(14 * d), name + ": gap in [8,14] dp, got " + gap / d);
        check(left >= px40 + side, name + ": prev clear of mode btn");
        check(left + cw + side <= w - pw, name + ": next clear of queue pill (" + (left + cw) + " vs " + (w - pw) + ")");
    }

    static void testLayoutMath() {
        float[] dens = {2f, 2.625f, 2.75f, 3f, 3.5f};
        // ширины внутренности карточки плеера: экран 360 dp → 360-28-32 = 300; телефон из
        // скриншота ≈318; колонка max 420 → 388; плюс узкий 280
        int[] widths = {280, 300, 318, 340, 388};
        // пилюля «Очередь»/«Черга»/«Queue» ≈ 80–100 dp; 130/170 — с запасом на крупный шрифт
        int[] pills = {80, 98, 130, 170};
        for (float d : dens) for (int w : widths) for (int p : pills) checkTransport(w, p, d, "transport " + w + "dp pill " + p + " @" + d);
        // 388 dp (колонка 420): центр строго по центру, промежутки 14 dp, пилюля с текстом
        int[] r = PcLayoutMath.transport(388, 40, 40, 56, 98, 40, 14, 8, 4);
        eq(14, r[PcLayoutMath.T_GAP], "transport 388: full gap");
        eq((388 - 164) / 2, r[PcLayoutMath.T_CENTER_LEFT], "transport 388: centered");
        eq(0, r[PcLayoutMath.T_ICON_ONLY], "transport 388: pill keeps label");
        // 300 dp (экран 360): пилюля 98 dp с текстом, центр сдвинут влево, без наложения
        r = PcLayoutMath.transport(300, 40, 40, 56, 98, 40, 14, 8, 4);
        eq(0, r[PcLayoutMath.T_ICON_ONLY], "transport 300: pill keeps label");
        check(r[PcLayoutMath.T_CENTER_LEFT] < (300 - r[PcLayoutMath.T_CENTER_W]) / 2 + 1, "transport 300: center shifted left");
        // 318 dp — телефон пользователя (Redmi Note 14 Pro): раньше пилюля 91 dp наезжала на «Вперёд»
        r = PcLayoutMath.transport(318, 40, 40, 56, 91, 40, 14, 8, 4);
        check(r[PcLayoutMath.T_CENTER_LEFT] + r[PcLayoutMath.T_CENTER_W] + 4 <= 318 - 91, "transport 318: no overlap");
        // очень широкая подпись → только значок
        r = PcLayoutMath.transport(300, 40, 40, 56, 200, 40, 14, 8, 4);
        eq(1, r[PcLayoutMath.T_ICON_ONLY], "transport: too long label -> icon only");

        // шапка очереди: вкладки «Далее в очереди | История» ≈ 218 dp, кнопки 60 dp, зазор 8
        check(!PcLayoutMath.queueCountInline(300, 218, 99, 60, 8), "queue head 300: count goes below tabs");
        check(!PcLayoutMath.queueCountInline(318, 218, 99, 60, 8), "queue head 318: count goes below tabs");
        check(PcLayoutMath.queueCountInline(388, 218, 99, 60, 8), "queue head 388: count fits inline");
        check(PcLayoutMath.queueCountInline(300, 218, 0, 60, 8), "queue head: empty count inline");
        check(PcLayoutMath.queueCountInline(300, 150, 60, 60, 8), "queue head: short count inline (uk/en)");
        eq(232, PcLayoutMath.queueTabsMax(300, 60, 8), "queue head: tabs max width");
    }

    // ------------------------------------------------------------------ throttle
    static void testThrottle() {
        final long[] now = {1000};
        final List<long[]> timers = new ArrayList<>();
        final List<Runnable> timerTasks = new ArrayList<>();
        PcThrottle th = new PcThrottle(120, () -> now[0], (r, ms) -> { timers.add(new long[]{now[0] + ms}); timerTasks.add(r); });
        final List<Integer> sent = new ArrayList<>();
        th.submit(() -> sent.add(1));
        eq(Arrays.asList(1), sent, "throttle: first value immediately");
        now[0] += 30; th.submit(() -> sent.add(2));
        now[0] += 30; th.submit(() -> sent.add(3));
        eq(1, sent.size(), "throttle: within interval -> deferred");
        eq(1, timerTasks.size(), "throttle: one trailing timer");
        eq(1120L, timers.get(0)[0], "throttle: trailing at lastRun + interval");
        now[0] = 1120; timerTasks.get(0).run();
        eq(Arrays.asList(1, 3), sent, "throttle: trailing sends the latest value only");
        now[0] = 1150; th.submit(() -> sent.add(4));
        check(th.hasPending(), "throttle: pending after quick submit");
        th.commit(() -> sent.add(5));
        check(!th.hasPending(), "throttle: commit cancels trailing");
        timerTasks.get(1).run();
        eq(Arrays.asList(1, 3, 5), sent, "throttle: commit wins, cancelled tail not sent");
        now[0] = 2000; th.submit(() -> sent.add(6));
        eq(Arrays.asList(1, 3, 5, 6), sent, "throttle: idle -> immediate again");
    }

    // ------------------------------------------------------------------ app mixer
    static void testMixer() {
        String json = "[{\"pid\":10,\"name\":\"chrome.exe\",\"percent\":37,\"muted\":false},"
                + "{\"pid\":20,\"name\":\"Discord.exe\",\"percent\":67,\"muted\":false},"
                + "{\"pid\":21,\"name\":\"discord.exe\",\"percent\":67,\"muted\":true},"
                + "{\"pid\":20,\"name\":\"Discord.exe\",\"percent\":1,\"muted\":false},"
                + "{\"name\":\"nopid.exe\",\"percent\":5},"
                + "{\"pid\":30,\"name\":\"\",\"percent\":150}]";
        List<PcJson.O> arr = PcJson.objsOf(PcJson.parse(json));
        List<PcMixer.Session> s = PcMixer.parse(arr);
        eq(4, s.size(), "mixer: duplicate pid and missing pid dropped");
        eq("chrome.exe", s.get(0).name, "mixer: name kept as on web (.exe not stripped)");
        eq("", s.get(0).detail, "mixer: unique name has no detail");
        eq("PID 20", s.get(1).detail, "mixer: same-name sessions get PID detail (1)");
        eq("PID 21", s.get(2).detail, "mixer: same-name sessions get PID detail (2, case-insensitive)");
        check(s.get(2).muted, "mixer: muted flag");
        eq("PID 30", s.get(3).name, "mixer: empty name -> PID");
        eq(100, s.get(3).percent, "mixer: percent clamped");
        check(!s.get(1).key().equals(s.get(2).key()), "mixer: rows keyed by pid");
        eq("{\"pid\":21,\"percent\":43}", PcJson.stringify(PcMixer.volumeBody(21, 42.6f)), "mixer: /app_volume payload");
        eq("{\"pid\":21,\"mute\":true}", PcJson.stringify(PcMixer.muteBody(21, true)), "mixer: /app_volume/mute payload");
        eq(0, PcMixer.clampPercent(-3), "mixer: clamp low");
    }

    // ------------------------------------------------------------------ app update
    static PcJson.O apkInfo(boolean available, long code, String name, String sha) {
        return new PcJson.O(castMap(PcJson.parse(PcJson.stringify(PcJson.map("available", available,
                "version_code", code, "version_name", name, "size", 10, "sha256", sha)))));
    }

    static void testUpdate() throws Exception {
        String sha = "ab" + new String(new char[62]).replace('\0', '0');
        eq(PcUpdate.NEWER, PcUpdate.decide(15, apkInfo(true, 16, "2.4.2", sha)), "update: newer on PC");
        eq(PcUpdate.UP_TO_DATE, PcUpdate.decide(16, apkInfo(true, 16, "2.4.2", sha)), "update: same version");
        eq(PcUpdate.OLDER_ON_PC, PcUpdate.decide(17, apkInfo(true, 16, "2.4.2", sha)), "update: no downgrade");
        eq(PcUpdate.NO_APK, PcUpdate.decide(15, apkInfo(false, 0, "", "")), "update: no apk");
        eq(PcUpdate.NO_APK, PcUpdate.decide(15, apkInfo(true, 16, "2.4.2", "short")), "update: bad sha -> not offered");
        eq(PcUpdate.NO_APK, PcUpdate.decide(15, null), "update: null info");
        eq(PcUpdate.NO_APK, PcUpdate.decide(15, PcJson.parseObj("<html>")), "update: garbage (old server)");
        eq("2.4.2 · Build 16", PcUpdate.label("2.4.2", 16), "update: label");
        eq("—", PcUpdate.label("", 0), "update: empty label");
        check(PcUpdate.sha256Matches(sha.toUpperCase(Locale.ROOT), sha), "update: sha case-insensitive");
        check(!PcUpdate.sha256Matches("", ""), "update: empty sha never matches");
        check(!PcUpdate.sha256Matches(sha, sha.replace('a', 'b')), "update: sha mismatch");
        eq(50, PcUpdate.percent(5, 10), "update: percent");
        eq(-1, PcUpdate.percent(5, 0), "update: unknown total");
        eq(100, PcUpdate.percent(20, 10), "update: percent clamp");
        eq("0.5 / 1.0 MB", PcUpdate.sizeText(524288, 1048576), "update: size text");
        eq("apk_upd_installed", PcUpdate.statusKey(0), "update: success key");
        eq("apk_upd_err_conflict", PcUpdate.statusKey(5), "update: conflict key");
        eq("apk_upd_err_conflict", PcUpdate.statusKey(7), "update: incompatible key");
        eq("apk_upd_err_aborted", PcUpdate.statusKey(3), "update: aborted key");
        eq("apk_upd_err_install", PcUpdate.statusKey(1), "update: generic failure key");
        int absent = 0;
        for (String k : new String[]{"apk_upd_title", "apk_upd_btn_check", "apk_upd_btn_update", "apk_upd_latest",
                "apk_upd_err_conflict", "apk_upd_installed", "apk_upd_err_sha", "apk_upd_need_perm", "apk_upd_confirm"}) {
            for (String l : PcI18n.LANGS) if (!PcI18n.has(l, k)) absent++;
        }
        eq(0, absent, "update: i18n keys");
        eq("Обновить до 2.4.2", new PcI18n("ru").t("apk_upd_btn_update", "ver", "2.4.2"), "update: button text");

        // скачивание с локального сервера: заголовок пароля, прогресс, sha256, 401, отмена
        final byte[] payload = new byte[300_000];
        new java.util.Random(7).nextBytes(payload);
        final String[] gotToken = {null};
        HttpServer srv = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        srv.createContext("/download/apk", ex -> {
            gotToken[0] = ex.getRequestHeaders().getFirst("X-Auth-Token");
            if (!"p%40ss".equals(gotToken[0])) {
                reply(ex, 401, "{}");
                return;
            }
            ex.sendResponseHeaders(200, payload.length);
            try (OutputStream os = ex.getResponseBody()) {
                for (int i = 0; i < payload.length; i += 10000) {
                    os.write(payload, i, Math.min(10000, payload.length - i));
                    os.flush();
                }
            } catch (java.io.IOException ignored) {
            }
        });
        srv.setExecutor(Executors.newCachedThreadPool());
        srv.start();
        java.io.File dir = java.nio.file.Files.createTempDirectory("pcc_upd").toFile();
        try {
            String base = "http://127.0.0.1:" + srv.getAddress().getPort();
            java.io.File out = new java.io.File(dir, "PC_Control.apk");
            final long[] last = {0, 0};
            final int[] calls = {0};
            PcUpdate.Result r = PcUpdate.download(base, "/download/apk", "p@ss", out, 0, (d, t) -> {
                calls[0]++;
                last[0] = d;
                last[1] = t;
            }, new java.util.concurrent.atomic.AtomicBoolean());
            check(r.ok, "update: download ok " + r.error);
            eq("p%40ss", gotToken[0], "update: X-Auth-Token encoded");
            eq((long) payload.length, out.length(), "update: file size");
            String want = PcUpdate.hex(java.security.MessageDigest.getInstance("SHA-256").digest(payload));
            eq(want, r.sha256, "update: streamed sha256");
            eq(want, PcUpdate.sha256(out), "update: file sha256");
            check(calls[0] > 1 && last[0] == payload.length && last[1] == payload.length, "update: progress reported");
            check(!new java.io.File(dir, "PC_Control.apk.part").exists(), "update: no .part left");

            PcUpdate.Result bad = PcUpdate.download(base, "/download/apk", "wrong", new java.io.File(dir, "x.apk"), 0, null, null);
            check(!bad.ok && bad.code == 401 && !new java.io.File(dir, "x.apk").exists(), "update: 401 -> no file");

            final java.util.concurrent.atomic.AtomicBoolean cancel = new java.util.concurrent.atomic.AtomicBoolean();
            java.io.File out2 = new java.io.File(dir, "c.apk");
            PcUpdate.Result cr = PcUpdate.download(base, "/download/apk", "p@ss", out2, 0, (d, t) -> {
                if (d > 50000) cancel.set(true);
            }, cancel);
            check(cr.cancelled && !cr.ok && !out2.exists() && !new java.io.File(dir, "c.apk.part").exists(), "update: cancel cleans up");
        } finally {
            srv.stop(0);
            java.io.File[] fs = dir.listFiles();
            if (fs != null) for (java.io.File f : fs) f.delete();
            dir.delete();
        }
    }

    // ------------------------------------------------------------------ USB / route choice
    static PcRoute.Probe probe(String url, int kind, boolean trusted, String proofKey, String nonce, String inst) {
        PcRoute.Probe p = new PcRoute.Probe(new PcRoute.Target(url, kind, trusted));
        PcJson.O st = new PcJson.O(PcJson.map("status", "online", "instance", inst));
        if (proofKey != null) st.map.put("proof", PcRoute.expectedProof(proofKey, nonce, inst));
        PcRoute.evaluate(p, st, nonce, "KEY", "inst1");
        p.done = true;
        return p;
    }

    static PcRoute.Probe dead(String url, int kind, boolean trusted) {
        PcRoute.Probe p = new PcRoute.Probe(new PcRoute.Target(url, kind, trusted));
        PcRoute.evaluate(p, null, "n", "KEY", "inst1");
        p.done = true;
        return p;
    }

    static void testRoute() {
        // proof is byte-compatible with the server (core/route_auth.py, same HMAC computed in Python)
        eq("49848767295879226f8e3bd1caae0ad99ed7201ad575b248b8e9a92187227cf3",
                PcRoute.expectedProof("k1", "00112233445566778899aabbccddeeff", "abc"), "route proof = python hmac");
        check(PcRoute.newNonce().matches("[0-9a-f]{32}") && !PcRoute.newNonce().equals(PcRoute.newNonce()), "route nonce");
        eq(PcRoute.USB_ADB, PcRoute.kindOf("http://127.0.0.1:5000"), "kind loopback");
        eq(PcRoute.VPN, PcRoute.kindOf("http://100.101.2.3:5000"), "kind tailscale");
        eq(PcRoute.LAN, PcRoute.kindOf("http://100.20.2.3:5000"), "kind 100.20 is not tailscale");
        eq(PcRoute.LAN, PcRoute.kindOf("http://192.168.42.10:5000"), "kind lan");
        eq(5270, PcRoute.portOf("http://192.168.0.5:5270/"), "portOf");
        eq(5000, PcRoute.portOf("pc.local"), "portOf default");

        String n = "abcdef0123456789abcdef0123456789";
        // verified proof wins; wrong key = mismatch; wrong instance = rejected
        PcRoute.Probe good = probe("http://127.0.0.1:5000", PcRoute.USB_ADB, false, "KEY", n, "inst1");
        check(good.verified && !good.proofMismatch, "route verified");
        PcRoute.Probe other = probe("http://127.0.0.1:5000", PcRoute.USB_ADB, false, "OTHER", n, "inst1");
        check(!other.verified && other.proofMismatch, "route foreign server = mismatch");
        PcRoute.Probe wrongInst = probe("http://127.0.0.1:5000", PcRoute.USB_ADB, false, "KEY", n, "inst2");
        check(!wrongInst.verified, "route other instance rejected");
        PcRoute.Probe noProof = probe("http://192.168.0.5:5000", PcRoute.LAN, true, null, n, "inst1");
        check(noProof.answered && !noProof.verified && !noProof.proofMismatch, "route old server: no proof");

        // acceptance rules: never send the saved password to an unverified automatic route
        check(PcRoute.acceptable(good, true, true), "accept verified");
        check(!PcRoute.acceptable(other, true, true), "reject mismatch");
        check(PcRoute.acceptable(noProof, true, true), "older server at a user-entered address still works");
        PcRoute.Probe lanBeaconNoProof = probe("http://192.168.0.77:5000", PcRoute.LAN, false, null, n, "inst1");
        check(!PcRoute.acceptable(lanBeaconNoProof, true, true), "automatic address without proof rejected");
        check(PcRoute.acceptable(noProof, false, true), "no key yet: trusted user address ok (legacy)");
        PcRoute.Probe usbNoProof = probe("http://127.0.0.1:5000", PcRoute.USB_ADB, false, null, n, "x");
        check(!PcRoute.acceptable(usbNoProof, false, true), "no key + token: unverified USB rejected (no leak)");
        check(PcRoute.acceptable(usbNoProof, false, false), "no token at all: USB ok for the login window");
        check(!PcRoute.acceptable(dead("http://x:1", PcRoute.LAN, true), false, false), "dead never accepted");

        // priority: USB beats LAN; a lower route waits for unfinished higher ones
        List<PcRoute.Probe> ps = new ArrayList<>();
        PcRoute.Probe usb = new PcRoute.Probe(new PcRoute.Target("http://127.0.0.1:5000", PcRoute.USB_ADB, false));
        ps.add(usb);
        ps.add(probe("http://192.168.0.5:5000", PcRoute.LAN, true, "KEY", n, "inst1"));
        eq(PcRoute.UNDECIDED, PcRoute.pick(ps, true, true, false), "pick waits for USB probe");
        eq(1, PcRoute.pick(ps, true, true, true), "final pick: LAN when USB unfinished");
        PcRoute.evaluate(usb, new PcJson.O(PcJson.map("status", "online", "instance", "inst1",
                "proof", PcRoute.expectedProof("KEY", n, "inst1"))), n, "KEY", "inst1");
        usb.done = true;
        eq(0, PcRoute.pick(ps, true, true, false), "pick USB first");
        List<PcRoute.Probe> fallback = new ArrayList<>();
        fallback.add(dead("http://127.0.0.1:5000", PcRoute.USB_ADB, false));
        fallback.add(probe("http://192.168.42.7:5000", PcRoute.USB_TETHER, false, "OTHER", n, "inst1"));
        fallback.add(probe("http://192.168.0.5:5000", PcRoute.LAN, true, "KEY", n, "inst1"));
        eq(2, PcRoute.pick(fallback, true, true, false), "cable pulled -> Wi-Fi; foreign tether PC skipped");
        List<PcRoute.Probe> none = new ArrayList<>();
        none.add(probe("http://192.168.0.5:5000", PcRoute.LAN, true, "OTHER", n, "inst1"));
        eq(PcRoute.NONE, PcRoute.pick(none, true, true, false), "only mismatches -> none");
        check(PcRoute.trustedMismatch(none) != null, "trusted mismatch reported (password changed)");

        // candidates: order + trust (deep link address without credentials is untrusted)
        PcConn.MapStore st = new PcConn.MapStore();
        PcConn c = new PcConn(st, new LinkedHashMap<String, String>());
        st.put(PcConn.K_LAN, "http://192.168.0.5:5000");
        st.put(PcConn.K_VPN, "http://100.64.0.9:5000");
        List<PcRoute.Target> ts = PcRoute.candidates(c, Arrays.asList("http://192.168.42.7:5000"),
                Arrays.asList("http://192.168.0.77:5000"), new ArrayList<String>());
        eq("[0=http://127.0.0.1:5000, 1=http://192.168.42.7:5000, 3*=http://192.168.0.5:5000, 3=http://192.168.0.77:5000, 4*=http://100.64.0.9:5000]",
                ts.toString(), "route candidates order (USB, tether, LAN, beacon, Tailscale)");
        c.setMode(PcConn.MODE_LAN);
        eq("[3*=http://192.168.0.5:5000]", PcRoute.candidates(c, Arrays.asList("http://192.168.42.7:5000"), null, null).toString(),
                "forced LAN mode: no USB");
        c.setMode(PcConn.MODE_AUTO);
        List<PcRoute.Target> withCur = PcRoute.withTarget(ts, new PcRoute.Target("http://192.168.42.7:5000", PcRoute.LAN, true));
        check(withCur.get(1).trusted && withCur.size() == ts.size(), "withTarget upgrades trust of duplicate");
        eq(PcRoute.CUSTOM, PcRoute.withTarget(ts, new PcRoute.Target("http://10.1.1.1:5000", PcRoute.CUSTOM, true)).get(2).kind,
                "withTarget keeps priority order");

        // A-7: a deep link with only ?lan= must not move the saved password to that address
        c.setToken("secret", true);
        c.setActiveServer("http://192.168.0.5:5000");
        Map<String, String> q = new LinkedHashMap<>();
        q.put("lan", "http://6.6.6.6:5000");
        c.applyConnectParams(q);
        eq("http://192.168.0.5:5000", c.activeServer(), "A-7: link without credentials keeps active server");
        check(c.isUntrusted("http://6.6.6.6:5000"), "A-7: linked address is untrusted");
        List<PcRoute.Target> afterLink = PcRoute.candidates(c, null, null, c.untrustedHosts());
        boolean linkedTrusted = false;
        for (PcRoute.Target t : afterLink) if (t.url.equals("http://6.6.6.6:5000") && t.trusted) linkedTrusted = true;
        check(!linkedTrusted, "A-7: untrusted candidate");
        c.markTrusted("http://6.6.6.6:5000");
        check(!c.isUntrusted("http://6.6.6.6:5000"), "markTrusted");
        // route key follows the password
        c.setRouteKey("RK", "I1");
        eq("RK", c.routeKey(), "route key stored");
        c.setToken("secret", true);
        eq("RK", c.routeKey(), "same password keeps route key");
        c.setToken("new", true);
        eq("", c.routeKey(), "new password drops route key");
        eq("I1", c.instance(), "instance kept");

        // tethering helpers
        check(PcUsbLink.isTetherName("rndis0") && PcUsbLink.isTetherName("ncm0") && PcUsbLink.isTetherName("usb0")
                && !PcUsbLink.isTetherName("wlan0") && !PcUsbLink.isTetherName("rmnet0"), "tether iface names");
        check(PcUsbLink.inSubnet("192.168.42.7", "192.168.42.129", 24) && !PcUsbLink.inSubnet("192.168.43.7", "192.168.42.129", 24),
                "inSubnet");
        List<String> hosts = PcUsbLink.scanHosts("192.168.42.129", 24);
        check(hosts.size() == 253 && !hosts.contains("192.168.42.129") && hosts.contains("192.168.42.1")
                && !hosts.contains("192.168.42.255"), "scanHosts /24 without self");
        eq(253, PcUsbLink.scanHosts("10.0.0.5", 16).size(), "scanHosts capped to /24");
        PcUsbLink.Beacon b = PcUsbLink.parse("192.168.42.7", "{\"pcc\":1,\"port\":5270,\"inst\":\"ab\"}", 1000);
        check(b != null && b.port == 5270 && "http://192.168.42.7:5270".equals(b.url()), "beacon parse");
        check(PcUsbLink.parse("192.168.42.7", "{\"pcc\":2,\"port\":5}", 1) == null
                && PcUsbLink.parse("x", "{\"pcc\":1,\"port\":5}", 1) == null
                && PcUsbLink.parse("1.2.3.4", "garbage", 1) == null, "beacon rejects junk");
        PcUsbLink link = new PcUsbLink(0);
        link.record(b);
        eq(1, link.recent(1000 + 5000).size(), "beacon fresh");
        eq(0, link.recent(1000 + PcUsbLink.BEACON_TTL_MS + 1).size(), "beacon expires");
    }

    /** Real HTTP: probeRoutes never sends the password while probing, picks by priority + proof. */
    static void testRouteHttp() throws Exception {
        final String key = "ROUTEKEY";
        final List<String> tokensSeen = java.util.Collections.synchronizedList(new ArrayList<String>());
        HttpServer good = routeServer(key, "inst1", tokensSeen, 0);
        HttpServer foreign = routeServer("ANOTHER", "inst9", tokensSeen, 0);
        HttpServer slowGood = routeServer(key, "inst1", tokensSeen, 700);
        try {
            String g = "http://127.0.0.1:" + good.getAddress().getPort();
            String f = "http://127.0.0.1:" + foreign.getAddress().getPort();
            String s = "http://127.0.0.1:" + slowGood.getAddress().getPort();
            String d = "http://127.0.0.1:" + freePort();
            List<PcRoute.Target> ts = new ArrayList<>();
            ts.add(new PcRoute.Target(d, PcRoute.USB_ADB, false));       // cable not plugged
            ts.add(new PcRoute.Target(f, PcRoute.USB_TETHER, false));    // another PC on the cable
            ts.add(new PcRoute.Target(s, PcRoute.LAN, true));            // our PC, slower
            ts.add(new PcRoute.Target(g, PcRoute.VPN, true));            // our PC, fast but lower priority
            PcHttp.RouteResult rr = PcHttp.probeRoutes(ts, key, "inst1", true, 2500);
            check(rr.winner != null && rr.winner.target.url.equals(s), "probeRoutes: best verified by priority, not first answer");
            check(tokensSeen.isEmpty(), "probeRoutes: no password sent while probing " + tokensSeen);
            PcHttp.RouteResult none = PcHttp.probeRoutes(Arrays.asList(new PcRoute.Target(f, PcRoute.USB_ADB, false)), key, "inst1", true, 1500);
            check(none.winner == null && PcRoute.trustedMismatch(none.all) == null, "probeRoutes: foreign server never chosen");
        } finally {
            good.stop(0);
            foreign.stop(0);
            slowGood.stop(0);
        }
    }

    static HttpServer routeServer(final String key, final String inst, final List<String> tokensSeen, final int delayMs) throws Exception {
        HttpServer srv = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        srv.setExecutor(Executors.newCachedThreadPool());
        srv.createContext("/status", ex -> {
            String tok = ex.getRequestHeaders().getFirst("X-Auth-Token");
            if (tok != null) tokensSeen.add(tok);
            String nonce = PcConn.parseQuery(ex.getRequestURI().getRawQuery()).get("nonce");
            if (delayMs > 0) try { Thread.sleep(delayMs); } catch (InterruptedException ignored) {}
            reply(ex, 200, PcJson.stringify(PcJson.map("status", "online", "instance", inst,
                    "proof", PcRoute.expectedProof(key, nonce == null ? "" : nonce, inst))));
        });
        srv.start();
        return srv;
    }

    public static void main(String[] args) throws Exception {
        testRoute();
        testRouteHttp();
        testUpdate();
        testLayoutMath();
        testThrottle();
        testMixer();
        testJson();
        testI18n();
        testConnUrls();
        testConnModel();
        testWolAndFormat();
        testHttp();
        testIcons();
        System.out.println("APP_TESTS_PASSED=" + passed + " FAILED=" + failures.size());
        for (String f : failures) System.out.println("  FAIL: " + f);
        System.exit(failures.isEmpty() ? 0 : 1);
    }
}
