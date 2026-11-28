package com.pccontrol.relay;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Lightweight, hardened embedded HTTP Wake-on-LAN relay server.
 * Compatible with PC Control (Android app, Web UI, scripts/wol_relay.py):
 *   - GET /status, GET /health -> {"ok": true, "status": "relay_running", ...}
 *   - POST /wake, GET /wake, POST /api/wol, GET / -> sends Magic Packet (rate-limited)
 *   - OPTIONS * -> private/Tailscale/loopback CORS preflight
 * Pure Java (zero Android framework imports) for full desktop JVM unit testing.
 */
public final class RelayHttpServer {

    public interface WakeAction {
        WolSender.WakeResult wake(String mac, String pcLanIp);
    }

    public interface EventListener {
        void onLog(String message);
        void onWakeSuccess(String clientIp, int packetsSent);
    }

    public static final int SOCKET_TIMEOUT_MS = 5000;
    public static final int MAX_CONCURRENT = 8;
    public static final long DEFAULT_RATE_LIMIT_MS = 3000L;

    private final int port;
    private final String macAddress;
    private final String pcLanIp;
    private final String authToken;
    private final boolean requireToken;
    private final long rateLimitMs;
    private final WakeAction wakeAction;
    private final EventListener listener;

    private final AtomicBoolean running = new AtomicBoolean(false);
    private final AtomicInteger wakeCount = new AtomicInteger(0);
    private final Object rateLock = new Object();
    private long lastWakeMs = 0L;
    private long startedAtMs = 0L;

    private volatile ServerSocket serverSocket;
    private Thread acceptThread;
    private ThreadPoolExecutor pool;

    public RelayHttpServer(
            int port,
            String macAddress,
            String pcLanIp,
            String authToken,
            boolean requireToken,
            EventListener listener
    ) {
        this(port, macAddress, pcLanIp, authToken, requireToken, DEFAULT_RATE_LIMIT_MS, WolSender::send, listener);
    }

    public RelayHttpServer(
            int port,
            String macAddress,
            String pcLanIp,
            String authToken,
            boolean requireToken,
            long rateLimitMs,
            WakeAction wakeAction,
            EventListener listener
    ) {
        this.port = port;
        this.macAddress = macAddress == null ? "" : macAddress.trim();
        this.pcLanIp = pcLanIp == null ? "" : pcLanIp.trim();
        this.authToken = authToken == null ? "" : authToken.trim();
        this.requireToken = requireToken;
        this.rateLimitMs = Math.max(0L, rateLimitMs);
        this.wakeAction = wakeAction != null ? wakeAction : WolSender::send;
        this.listener = listener;
    }

    public synchronized void start() throws IOException {
        if (running.get()) return;
        ServerSocket ss = new ServerSocket();
        ss.setReuseAddress(true);
        ss.bind(new java.net.InetSocketAddress("0.0.0.0", port), 16);
        this.serverSocket = ss;
        this.startedAtMs = System.currentTimeMillis();
        this.pool = new ThreadPoolExecutor(
                2, MAX_CONCURRENT, 30L, TimeUnit.SECONDS,
                new ArrayBlockingQueue<>(MAX_CONCURRENT),
                r -> {
                    Thread t = new Thread(r, "relay-http-worker");
                    t.setDaemon(true);
                    return t;
                }
        );
        running.set(true);
        acceptThread = new Thread(this::acceptLoop, "relay-http-accept");
        acceptThread.setDaemon(true);
        acceptThread.start();
        emitLog("HTTP ретранслятор запущен на порту " + getLocalPort() + " (MAC: " + macAddress + ")");
    }

    public synchronized void stop() {
        running.set(false);
        ServerSocket ss = this.serverSocket;
        this.serverSocket = null;
        if (ss != null) {
            try { ss.close(); } catch (IOException ignored) {}
        }
        if (pool != null) {
            pool.shutdownNow();
            pool = null;
        }
        emitLog("HTTP ретранслятор остановлен.");
    }

    public boolean isRunning() {
        return running.get() && serverSocket != null && !serverSocket.isClosed();
    }

    public int getLocalPort() {
        ServerSocket ss = this.serverSocket;
        return ss != null ? ss.getLocalPort() : port;
    }

    public int getWakeCount() {
        return wakeCount.get();
    }

    private void acceptLoop() {
        while (running.get()) {
            ServerSocket ss = this.serverSocket;
            if (ss == null || ss.isClosed()) break;
            try {
                final Socket client = ss.accept();
                try {
                    pool.execute(() -> handleClient(client));
                } catch (RejectedExecutionException rej) {
                    try {
                        writeResponse(client.getOutputStream(), 503, "Service Unavailable",
                                "{\"ok\":false,\"error\":\"Too many clients\"}", null, false);
                    } catch (IOException ignored) {}
                    closeQuietly(client);
                }
            } catch (IOException e) {
                if (running.get()) {
                    emitLog("Accept error: " + e.getMessage());
                }
            }
        }
    }

