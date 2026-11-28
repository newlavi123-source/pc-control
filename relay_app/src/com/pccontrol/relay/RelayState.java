package com.pccontrol.relay;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * Shared in-process state and live log ring buffer between RelayService and MainActivity.
 */
public final class RelayState {

    public interface Listener {
        void onStateChanged();
    }

    private static final int MAX_LOGS = 80;
    private static final Object LOCK = new Object();
    private static final List<String> LOGS = new ArrayList<>();
    private static volatile boolean running = false;
    private static volatile int activePort = 5050;
    private static volatile int wakeCount = 0;
    private static volatile String lastError = "";
    private static volatile Listener listener = null;

    private RelayState() {}

    public static void setListener(Listener l) {
        listener = l;
    }

    public static boolean isRunning() { return running; }
    public static int getActivePort() { return activePort; }
    public static int getWakeCount() { return wakeCount; }
    public static String getLastError() { return lastError; }

    public static void setStatus(boolean isRunning, int port, String error) {
        running = isRunning;
        activePort = port;
        lastError = error == null ? "" : error;
        notifyListener();
    }

    public static void incrementWakeCount() {
        wakeCount++;
        notifyListener();
    }

    public static void addLog(String message) {
        String ts = new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date());
        synchronized (LOCK) {
            LOGS.add("[" + ts + "] " + message);
            while (LOGS.size() > MAX_LOGS) {
                LOGS.remove(0);
            }
        }
        notifyListener();
    }

    public static String getLogsText() {
        synchronized (LOCK) {
            if (LOGS.isEmpty()) return "Ожидание запуска ретранслятора...";
            StringBuilder sb = new StringBuilder();
            for (int i = LOGS.size() - 1; i >= 0; i--) {
                sb.append(LOGS.get(i));
                if (i > 0) sb.append('\n');
            }
            return sb.toString();
        }
    }

    private static void notifyListener() {
        Listener l = listener;
        if (l != null) {
            try { l.onStateChanged(); } catch (Exception ignored) {}
        }
    }
}
