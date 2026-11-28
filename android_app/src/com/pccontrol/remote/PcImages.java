package com.pccontrol.remote;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Handler;
import android.os.Looper;
import android.util.Base64;
import android.util.LruCache;
import android.widget.ImageView;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.URL;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Cover art / queue thumbnails: background download, downsampling, small LRU cache. */
final class PcImages {
    private static final LruCache<String, Bitmap> CACHE = new LruCache<String, Bitmap>(12 * 1024 * 1024) {
        @Override
        protected int sizeOf(String key, Bitmap value) {
            return value.getByteCount();
        }
    };
    private static final ExecutorService POOL = Executors.newFixedThreadPool(3);
    private static final Handler MAIN = new Handler(Looper.getMainLooper());

    private PcImages() {}

    interface Done {
        void done(boolean ok);
    }

    /** Loads url into iv (tagged so recycled rows never show a stale picture). */
    static void load(final ImageView iv, final String url, final int targetPx, final Done done) {
        if (url == null || url.isEmpty()) {
            iv.setTag(null);
            iv.setImageDrawable(null);
            if (done != null) done.done(false);
            return;
        }
        if (url.equals(iv.getTag()) && iv.getDrawable() != null) {
            if (done != null) done.done(true);
            return;
        }
        iv.setTag(url);
        Bitmap cached = CACHE.get(url);
        if (cached != null) {
            iv.setImageBitmap(cached);
            if (done != null) done.done(true);
            return;
        }
        iv.setImageDrawable(null);
        POOL.execute(new Runnable() {
            @Override
            public void run() {
                final Bitmap b = fetch(url, targetPx);
                if (b != null) CACHE.put(url, b);
                MAIN.post(new Runnable() {
                    @Override
                    public void run() {
                        if (!url.equals(iv.getTag())) return;
                        if (b != null) iv.setImageBitmap(b);
                        if (done != null) done.done(b != null);
                    }
                });
            }
        });
    }

    private static boolean isPublicHttpsUrl(String url) {
        try {
            URL u = new URL(url);
            if (!"https".equalsIgnoreCase(u.getProtocol())) return false;
            if (u.getUserInfo() != null && !u.getUserInfo().isEmpty()) return false;
            String host = u.getHost();
            if (host == null || host.isEmpty()) return false;
            String low = host.toLowerCase(Locale.ROOT);
            if ("localhost".equals(low) || low.endsWith(".local") || low.endsWith(".internal") || low.endsWith(".lan")) {
                return false;
            }
            for (InetAddress addr : InetAddress.getAllByName(host)) {
                if (addr.isAnyLocalAddress() || addr.isLoopbackAddress() || addr.isLinkLocalAddress()
                        || addr.isSiteLocalAddress() || addr.isMulticastAddress()) {
                    return false;
                }
                byte[] b = addr.getAddress();
                if (b.length == 4 && (b[0] & 0xFF) == 100 && (b[1] & 0xC0) == 64) {
                    return false; // 100.64.0.0/10 Tailscale / CGNAT
                }
            }
            return true;
        } catch (Throwable e) {
            return false;
        }
    }

    private static Bitmap decodeDownsampled(byte[] data, int safeTarget) {
        if (data == null || data.length == 0) return null;
        BitmapFactory.Options o = new BitmapFactory.Options();
        o.inJustDecodeBounds = true;
        BitmapFactory.decodeByteArray(data, 0, data.length, o);
        if (o.outWidth <= 0 || o.outHeight <= 0) return null;
        int sample = 1;
        while (o.outWidth / (sample * 2) >= safeTarget && o.outHeight / (sample * 2) >= safeTarget) sample *= 2;
        BitmapFactory.Options d = new BitmapFactory.Options();
        d.inSampleSize = sample;
        return BitmapFactory.decodeByteArray(data, 0, data.length, d);
    }

    private static Bitmap fetch(String url, int targetPx) {
        int safeTarget = Math.max(1, targetPx);
        // Поддержка data:image/(png|jpeg|webp);base64,... от Windows SMTC (media_helper.exe)
        String low = url.toLowerCase(Locale.ROOT);
        if (low.startsWith("data:")) {
            try {
                int comma = url.indexOf(',');
                if (comma < 0 || url.length() > 4 * 1024 * 1024) return null;
                String hdr = low.substring(0, comma);
                if (!hdr.equals("data:image/jpeg;base64") && !hdr.equals("data:image/png;base64") && !hdr.equals("data:image/webp;base64")) {
                    return null;
                }
                byte[] data = Base64.decode(url.substring(comma + 1), Base64.DEFAULT);
                return decodeDownsampled(data, safeTarget);
            } catch (Throwable e) {
                return null;
            }
        }
        if (!isPublicHttpsUrl(url)) return null;
        HttpURLConnection c = null;
        boolean drained = false;
        try {
            String curUrl = url;
            for (int hop = 0; hop < 3; hop++) {
                c = (HttpURLConnection) new URL(curUrl).openConnection();
                c.setConnectTimeout(5000);
                c.setReadTimeout(8000);
                c.setInstanceFollowRedirects(false);
                int code = c.getResponseCode();
                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                    String loc = c.getHeaderField("Location");
                    c.disconnect();
                    c = null;
                    if (loc == null || loc.isEmpty()) return null;
                    curUrl = new URL(new URL(curUrl), loc).toString();
                    if (!isPublicHttpsUrl(curUrl)) return null;
                    continue;
                }
                if (code != 200) {
                    try (InputStream es = c.getErrorStream()) {
                        if (es != null) PcHttp.readAll(es, 4096);
                    } catch (Exception ignored) {}
                    drained = true;
                    return null;
                }
                byte[] data;
                try (InputStream in = c.getInputStream()) {
                    data = PcHttp.readAll(in, 4 * 1024 * 1024);
                }
                drained = true;
                return decodeDownsampled(data, safeTarget);
            }
            return null;
        } catch (Throwable e) {
            return null;
        } finally {
            if (c != null && !drained) c.disconnect();
        }
    }
}
