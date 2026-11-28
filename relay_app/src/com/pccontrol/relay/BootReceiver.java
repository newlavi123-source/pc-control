package com.pccontrol.relay;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * Starts RelayService automatically after Android reboots or app updates when enabled in settings.
 */
public final class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || intent.getAction() == null) return;
        String action = intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_LOCKED_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            return;
        }
        RelayConfig cfg = RelayConfig.load(context);
        if (cfg.autostartOnBoot && !cfg.mac.isEmpty()) {
            RelayState.addLog("Автозапуск после перезагрузки (" + action + ")...");
            try {
                RelayService.startRelay(context);
            } catch (Exception e) {
                RelayState.addLog("Ошибка автозапуска: " + e.getMessage());
            }
        }
    }
}
