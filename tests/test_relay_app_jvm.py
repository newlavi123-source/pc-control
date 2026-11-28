"""JVM unit & integration tests for PcControl Ретранслятор (WolSender + RelayHttpServer)."""

import os
import shutil
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
RELAY_SRC = BASE_DIR / "relay_app" / "src" / "com" / "pccontrol" / "relay"


def _find_jdk_tool(name: str) -> Path | None:
    sdk = Path(os.environ.get("PC_CONTROL_SDK_DIR", str(BASE_DIR / ".android_sdk"))) / "jdk"
    if sdk.is_dir():
        matches = sorted(sdk.rglob(f"bin/{name}"))
        if matches:
            return matches[-1]
    home = Path(os.environ.get("JAVA_HOME", ".")) / "bin" / name
    found = str(home) if home.is_file() else shutil.which(name)
    return Path(found) if found else None


JAVA_TEST_DRIVER = r"""
import com.pccontrol.relay.RelayHttpServer;
import com.pccontrol.relay.WolSender;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Collections;
import java.util.concurrent.atomic.AtomicInteger;

public class RelayJvmTestDriver {
    static void check(boolean cond, String msg) {
        if (!cond) throw new AssertionError("FAIL: " + msg);
    }

    static String httpCall(int port, String rawReq) throws Exception {
        try (Socket s = new Socket("127.0.0.1", port)) {
            s.setSoTimeout(3000);
            OutputStream out = s.getOutputStream();
            out.write(rawReq.getBytes(StandardCharsets.UTF_8));
            out.flush();
            InputStream in = s.getInputStream();
            ByteArrayOutputStream baos = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) != -1) baos.write(buf, 0, n);
            return new String(baos.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    public static void main(String[] args) throws Exception {
        // 1. MAC parsing and normalization
        check("AA-BB-CC-DD-EE-FF".equals(WolSender.normalizeMac("aa:bb:cc:dd:ee:ff")), "normalize colon mac");
        check("01-23-45-67-89-AB".equals(WolSender.normalizeMac("0123456789ab")), "normalize raw mac");
        boolean badMacThrew = false;
        try { WolSender.parseMac("ZZ-11-22-33-44-55"); } catch (IllegalArgumentException e) { badMacThrew = true; }
        check(badMacThrew, "invalid hex MAC must throw");

        // 2. Magic Packet binary format + real UDP delivery on loopback
        byte[] pkt = WolSender.buildMagicPacket("AA-BB-CC-DD-EE-FF");
        check(pkt.length == 102, "magic packet must be 102 bytes");
        for (int i = 0; i < 6; i++) check((pkt[i] & 0xFF) == 0xFF, "sync byte " + i);
        byte[] expectedMac = new byte[]{(byte) 0xAA, (byte) 0xBB, (byte) 0xCC, (byte) 0xDD, (byte) 0xEE, (byte) 0xFF};
        for (int rep = 0; rep < 16; rep++) {
            for (int j = 0; j < 6; j++) {
                check(pkt[6 + rep * 6 + j] == expectedMac[j], "mac byte rep " + rep);
            }
        }

        try (DatagramSocket rx = new DatagramSocket(0, InetAddress.getByName("127.0.0.1"))) {
            rx.setSoTimeout(3000);
            int rxPort = rx.getLocalPort();
            WolSender.WakeResult wr = WolSender.sendToTargets(
                    "AA-BB-CC-DD-EE-FF", Collections.singletonList("127.0.0.1"), new int[]{rxPort}, 1);
            check(wr.ok && wr.packetsSent == 1, "UDP send ok");
            DatagramPacket dp = new DatagramPacket(new byte[256], 256);
            rx.receive(dp);
            check(dp.getLength() == 102, "received 102 bytes");
            check(Arrays.equals(Arrays.copyOf(dp.getData(), 102), pkt), "received exact magic packet");
        }

        // 3. CORS origin validation
        check(RelayHttpServer.isAllowedOrigin("http://192.168.0.10:5000"), "LAN origin allowed");
        check(RelayHttpServer.isAllowedOrigin("http://100.100.100.10:5000"), "Tailscale origin allowed");
        check(RelayHttpServer.isAllowedOrigin("http://localhost:5000"), "localhost origin allowed");
        check(!RelayHttpServer.isAllowedOrigin("https://evil.example"), "public origin blocked");
        check(!RelayHttpServer.isAllowedOrigin("http://8.8.8.8:5000"), "public IP blocked");

        // 4. RelayHttpServer without token requirement (default open within tailnet/LAN)
        AtomicInteger wakeCalls = new AtomicInteger(0);
        RelayHttpServer srvOpen = new RelayHttpServer(
                0, "AA-BB-CC-DD-EE-FF", "192.168.1.50", "", false, 2000L,
                (m, ip) -> {
                    wakeCalls.incrementAndGet();
                    return new WolSender.WakeResult(true, 6, Collections.singletonList("255.255.255.255"), "");
                },
                null
        );
        srvOpen.start();
        try {
            int p = srvOpen.getLocalPort();
            String st = httpCall(p, "GET /status HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n");
            check(st.contains("200 OK") && st.contains("relay_running"), "status 200");

            String w1 = httpCall(p, "POST /wake HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: http://100.80.1.2:5000\r\n\r\n");
            check(w1.contains("200 OK") && w1.contains("\"packets\":6")
                    && w1.contains("Access-Control-Allow-Origin: http://100.80.1.2:5000"), "wake 200 + CORS");
            check(wakeCalls.get() == 1, "wake called once");

            // Immediate second wake must be rate-limited (429)
            String w2 = httpCall(p, "POST /wake HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n");
            check(w2.contains("429 Too Many Requests"), "rate limit 429");
            check(wakeCalls.get() == 1, "wake still 1 after 429");

            // Bad CORS preflight must be 403
            String optBad = httpCall(p, "OPTIONS /wake HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: https://evil.example\r\n\r\n");
            check(optBad.contains("403 Forbidden"), "evil OPTIONS 403");
            String optGood = httpCall(p, "OPTIONS /wake HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: http://192.168.1.2:5000\r\n\r\n");
            check(optGood.contains("204 No Content"), "LAN OPTIONS 204");
        } finally {
            srvOpen.stop();
        }

        // 5. RelayHttpServer WITH token requirement
        AtomicInteger authWakes = new AtomicInteger(0);
        RelayHttpServer srvAuth = new RelayHttpServer(
                0, "AA-BB-CC-DD-EE-FF", "192.168.1.50", "secret-relay-key", true, 0L,
                (m, ip) -> {
                    authWakes.incrementAndGet();
                    return new WolSender.WakeResult(true, 6, Collections.singletonList("255.255.255.255"), "");
                },
                null
        );
        srvAuth.start();
        try {
            int p = srvAuth.getLocalPort();
            String stNoAuth = httpCall(p, "GET /status HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n");
            check(stNoAuth.contains("200 OK") && !stNoAuth.contains("AA-BB-CC-DD-EE-FF"), "unauth status hides MAC");

            String wNoAuth = httpCall(p, "POST /wake HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n");
            check(wNoAuth.contains("401 Unauthorized"), "unauth wake 401");

            String wBadAuth = httpCall(p, "POST /wake HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Auth-Token: wrong\r\n\r\n");
            check(wBadAuth.contains("401 Unauthorized"), "wrong token 401");

            String wGoodHdr = httpCall(p, "POST /wake HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Auth-Token: secret-relay-key\r\n\r\n");
            check(wGoodHdr.contains("200 OK"), "good header token 200");

            String wGoodQuery = httpCall(p, "GET /wake?token=secret-relay-key HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n");
            check(wGoodQuery.contains("200 OK"), "good query token 200");
            check(authWakes.get() == 2, "2 authorized wakes");
        } finally {
            srvAuth.stop();
        }

        System.out.println("RELAY_JVM_TESTS_OK");
    }
}
"""


