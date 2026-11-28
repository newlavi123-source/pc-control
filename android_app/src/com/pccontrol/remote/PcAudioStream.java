package com.pccontrol.remote;

import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioTrack;
import android.os.Build;

import java.io.BufferedInputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * "Звук ПК" / "Микрофон" buttons of the main screen: plays the PC's WASAPI stream
 * (GET /audio → WAV PCM 16 bit, ?mic=1 = PC microphone) through AudioTrack with automatic
 * reconnection and latency trimming. Native replacement of the WebView WebRTC/&lt;audio&gt; path.
 */
final class PcAudioStream {
    interface Listener {
        /** state: 0 = connecting, 1 = playing, 2 = reconnecting, 3 = stopped, 4 = auth error, 5 = failed */
        void onState(int state, String detail);
    }

    static final int CONNECTING = 0, PLAYING = 1, RECONNECTING = 2, STOPPED = 3, AUTH = 4, FAILED = 5;

    private final boolean mic;
    private final Listener listener;
    private final Object stateLock = new Object();
    private volatile Worker worker;

    PcAudioStream(boolean mic, Listener l) {
        this.mic = mic;
        this.listener = l;
    }

    boolean isRunning() {
        synchronized (stateLock) {
            return worker != null;
        }
    }

    void start(String baseUrl, String token) {
        Worker old;
        Worker w = new Worker(baseUrl, token);
        synchronized (stateLock) {
            old = worker;
            worker = w;
        }
        if (old != null) old.shutdown();
        w.start();
    }

    void stop() {
        Worker old;
        synchronized (stateLock) {
            old = worker;
            worker = null;
        }
        if (old != null) old.shutdown();
    }

    private final class Worker extends Thread {
        private final String base, token;
        private final AtomicBoolean running = new AtomicBoolean(true);
        private volatile HttpURLConnection conn;
        private AudioTrack track;

        Worker(String base, String token) {
            super(mic ? "pc-mic-audio" : "pc-system-audio");
            this.base = PcConn.stripSlash(base);
            this.token = token == null ? "" : token;
        }

        void shutdown() {
            running.set(false);
            final HttpURLConnection c = conn;
            if (c != null) {
                Thread t = new Thread(() -> {
                    try { c.disconnect(); } catch (Exception ignored) {}
                }, "pc-audio-close");
                t.setDaemon(true);
                t.start();
            }
            interrupt();
        }

        private void emit(int st, String d) {
            if (running.get() || st == STOPPED) listener.onState(st, d);
        }