    private void handleClient(Socket socket) {
        try {
            socket.setSoTimeout(SOCKET_TIMEOUT_MS);
            InputStream in = new BufferedInputStream(socket.getInputStream());
            OutputStream out = socket.getOutputStream();

            String requestLine = readLine(in, 4096);
            if (requestLine == null || requestLine.isEmpty()) return;

            String[] parts = requestLine.split(" ");
            if (parts.length < 2) {
                writeResponse(out, 400, "Bad Request", "{\"ok\":false,\"error\":\"Bad request\"}", null, false);
                return;
            }
            String method = parts[0].toUpperCase(Locale.US);
            String rawTarget = parts[1];

            Map<String, String> headers = new HashMap<>();
            int headerCount = 0;
            String line;
            while ((line = readLine(in, 4096)) != null && !line.isEmpty()) {
                headerCount++;
                if (headerCount > 64) {
                    writeResponse(out, 431, "Request Header Fields Too Large",
                            "{\"ok\":false,\"error\":\"Too many headers\"}", null, false);
                    return;
                }
                int idx = line.indexOf(':');
                if (idx > 0) {
                    String k = line.substring(0, idx).trim().toLowerCase(Locale.US);
                    String v = line.substring(idx + 1).trim();
                    headers.put(k, v);
                }
            }

            String origin = headers.get("origin");
            String allowedOrigin = null;
            if (origin != null) {
                allowedOrigin = isAllowedOrigin(origin) ? origin.trim() : "";
            }

            if ("OPTIONS".equals(method)) {
                if ("".equals(allowedOrigin)) {
                    writeResponse(out, 403, "Forbidden", "{\"ok\":false,\"error\":\"Origin not allowed\"}", null, false);
                } else {
                    writeResponse(out, 204, "No Content", "", allowedOrigin, true);
                }
                return;
            }

            if (!"GET".equals(method) && !"POST".equals(method) && !"HEAD".equals(method)) {
                writeResponse(out, 405, "Method Not Allowed", "{\"ok\":false,\"error\":\"Method not allowed\"}", allowedOrigin, false);
                return;
            }

            String path = rawTarget;
            String query = "";
            int qIdx = rawTarget.indexOf('?');
            if (qIdx >= 0) {
                path = rawTarget.substring(0, qIdx);
                query = rawTarget.substring(qIdx + 1);
            }
            while (path.endsWith("/") && path.length() > 1) {
                path = path.substring(0, path.length() - 1);
            }

            String clientIp = socket.getInetAddress() != null ? socket.getInetAddress().getHostAddress() : "unknown";
            boolean authed = isAuthenticated(headers, query);
            boolean tokenRequired = requireToken && !authToken.isEmpty();

            if ("/wake".equals(path) || "/".equals(path) || "/api/wol".equals(path) || path.endsWith("/wake")) {
                if (tokenRequired && !authed) {
                    emitLog("401 Отклонён запрос /wake от " + clientIp);
                    writeResponse(out, 401, "Unauthorized", "{\"ok\":false,\"error\":\"Unauthorized\"}", allowedOrigin, false);
                    return;
                }

                long now = System.currentTimeMillis();
                synchronized (rateLock) {
                    long elapsed = now - lastWakeMs;
                    if (lastWakeMs > 0L && elapsed < rateLimitMs) {
                        long retrySec = Math.max(1L, (rateLimitMs - elapsed + 999L) / 1000L);
                        writeResponse(out, 429, "Too Many Requests",
                                "{\"ok\":false,\"error\":\"Rate limit exceeded\",\"retry_after\":" + retrySec + "}",
                                allowedOrigin, false);
                        return;
                    }
                    lastWakeMs = now;
                }

                WolSender.WakeResult res = wakeAction.wake(macAddress, pcLanIp);
                if (res.ok) {
                    wakeCount.incrementAndGet();
                    emitLog("WAKE от " + clientIp + " → отправлено " + res.packetsSent + " пакетов на " + macAddress);
                    if (listener != null) listener.onWakeSuccess(clientIp, res.packetsSent);
                    String body = "{\"ok\":true,\"message\":\"Magic Packet sent to PC (" + res.packetsSent
                            + " packets)\",\"packets\":" + res.packetsSent + "}";
                    writeResponse(out, 200, "OK", "HEAD".equals(method) ? "" : body, allowedOrigin, false);
                } else {
                    emitLog("Ошибка отправки WOL (" + clientIp + "): " + res.error);
                    String body = "{\"ok\":false,\"error\":" + jsonString(res.error) + "}";
                    writeResponse(out, 500, "Internal Server Error", "HEAD".equals(method) ? "" : body, allowedOrigin, false);
                }
                return;
            }

            // /status, /health, or any other path -> health status
            long uptimeSec = Math.max(0L, (System.currentTimeMillis() - startedAtMs) / 1000L);
            StringBuilder sb = new StringBuilder();
            sb.append("{\"ok\":true,\"status\":\"relay_running\",\"app\":\"PcControl Relay\"");
            sb.append(",\"port\":").append(getLocalPort());
            sb.append(",\"uptime_sec\":").append(uptimeSec);
            sb.append(",\"wake_count\":").append(wakeCount.get());
            if (!tokenRequired || authed) {
                sb.append(",\"mac\":").append(jsonString(macAddress));
            }
            sb.append("}");
            writeResponse(out, 200, "OK", "HEAD".equals(method) ? "" : sb.toString(), allowedOrigin, false);
        } catch (IOException ignored) {
        } finally {
            closeQuietly(socket);
        }
    }

