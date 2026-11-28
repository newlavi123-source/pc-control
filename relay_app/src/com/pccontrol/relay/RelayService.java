package com.pccontrol.relay;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

/**
 * Persistent ForegroundService keeping the Wake-on-LAN HTTP relay alive 24/7 in background.
 * Holds PARTIAL_WAKE_LOCK + WifiLock and exposes a Stop action directly in the notification.
 */
public final class RelayService extends Service {

    public static final String CHANNEL_ID = "pccontrol_relay_channel";
    public static final int NOTIFICATION_ID = 5050;
    public static final String ACTION_START = "com.pccontrol.relay.START";
    public static final String ACTION_STOP = "com.pccontrol.relay.STOP";
    public static final String ACTION_RESTART = "com.pccontrol.relay.RESTART";

    private static volatile boolean stoppedByUser = false;

    private RelayHttpServer httpServer;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;

    public static void startRelay(Context ctx) {
        stoppedByUser = false;
        Intent i = new Intent(ctx, RelayService.class);
        i.setAction(ACTION_START);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            ctx.startForegroundService(i);
        } else {
            ctx.startService(i);
        }
    }

    public static void restartRelay(Context ctx) {
        stoppedByUser = false;
        Intent i = new Intent(ctx, RelayService.class);
        i.setAction(ACTION_RESTART);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            ctx.startForegroundService(i);
        } else {
            ctx.startService(i);
        }
    }

    public static void stopRelay(Context ctx) {
        stoppedByUser = true;
        Intent i = new Intent(ctx, RelayService.class);
        i.setAction(ACTION_STOP);
        ctx.startService(i);
    }

    @Override
    public void onCreate() {
        super.onCreate();
        createNotificationChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent != null ? intent.getAction() : ACTION_START;
        if (ACTION_STOP.equals(action)) {
            stopRelayInternal();
            return START_NOT_STICKY;
        }
        if (ACTION_RESTART.equals(action)) {
            stopServerOnly();
        }
        startRelayInternal();
        return START_STICKY;
    }

    private void createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel ch = new NotificationChannel(
                    CHANNEL_ID,
                    "PcControl Ретранслятор",
                    NotificationManager.IMPORTANCE_LOW
            );
            ch.setDescription("Постоянная работа Wake-on-LAN ретранслятора в фоне");
            ch.setShowBadge(false);
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.createNotificationChannel(ch);
        }
    }

    private Notification buildNotification(String subtitle) {
        Intent tap = new Intent(this, MainActivity.class);
        tap.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int pFlags = Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                ? (PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE)
                : PendingIntent.FLAG_UPDATE_CURRENT;
        PendingIntent pTap = PendingIntent.getActivity(this, 0, tap, pFlags);

        Intent stop = new Intent(this, RelayService.class);
        stop.setAction(ACTION_STOP);
        PendingIntent pStop = PendingIntent.getService(this, 1, stop, pFlags);

        Notification.Builder b = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? new Notification.Builder(this, CHANNEL_ID)
                : new Notification.Builder(this);

        return b.setContentTitle("PcControl Ретранслятор · Активен")
                .setContentText(subtitle)
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentIntent(pTap)
                .setOngoing(true)
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "Остановить", pStop)
                .build();
    }

    private void updateNotification(String subtitle) {
        try {
            NotificationManager nm = (NotificationManager) getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm != null) nm.notify(NOTIFICATION_ID, buildNotification(subtitle));
        } catch (Exception ignored) {}
    }

    private void startRelayInternal() {
        RelayConfig cfg = RelayConfig.load(this);

        // Always enter foreground promptly to satisfy Android O+/14+ startForegroundService deadline
        String initialSub = "Порт " + cfg.port + " · MAC " + (cfg.mac.isEmpty() ? "не задан" : cfg.mac);
        Notification notif = buildNotification(initialSub);
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIFICATION_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else {
            startForeground(NOTIFICATION_ID, notif);
        }

        acquireLocks();

        if (httpServer != null && httpServer.isRunning()) {
            RelayState.setStatus(true, httpServer.getLocalPort(), "");
            return;
        }

        if (cfg.mac.isEmpty()) {
            String err = "MAC-адрес ПК не указан. Задайте MAC в настройках.";
            RelayState.addLog("Ошибка: " + err);
            RelayState.setStatus(false, cfg.port, err);
            stopRelayInternal();
            return;
        }

        RelayHttpServer srv = new RelayHttpServer(
                cfg.port,
                cfg.mac,
                cfg.pcLanIp,
                cfg.token,
                cfg.requireToken,
                RelayHttpServer.DEFAULT_RATE_LIMIT_MS,
                this::sendWolWithMulticastLock,
                new RelayHttpServer.EventListener() {
                    @Override
                    public void onLog(String message) {
                        RelayState.addLog(message);
                    }

                    @Override
                    public void onWakeSuccess(String clientIp, int packetsSent) {
                        RelayState.incrementWakeCount();
                        updateNotification("Порт " + cfg.port + " · Включений: " + RelayState.getWakeCount());
                    }
                }
        );

        try {
            srv.start();
            httpServer = srv;
            RelayState.setStatus(true, srv.getLocalPort(), "");
        } catch (Exception e) {
            String err = "Не удалось занять порт " + cfg.port + ": " + e.getMessage();
            RelayState.addLog("Ошибка: " + err);
            RelayState.setStatus(false, cfg.port, err);
            stopRelayInternal();
        }
    }

    private WolSender.WakeResult sendWolWithMulticastLock(String mac, String pcLanIp) {
        WifiManager.MulticastLock mLock = null;
        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wm != null) {
                mLock = wm.createMulticastLock("PcControlRelay::WolMulticast");
                mLock.setReferenceCounted(false);
                mLock.acquire();
            }
        } catch (Exception ignored) {}
        try {
            return WolSender.send(mac, pcLanIp);
        } finally {
            if (mLock != null && mLock.isHeld()) {
                try { mLock.release(); } catch (Exception ignored) {}
            }
        }
    }

    private void acquireLocks() {
        try {
            PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
            if (pm != null && wakeLock == null) {
                wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PcControlRelay::WakeLock");
                wakeLock.setReferenceCounted(false);
                wakeLock.acquire();
            }
        } catch (Exception ignored) {}

        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wm != null && wifiLock == null) {
                int mode = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
                        ? WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                        : WifiManager.WIFI_MODE_FULL_HIGH_PERF;
                wifiLock = wm.createWifiLock(mode, "PcControlRelay::WifiLock");
                wifiLock.setReferenceCounted(false);
                wifiLock.acquire();
            }
        } catch (Exception ignored) {}
    }

    private void releaseLocks() {
        if (wakeLock != null && wakeLock.isHeld()) {
            try { wakeLock.release(); } catch (Exception ignored) {}
        }
        wakeLock = null;
        if (wifiLock != null && wifiLock.isHeld()) {
            try { wifiLock.release(); } catch (Exception ignored) {}
        }
        wifiLock = null;
    }

    private void stopServerOnly() {
        if (httpServer != null) {
            httpServer.stop();
            httpServer = null;
        }
    }

    private void stopRelayInternal() {
        stopServerOnly();
        releaseLocks();
        RelayState.setStatus(false, RelayState.getActivePort(), "");
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
                stopForeground(STOP_FOREGROUND_REMOVE);
            } else {
                stopForeground(true);
            }
        } catch (Exception ignored) {}
        stopSelf();
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        // Keep the relay alive even if the user swipes the app from Recents.
        if (!stoppedByUser && RelayState.isRunning()) {
            try {
                Intent restart = new Intent(getApplicationContext(), RelayService.class);
                restart.setAction(ACTION_START);
                int pFlags = Build.VERSION.SDK_INT >= Build.VERSION_CODES.M
                        ? (PendingIntent.FLAG_ONE_SHOT | PendingIntent.FLAG_IMMUTABLE)
                        : PendingIntent.FLAG_ONE_SHOT;
                PendingIntent pi = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                        ? PendingIntent.getForegroundService(getApplicationContext(), 5051, restart, pFlags)
                        : PendingIntent.getService(getApplicationContext(), 5051, restart, pFlags);
                android.app.AlarmManager am = (android.app.AlarmManager) getSystemService(Context.ALARM_SERVICE);
                if (am != null) {
                    am.set(android.app.AlarmManager.ELAPSED_REALTIME_WAKEUP,
                            android.os.SystemClock.elapsedRealtime() + 1500L, pi);
                }
            } catch (Exception ignored) {}
        }
        super.onTaskRemoved(rootIntent);
    }

    @Override
    public void onDestroy() {
        stopServerOnly();
        releaseLocks();
        RelayState.setStatus(false, RelayState.getActivePort(), "");
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
