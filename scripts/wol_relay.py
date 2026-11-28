"""
PC Control - Wake-on-LAN relay for Android devices.
Runs in Termux on a phone connected to local Wi-Fi and Tailscale.
"""
import hmac
import http.server
import ipaddress
import json
import os
import socket
import sys
import threading
import time
import urllib.parse

PORT = 5050
DEFAULT_MAC = "AA-BB-CC-DD-EE-FF"
try:
    _cfg_path = os.path.join(os.path.dirname(__file__), "..", "config.json")
    if not os.path.exists(_cfg_path):
        _cfg_path = os.path.join(os.path.dirname(__file__), "config.json")
    if os.path.exists(_cfg_path):
        with open(_cfg_path, "r", encoding="utf-8") as _f:
            _cfg = json.load(_f) or {}
            DEFAULT_MAC = _cfg.get("mac_address", DEFAULT_MAC)
            if not os.environ.get("RELAY_PORT"):
                PORT = int(_cfg.get("relay_port", PORT))
except Exception:
    pass

TARGET_MAC = os.environ.get("TARGET_MAC", DEFAULT_MAC)
PORT = int(os.environ.get("RELAY_PORT", PORT))
if not 1 <= PORT <= 65535:
    raise ValueError("RELAY_PORT must be between 1 and 65535")
RELAY_TOKEN = os.environ.get("RELAY_TOKEN", "").strip()
BROADCASTS = ["255.255.255.255", "192.168.0.255", "192.168.1.255"]

SOCKET_TIMEOUT_SEC = 5.0
MAX_CONCURRENT_HANDLERS = 8
WOL_RATE_LIMIT_SEC = 3.0
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
_HANDLER_SEM = threading.BoundedSemaphore(MAX_CONCURRENT_HANDLERS)
_RATE_LOCK = threading.Lock()
_LAST_WOL_TIME = 0.0


def _is_allowed_origin(origin: str) -> bool:
    if not origin or "\r" in origin or "\n" in origin:
        return False
    try:
        parsed = urllib.parse.urlsplit(origin.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".local") or host.endswith(".ts.net"):
        return True
    try:
        addr = ipaddress.ip_address(host)
        if addr.version == 6 and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return bool(
            addr.is_loopback
            or addr.is_private
            or addr.is_link_local
            or (addr.version == 4 and addr in _TAILSCALE_NET)
        )
    except ValueError:
        return False


def send_magic_packet(mac=TARGET_MAC):
    clean = mac.replace(":", "").replace("-", "").replace(".", "").replace(" ", "").strip()
    hw_addr = bytes.fromhex(clean)
    if len(hw_addr) != 6:
        raise ValueError("MAC address must contain exactly six bytes")
    packet = b"\xff" * 6 + hw_addr * 16
    sent = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for _ in range(3):
            for ip in BROADCASTS:
                for port in (9, 7):
                    try:
                        s.sendto(packet, (ip, port))
                        sent += 1
                    except Exception:
                        pass
    return sent


class WolHandler(http.server.BaseHTTPRequestHandler):
    timeout = SOCKET_TIMEOUT_SEC

    def setup(self):
        try:
            self.connection.settimeout(SOCKET_TIMEOUT_SEC)
        except Exception:
            pass
        super().setup()

    def handle(self):
        if not _HANDLER_SEM.acquire(blocking=False):
            try:
                self.connection.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json; charset=utf-8\r\n"
                    b"Connection: close\r\n"
                    b"Content-Length: 42\r\n\r\n"
                    b'{"ok": false, "error": "Too many clients"}'
                )
            except Exception:
                pass
            return
        try:
            super().handle()
        finally:
            _HANDLER_SEM.release()

    def _allowed_origin(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return None
        origin = origin.strip()
        return origin if _is_allowed_origin(origin) else ""

    def _send_cors_headers(self, allowed_origin):
        if allowed_origin:
            self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Vary", "Origin")

    def _expected_token(self) -> str:
        return (os.environ.get("RELAY_TOKEN") or RELAY_TOKEN or "").strip()

    def _provided_token(self) -> str:
        hdr = (self.headers.get("X-Auth-Token") or "").strip()
        if hdr:
            return urllib.parse.unquote(hdr)
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.query:
            params = urllib.parse.parse_qs(parsed.query)
            vals = params.get("token")
            if vals:
                return str(vals[0]).strip()
        return ""

    def _is_authenticated(self) -> bool:
        expected = self._expected_token()
        if not expected:
            return False
        provided = self._provided_token()
        return bool(provided) and hmac.compare_digest(provided, expected)

    def _send_json(self, status: int, payload: dict, allowed_origin):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._send_cors_headers(allowed_origin)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        try:
            allowed_origin = self._allowed_origin()
            if allowed_origin == "":
                self._send_json(403, {"ok": False, "error": "Origin not allowed"}, None)
                return
            self.send_response(204)
            self._send_cors_headers(allowed_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Auth-Token")
            self.end_headers()
        except Exception:
            pass

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def _handle(self):
        global _LAST_WOL_TIME
        allowed_origin = self._allowed_origin()
        try:
            clean_path = self.path.split("?")[0].rstrip("/")
            expected_token = self._expected_token()
            is_authed = self._is_authenticated()

            if clean_path in ("/wake", "", "/api/wol") or clean_path.endswith("/wake"):
                if expected_token and not is_authed:
                    self._send_json(401, {"ok": False, "error": "Unauthorized"}, allowed_origin)
                    return
                now = time.monotonic()
                with _RATE_LOCK:
                    elapsed = now - _LAST_WOL_TIME
                    if _LAST_WOL_TIME > 0.0 and elapsed < WOL_RATE_LIMIT_SEC:
                        retry_after = max(1, int(WOL_RATE_LIMIT_SEC - elapsed + 0.999))
                        self._send_json(
                            429,
                            {"ok": False, "error": "Rate limit exceeded", "retry_after": retry_after},
                            allowed_origin,
                        )
                        return
                    _LAST_WOL_TIME = now
                count = send_magic_packet()
                print(f"[WOL Relay] >>> WAKE SIGNAL RECEIVED from {self.address_string()}!", flush=True)
                print(f"[WOL Relay] >>> Sent {count} Magic Packets to MAC {TARGET_MAC} via Wi-Fi.", flush=True)
                payload = {"ok": True, "message": f"Magic Packet sent to PC ({count} packets)"}
            else:
                payload = {"ok": True, "status": "relay_running"}
                if expected_token and is_authed:
                    payload["mac"] = TARGET_MAC

            self._send_json(200, payload, allowed_origin)
        except Exception as e:
            try:
                self._send_json(500, {"ok": False, "error": str(e)}, allowed_origin)
            except Exception:
                pass

    def log_message(self, format, *args):
        try:
            print(f"[WOL Relay] {self.address_string()} - {args[0]}", flush=True)
        except Exception:
            pass

if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    http.server.ThreadingHTTPServer.allow_reuse_address = True
    server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), WolHandler)
    server.daemon_threads = True

    print("==================================================", flush=True)
    print(f" WOL Relay started on port {PORT}!", flush=True)
    print(f" Ready to wake PC (MAC: {TARGET_MAC})", flush=True)
    print(" To keep running in background run: termux-wake-lock", flush=True)
    print("==================================================", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...", flush=True)
