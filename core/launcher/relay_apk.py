"""PC Control — сборка персонального PC_Control_Relay.apk (PcControl Ретранслятор) из панели."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

NO_WINDOW = subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0


def _relay_manifest_version(base_dir: Path | None = None) -> str:
    try:
        root = Path(base_dir) if base_dir else Path(__file__).resolve().parent.parent.parent
        manifest = root / "relay_app" / "AndroidManifest.xml"
        if manifest.is_file():
            txt = manifest.read_text(encoding="utf-8", errors="ignore")
            vn = re.search(r'versionName="([^"]+)"', txt)
            vc = re.search(r'versionCode="(\d+)"', txt)
            if vn or vc:
                return f"{vn.group(1) if vn else ''}:{vc.group(1) if vc else ''}"
    except Exception:
        pass
    return ""


def relay_apk_fingerprint(cfg: dict, base_dir: Path | None = None) -> dict:
    """Parameters embedded into PC_Control_Relay.apk."""
    token = str(cfg.get("relay_token") or cfg.get("token") or "")
    return {
        "lan_ip": str(cfg.get("lan_ip") or ""),
        "mac": str(cfg.get("mac_address") or ""),
        "relay_port": int(cfg.get("relay_port", 5050) or 5050),
        "app_version": _relay_manifest_version(base_dir),
        "token_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest() if token else "",
    }


class RelayApkBuilder:
    def __init__(
        self,
        base_dir: Path,
        logs_dir: Path,
        python_cli: Callable[[], str],
        load_config: Callable[[], dict],
        log: Callable[[str], None],
    ):
        self.base_dir = Path(base_dir)
        self.logs_dir = Path(logs_dir)
        self.apk_path = self.base_dir / "PC_Control_Relay.apk"
        self.script = self.base_dir / "scripts" / "build_relay_apk.py"
        self.info_file = self.logs_dir / "relay_apk_build_info.json"
        self._python_cli = python_cli
        self._load_config = load_config
        self._log = log
        self._lock = threading.Lock()
        self.state: dict = {"state": "idle", "message": "", "details": "", "started_at": 0, "finished_at": 0}

    def sources_available(self) -> bool:
        app = self.base_dir / "relay_app"
        src = app / "src" / "com" / "pccontrol" / "relay"
        return (
            self.script.is_file()
            and (src / "MainActivity.java").is_file()
            and (src / "RelayService.java").is_file()
            and (app / "AndroidManifest.xml").is_file()
        )

    def is_personalized(self, cfg: dict) -> bool:
        try:
            info = json.loads(self.info_file.read_text(encoding="utf-8"))
            return (
                self.apk_path.is_file()
                and info.get("fingerprint") == relay_apk_fingerprint(cfg, self.base_dir)
                and abs(float(info.get("apk_mtime", 0)) - self.apk_path.stat().st_mtime) < 2
            )
        except (OSError, ValueError, TypeError):
            return False

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self.state)

    def mark_running(self):
        with self._lock:
            self.state.update(
                {"state": "running", "message": "", "details": "", "started_at": time.time(), "finished_at": 0}
            )

    def _set(self, **kw):
        with self._lock:
            self.state.update(kw)

    def run(self, script_path: Path | None = None) -> tuple:
        script_path = script_path or self.script
        build_log = self.logs_dir / "relay_apk_build.log"
        out_lines: list[str] = []
        code = "ERR_RELAY_APK_BUILD_EXCEPTION"
        ok = False
        try:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            env = os.environ.copy()
            env["PYTHONNOUSERSITE"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            with open(build_log, "w", encoding="utf-8") as log_f:
                proc = subprocess.Popen(
                    [self._python_cli(), "-u", str(script_path), "--bootstrap-sdk", "--embed-token"],
                    cwd=str(self.base_dir),
                    env=env,
                    shell=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=NO_WINDOW,
                )
                for line in proc.stdout:
                    line_str = line.rstrip()
                    log_f.write(line_str + "\n")
                    log_f.flush()
                    if line_str.strip():
                        out_lines.append(line_str.strip())
                        self._log(line_str.strip())
                        self._set(message=line_str.strip()[-300:])
                proc.wait()
            ok = proc.returncode == 0
            code = "" if ok else f"ERR_RELAY_APK_BUILD_{proc.returncode}"
            if ok:
                self._log("PC_Control_Relay.apk build completed successfully.")
                self._set(message="APK ретранслятора собран и подписан")
                try:
                    self.info_file.write_text(
                        json.dumps(
                            {
                                "fingerprint": relay_apk_fingerprint(self._load_config(), self.base_dir),
                                "apk_mtime": self.apk_path.stat().st_mtime,
                                "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            }
                        ),
                        encoding="utf-8",
                    )
                except (OSError, ValueError):
                    pass
            else:
                self._log(
                    f"PC_Control_Relay.apk build failed with exit code {proc.returncode}. "
                    "Full log: logs\\relay_apk_build.log"
                )
                err_line = next((l for l in reversed(out_lines) if l.startswith("[ERROR]")), "") or next(
                    (l for l in reversed(out_lines) if "error" in l.lower()), ""
                )
                self._set(
                    message=(err_line or f"Сборка APK ретранслятора завершилась с ошибкой (код {proc.returncode})")[-300:]
                )
        except Exception as e:
            self._log(f"Error during Relay APK build: {e}")
            out_lines.append(str(e))
            self._set(message=str(e))
        details = "\n".join(out_lines[-25:])
        self._set(state="ok" if ok else "failed", details=details, finished_at=time.time())
        return ok, code, details