class RelayAppJvmTests(unittest.TestCase):
    def test_wol_sender_and_http_server_on_jvm(self):
        javac = _find_jdk_tool("javac.exe")
        java = _find_jdk_tool("java.exe")
        if not javac or not java:
            self.skipTest("Portable JDK 17 not found in .android_sdk/jdk")

        with tempfile.TemporaryDirectory(prefix="relay_jvm_test_") as td:
            td_path = Path(td)
            driver = td_path / "RelayJvmTestDriver.java"
            driver.write_text(JAVA_TEST_DRIVER, encoding="utf-8")

            comp = subprocess.run(
                [
                    str(javac), "-encoding", "UTF-8",
                    "-d", str(td_path),
                    str(RELAY_SRC / "WolSender.java"),
                    str(RELAY_SRC / "RelayHttpServer.java"),
                    str(driver),
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            self.assertEqual(comp.returncode, 0, f"javac failed:\n{comp.stdout}\n{comp.stderr}")

            run = subprocess.run(
                [str(java), "-cp", str(td_path), "RelayJvmTestDriver"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
            )
            self.assertEqual(run.returncode, 0, f"java test failed:\n{run.stdout}\n{run.stderr}")
            self.assertIn("RELAY_JVM_TESTS_OK", run.stdout)


if __name__ == "__main__":
    unittest.main()
