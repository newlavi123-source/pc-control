"""Run isolated regression tests; hardware and installer acceptance are separate."""
import os
from pathlib import Path
import subprocess
import sys

BASE = Path(__file__).resolve().parents[1]
EXCLUDED = ("test_batch_*", "*real_e2e*", "*latency_under_stream*", "*installer*", "*uninstall*")

if __name__ == "__main__":
    env = dict(os.environ, PC_CONTROL_TEST_MODE="1", PYTHONIOENCODING="utf-8")
    args = [sys.executable, "-m", "pytest", "tests", "-q", "--tb=short"]
    args.extend("--ignore-glob=" + pattern for pattern in EXCLUDED)
    if env.get("CI"):
        # Hosted runners do not have a supported interactive desktop/capture device.
        args.append("--ignore=tests/test_screen_streaming_v2.py")
    raise SystemExit(subprocess.call(args + sys.argv[1:], cwd=BASE, env=env))