        @Override
        public void run() {
            int attempt = 0;
            int failures = 0;
            int trackRate = 0, trackCh = 0;
            try {
                while (running.get()) {
                    if (attempt > 0) {
                        emit(RECONNECTING, "");
                        try { Thread.sleep(Math.min(3000, 600L * attempt)); } catch (InterruptedException e) { break; }
                        if (!running.get()) break;
                    } else {
                        emit(CONNECTING, "");
                    }
                    attempt++;
                    HttpURLConnection c = null;
                    try {
                        String url = base + "/audio?t=" + System.currentTimeMillis() + (mic ? "&mic=1" : "");
                        c = (HttpURLConnection) new URL(url).openConnection();
                        conn = c;
                        c.setInstanceFollowRedirects(false);
                        c.setConnectTimeout(4000);
                        c.setReadTimeout(10000);
                        c.setRequestProperty("Accept", "audio/wav");
                        c.setRequestProperty("Connection", "close");
                        // QA R-4: per player (PC sound / PC mic) - a reconnect stops the stream of the old route
                        c.setRequestProperty("X-Stream-Client", PcInputClient.CLIENT_ID + (mic ? "-mic" : "-pc-audio"));
                        if (!PcHttp.acceptLanguage.isEmpty()) c.setRequestProperty("Accept-Language", PcHttp.acceptLanguage);
                        if (!token.isEmpty()) c.setRequestProperty("X-Auth-Token", PcConn.encodeURIComponent(token));
                        int code = c.getResponseCode();
                        if (code == 401) {
                            emit(AUTH, "");
                            break;
                        }
                        if (code != 200) {
                            failures++;
                            // 503 = the PC could not open the audio device: not a network hiccup (QA P-4)
                            if (failures >= 4 || code == 503) {
                                String msg = "";
                                try (InputStream es = c.getErrorStream()) {
                                    if (es != null) msg = PcJson.parseObj(new String(PcHttp.readAll(es, 65536), "UTF-8")).str("message");
                                } catch (Exception ignored) {
                                }
                                emit(FAILED, msg.isEmpty() ? ("HTTP " + code) : msg);
                                break;
                            }
                            continue;
                        }
                        String ct = c.getContentType();
                        if (ct != null) {
                            String low = ct.toLowerCase(Locale.ROOT);
                            if (low.contains("json")) { // safe mode / simulated stream
                                emit(FAILED, "safe mode");
                                break;
                            }
                            if (low.contains("mpeg") || low.contains("mp3") || low.contains("text/html")) {
                                emit(FAILED, "Unsupported audio format: " + ct);
                                break;
                            }
                        }
                        try (InputStream raw = c.getInputStream();
                             BufferedInputStream in = new BufferedInputStream(raw, 4096)) {
                            in.mark(64);
                            byte[] hdr = new byte[44];
                            int got = 0;
                            while (got < 44) {
                                int n = in.read(hdr, got, 44 - got);
                                if (n <= 0) break;
                                got += n;
                            }
                            int rate = 48000, ch = 2;
                            if (got == 44 && hdr[0] == 'R' && hdr[1] == 'I' && hdr[2] == 'F' && hdr[3] == 'F') {
                                int cc = (hdr[22] & 0xFF) | ((hdr[23] & 0xFF) << 8);
                                int sr = (hdr[24] & 0xFF) | ((hdr[25] & 0xFF) << 8) | ((hdr[26] & 0xFF) << 16) | ((hdr[27] & 0xFF) << 24);
                                if (cc >= 1 && cc <= 2) ch = cc;
                                if (sr >= 8000 && sr <= 192000) rate = sr;
                            } else {
                                in.reset();
                            }
                            if (got == 0) {
                                // QA P-4: 200 with an empty body (older server whose audio device failed
                                // after answering) used to be retried forever as a "network drop".
                                failures++;
                                if (failures >= 4) {
                                    emit(FAILED, mic ? "@audio_mic_unavailable" : "@audio_pc_unavailable");
                                    break;
                                }
                                continue;
                            }
                            if (track == null || rate != trackRate || ch != trackCh) {
                                releaseTrack();
                                int cfg = ch == 1 ? AudioFormat.CHANNEL_OUT_MONO : AudioFormat.CHANNEL_OUT_STEREO;
                                int minBuf = AudioTrack.getMinBufferSize(rate, cfg, AudioFormat.ENCODING_PCM_16BIT);
                                if (minBuf <= 0) {
                                    emit(FAILED, mic ? "@audio_mic_unavailable" : "@audio_pc_unavailable");
                                    break;
                                }
                                AudioTrack.Builder tb = new AudioTrack.Builder()
                                        .setAudioAttributes(new AudioAttributes.Builder()
                                                .setUsage(AudioAttributes.USAGE_MEDIA)
                                                .setContentType(mic ? AudioAttributes.CONTENT_TYPE_SPEECH : AudioAttributes.CONTENT_TYPE_MUSIC)
                                                .build())
                                        .setAudioFormat(new AudioFormat.Builder()
                                                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                                                .setSampleRate(rate).setChannelMask(cfg).build())
                                        .setBufferSizeInBytes(Math.max(minBuf * 2, 4096))
                                        .setTransferMode(AudioTrack.MODE_STREAM);
                                if (Build.VERSION.SDK_INT >= 26) {
                                    tb.setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY);
                                }
                                track = tb.build();
                                if (track.getState() != AudioTrack.STATE_INITIALIZED) {
                                    releaseTrack();
                                    failures++;
                                    if (failures >= 4) {
                                        emit(FAILED, mic ? "@audio_mic_unavailable" : "@audio_pc_unavailable");
                                        break;
                                    }
                                    continue;
                                }
                                track.play();
                                trackRate = rate;
                                trackCh = ch;
                            }
                            int frame = 2 * ch;
                            emit(PLAYING, (rate / 1000) + " kHz");
                            failures = 0;
                            byte[] buf = new byte[1920 + frame];
                            byte[] discard = new byte[4096];
                            int carry = 0;
                            long written = 0;
                            long head0 = track.getPlaybackHeadPosition() & 0xFFFFFFFFL;
                            while (running.get()) {
                                int r = in.read(buf, carry, 1920);
                                if (r <= 0) break;
                                attempt = 1;
                                int avail = carry + r;
                                int whole = avail - (avail % frame);
                                if (whole > 0) {
                                    long curHead = track.getPlaybackHeadPosition() & 0xFFFFFFFFL;
                                    long played = (curHead - head0) & 0xFFFFFFFFL;
                                    long latency = (written / frame) - played;
                                    if (latency > (trackRate * 15L) / 100L) { // > 150 ms behind: drop the backlog
                                        // QA A-14: flush() while playing is a no-op - pause first.
                                        try {
                                            track.pause();
                                            track.flush();
                                            track.play();
                                        } catch (IllegalStateException ignored) {}
                                        head0 = track.getPlaybackHeadPosition() & 0xFFFFFFFFL;
                                        written = 0;
                                        // Frame-aligned drain using read() (skip() may return partial bytes and misalign PCM!)
                                        int tail = avail - whole;
                                        int backlog = 0;
                                        try { backlog = in.available(); } catch (Exception ignored) {}
                                        int totalSkip = backlog + tail;
                                        int toDiscard = totalSkip - (totalSkip % frame) - tail;
                                        while (toDiscard > 0 && running.get()) {
                                            int n = in.read(discard, 0, Math.min(discard.length, toDiscard));
                                            if (n <= 0) break;
                                            toDiscard -= n;
                                        }
                                        carry = 0;
                                        continue;
                                    }
                                    int w = track.write(buf, 0, whole);
                                    if (w > 0) written += w;
                                }
                                carry = avail - whole;
                                if (carry > 0) System.arraycopy(buf, whole, buf, 0, carry);
                            }
                        }
                    } catch (Exception e) {
                        // network drop → reconnect
                    } finally {
                        if (conn == c) conn = null;
                        if (c != null) try { c.disconnect(); } catch (Exception ignored) {}
                    }
                }
            } finally {
                releaseTrack();
                boolean shouldEmitStop;
                synchronized (stateLock) {
                    if (worker == this) worker = null;
                    shouldEmitStop = (worker == null);
                }
                if (shouldEmitStop) listener.onState(STOPPED, ""); // not when already restarted
            }
        }

        private void releaseTrack() {
            if (track != null) {
                try { track.stop(); } catch (Exception ignored) {}
                try { track.release(); } catch (Exception ignored) {}
                track = null;
            }
        }
    }
}