    private boolean isAuthenticated(Map<String, String> headers, String query) {
        if (authToken.isEmpty()) return false;
        String provided = "";
        String hdr = headers.get("x-auth-token");
        if (hdr != null && !hdr.isEmpty()) {
            try {
                provided = URLDecoder.decode(hdr.trim(), "UTF-8");
            } catch (Exception e) {
                provided = hdr.trim();
            }
        } else if (query != null && !query.isEmpty()) {
            for (String pair : query.split("&")) {
                int eq = pair.indexOf('=');
                if (eq > 0 && "token".equals(pair.substring(0, eq))) {
                    try {
                        provided = URLDecoder.decode(pair.substring(eq + 1), "UTF-8").trim();
                    } catch (Exception e) {
                        provided = pair.substring(eq + 1).trim();
                    }
                    break;
                }
            }
        }
        if (provided.isEmpty()) return false;
        return MessageDigest.isEqual(
                provided.getBytes(StandardCharsets.UTF_8),
                authToken.getBytes(StandardCharsets.UTF_8)
        );
    }

    public static boolean isAllowedOrigin(String origin) {
        if (origin == null || origin.isEmpty() || origin.contains("\r") || origin.contains("\n")) return false;
        try {
            URI uri = URI.create(origin.trim());
            String scheme = uri.getScheme();
            String host = uri.getHost();
            if (scheme == null || host == null) return false;
            scheme = scheme.toLowerCase(Locale.US);
            if (!"http".equals(scheme) && !"https".equals(scheme)) return false;
            host = host.toLowerCase(Locale.US);
            if ("localhost".equals(host) || host.endsWith(".local") || host.endsWith(".ts.net")) return true;
            if (!isNumericIpLiteral(host)) return false;
            InetAddress addr = InetAddress.getByName(host);
            if (addr.isLoopbackAddress() || addr.isSiteLocalAddress() || addr.isLinkLocalAddress()) return true;
            if (addr instanceof Inet4Address) {
                byte[] raw = addr.getAddress();
                int b0 = raw[0] & 0xFF;
                int b1 = raw[1] & 0xFF;
                return b0 == 100 && b1 >= 64 && b1 <= 127; // Tailscale 100.64.0.0/10
            }
            return false;
        } catch (Exception e) {
            return false;
        }
    }

    private static boolean isNumericIpLiteral(String host) {
        if (host.startsWith("[") && host.endsWith("]")) host = host.substring(1, host.length() - 1);
        for (int i = 0; i < host.length(); i++) {
            char ch = host.charAt(i);
            boolean ok = (ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f') || ch == '.' || ch == ':';
            if (!ok) return false;
        }
        return host.contains(".") || host.contains(":");
    }

    private static String readLine(InputStream in, int maxLen) throws IOException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream(128);
        int b;
        while ((b = in.read()) != -1) {
            if (b == '\n') break;
            if (b != '\r') {
                if (buf.size() >= maxLen) throw new IOException("Line too long");
                buf.write(b);
            }
        }
        if (b == -1 && buf.size() == 0) return null;
        return new String(buf.toByteArray(), StandardCharsets.UTF_8);
    }

    private static void writeResponse(
            OutputStream out, int code, String reason, String body, String allowedOrigin, boolean isPreflight
    ) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        StringBuilder sb = new StringBuilder();
        sb.append("HTTP/1.1 ").append(code).append(' ').append(reason).append("\r\n");
        if (!isPreflight) {
            sb.append("Content-Type: application/json; charset=utf-8\r\n");
            sb.append("Content-Length: ").append(bytes.length).append("\r\n");
        }
        sb.append("Cache-Control: no-store\r\n");
        sb.append("Connection: close\r\n");
        if (allowedOrigin != null && !allowedOrigin.isEmpty()) {
            sb.append("Access-Control-Allow-Origin: ").append(allowedOrigin).append("\r\n");
            sb.append("Vary: Origin\r\n");
            if (isPreflight) {
                sb.append("Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n");
                sb.append("Access-Control-Allow-Headers: Content-Type, X-Auth-Token\r\n");
            }
        }
        sb.append("\r\n");
        out.write(sb.toString().getBytes(StandardCharsets.US_ASCII));
        if (bytes.length > 0) out.write(bytes);
        out.flush();
    }

    private static String jsonString(String s) {
        if (s == null) return "\"\"";
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '"' || c == '\\') sb.append('\\').append(c);
            else if (c == '\n') sb.append("\\n");
            else if (c == '\r') sb.append("\\r");
            else if (c >= 32) sb.append(c);
        }
        return sb.append('"').toString();
    }

    private void emitLog(String msg) {
        if (listener != null) listener.onLog(msg);
    }

    private static void closeQuietly(Socket s) {
        if (s != null) {
            try { s.close(); } catch (IOException ignored) {}
        }
    }
}
