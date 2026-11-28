"""
tests/test_player.py
Новый движок медиаплеера (modules/player.py + modules/player_helper.py) без настоящего
tools/media_helper.exe: helper подменяется заглушкой, сообщения helper'а подаются в
MediaHelper._handle как из stdout.
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

# Запуск без pytest (python -m unittest): данные — во временной папке, не в рабочих настройках
os.environ.setdefault("PC_CONTROL_DATA_DIR", tempfile.mkdtemp(prefix="pcc_player_test_"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flask import Flask  # noqa: E402

import modules.media_history as mh
import modules.player as player
from modules.player_helper import MediaHelper


class FakeHelper(MediaHelper):
    """MediaHelper без процесса: запросы записываются, ответы задаёт тест."""

    def __init__(self):
        super().__init__("media_helper.exe", 5017)
        self.running = True
        self.requests = []
        self.replies = {}  # action/cmd -> dict | callable(payload) -> dict

    def request(self, payload, timeout=4.0):
        self.requests.append(payload)
        key = payload.get("cmd")
        if key == "ytm":
            key = "ytm:" + str(payload["payload"].get("action"))
        r = self.replies.get(key, {"ok": True, "message": "ok"})
        return r(payload) if callable(r) else dict(r)

    # удобные «сообщения helper'а»
    def ytm_state(self, **st):
        base = {"status": "playing", "title": "Song", "artist": "Artist", "position": 30, "duration": 180,
                "video_id": "AAAAAAAAAAA", "queue_current_index": 0, "volume": 40, "muted": False}
        base.update(st)
        self._handle({"type": "ytm", "state": base})

    def gsmtc_state(self, **st):
        base = {"type": "gsmtc", "available": True, "app_id": "Spotify.exe", "status": "playing", "title": "Win song",
                "artist": "Win artist", "duration": 200, "position": 10, "volume": 50, "muted": False, "volume_ok": True,
                "modes": {}}
        base.update(st)
        self._handle(base)


class PlayerTestBase(unittest.TestCase):
    def setUp(self):
        self.helper = FakeHelper()
        self.helper.add_listener(player._on_state_change)  # как в select_media_blueprint()
        self._patches = [
            mock.patch.object(player, "_helper", self.helper),
            mock.patch.object(player, "check_token", lambda *a, **k: True),
            mock.patch.object(player, "log_action", lambda *a, **k: None),
            mock.patch.object(mh, "_save_listening_history_locked_impl", lambda: None),
        ]
        for p in self._patches:
            p.start()
        self._hist_backup = list(mh._listening_history)
        mh._listening_history[:] = []
        player._last_hist_key["key"] = ""
        player._ytm_shuffle["on"] = False
        player._last_active["src"] = ""
        app = Flask(__name__)
        app.register_blueprint(player.player_bp)
        self.client = app.test_client()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        mh._listening_history[:] = self._hist_backup

    def get(self, path):
        r = self.client.get(path)
        return r.status_code, r.get_json()

    def post(self, path, body):
        r = self.client.post(path, data=json.dumps(body), content_type="application/json")
        return r.status_code, r.get_json()


class NowPlayingTests(PlayerTestBase):
    def test_no_player(self):
        code, j = self.get("/media/now")
        self.assertEqual(code, 200)
        self.assertFalse(j["available"])

    def test_ytm_growing_duration_uses_queue_duration(self):
        # Плеер YouTube Music отдаёт растущую длительность, пока трек не загружен: 109.8 вместо 2:53
        self.helper._handle({"type": "ytm", "state": {
            "status": "paused", "title": "SEREBRO", "artist": "x", "position": 17.4, "duration": 109.8,
            "video_id": "CV8_f4rsle4", "queue_current_index": 1,
            "queue": [{"title": "Other", "duration": "3:00", "video_id": "BBBBBBBBBBB"},
                      {"title": "SEREBRO", "duration": "2:53", "video_id": "CV8_f4rsle4"}]}})
        code, j = self.get("/media/now")
        self.assertEqual(j["source"], "youtube-music")
        self.assertEqual(j["duration"], 173.0)

    def test_queue_duration_of_other_track_ignored(self):
        self.helper._handle({"type": "ytm", "state": {
            "status": "paused", "title": "A", "position": 1, "duration": 100, "video_id": "AAAAAAAAAAA",
            "queue_current_index": 0, "queue": [{"title": "B", "duration": "9:00", "video_id": "BBBBBBBBBBB"}]}})
        self.assertEqual(self.get("/media/now")[1]["duration"], 100.0)

    def test_paused_ytm_state_stays_valid_when_tab_is_throttled(self):
        # Фоновая вкладка на паузе присылает состояние раз в минуту — YouTube Music не должен «пропадать»
        self.helper.ytm_state(status="paused")
        self.helper.gsmtc_state(app_id="Chrome", status="paused", title="Song")
        self.helper.ytm_at = time.time() - 60
        self.assertEqual(self.get("/media/now")[1]["source"], "youtube-music")

    def test_stale_playing_ytm_state_falls_back_to_windows(self):
        self.helper.ytm_state(status="playing")
        self.helper.gsmtc_state(app_id="Chrome", status="paused", title="Song")
        self.helper.ytm_at = time.time() - 30
        self.assertEqual(self.get("/media/now")[1]["source"], "windows")

    def test_browser_playing_other_video_wins_over_paused_ytm(self):
        self.helper.ytm_state(status="paused", title="Paused song")
        self.helper.gsmtc_state(app_id="Chrome", status="playing", title="Some YouTube video")
        j = self.get("/media/now")[1]
        self.assertEqual(j["source"], "windows")
        self.assertEqual(j["title"], "Some YouTube video")

    def test_paused_browser_video_stays_target_after_it_played_last(self):
        """QA P-2: video played last → paused → Play/Pause must resume the video, not YouTube Music."""
        player._last_active["src"] = ""
        self.helper.ytm_state(status="paused", title="Paused song")
        self.helper.gsmtc_state(app_id="Chrome", status="playing", title="Some YouTube video")
        self.assertEqual(self.get("/media/now")[1]["source"], "windows")
        self.helper.gsmtc_state(app_id="Chrome", status="paused", title="Some YouTube video")
        self.assertEqual(self.get("/media/now")[1]["source"], "windows")
        # YouTube Music plays again → it becomes the target
        self.helper.ytm_state(status="playing", title="Paused song")
        self.assertEqual(self.get("/media/now")[1]["source"], "youtube-music")
        self.helper.ytm_state(status="paused", title="Paused song")
        self.assertEqual(self.get("/media/now")[1]["source"], "youtube-music")

    def test_browser_session_of_ytm_itself_keeps_ytm(self):
        self.helper.ytm_state(status="paused", title="Song")
        self.helper.gsmtc_state(app_id="Chrome", status="playing", title="Song")
        self.assertEqual(self.get("/media/now")[1]["source"], "youtube-music")

    def test_windows_source(self):
        self.helper.gsmtc_state(volume_ok=False)
        j = self.get("/media/now")[1]
        self.assertEqual(j["source"], "windows")
        self.assertEqual(j["app"], "Spotify")
        self.assertFalse(j["volume_ok"])


class ControlTests(PlayerTestBase):
    def test_seek_validation(self):
        for bad in (None, "abc", True, float("nan")):
            code, _ = self.post("/media/control", {"action": "seek", "position": bad})
            self.assertEqual(code, 400, bad)
        self.assertEqual(self.post("/media/control", {"action": "dance"})[0], 400)

    def test_ytm_command_waits_for_fresh_state(self):
        self.helper.ytm_state(title="Old")

        def reply(_payload):
            # расширение присылает новое состояние вскоре после ответа
            threading.Timer(0.2, lambda: self.helper.ytm_state(title="New", position=0)).start()
            return {"ok": True}

        self.helper.replies["ytm:next"] = reply
        code, _ = self.post("/media/control", {"action": "next"})
        self.assertEqual(code, 200)
        self.assertEqual(self.get("/media/now")[1]["title"], "New")

    def test_wait_returns_quickly_without_extension(self):
        t = time.time()
        self.assertFalse(self.helper.wait_ytm_state(time.time(), timeout=2))
        self.assertLess(time.time() - t, 0.5)

    def test_undelivered_ytm_command_falls_back_to_windows(self):
        self.helper.ytm_state()
        self.helper.replies["ytm:pause"] = {"ok": False, "message": "Вкладка YouTube Music не открыта"}
        code, _ = self.post("/media/control", {"action": "pause"})
        self.assertEqual(code, 200)
        self.assertEqual(self.helper.requests[-1], {"cmd": "control", "action": "pause", "position": None})

    def test_ytm_timeout_does_not_double_execute(self):
        self.helper.ytm_state()
        self.helper.replies["ytm:next"] = {"ok": False, "message": "YouTube Music не ответил"}
        code, _ = self.post("/media/control", {"action": "next"})
        self.assertEqual(code, 400)
        self.assertEqual([r["cmd"] for r in self.helper.requests], ["ytm"])

    def test_volume_falls_back_when_extension_gone(self):
        self.helper.ytm_state()
        self.helper.replies["ytm:volume"] = {"ok": False, "message": "Расширение браузера отключилось"}
        self.helper.replies["volume"] = {"ok": True, "percent": 20, "muted": False, "message": "m"}
        code, j = self.post("/media/volume", {"percent": 20})
        self.assertEqual(code, 200)
        self.assertEqual(j["percent"], 20)


    def test_state_before_result_does_not_wait_full_timeout(self):
        # Вкладка прислала новое состояние раньше, чем дошёл ответ на команду: ждать 0,8 с не нужно
        self.helper.ytm_state(title="Old")

        def reply(_payload):
            time.sleep(0.05)
            self.helper.ytm_state(title="New", position=0)
            return {"ok": True}

        self.helper.replies["ytm:next"] = reply
        t = time.time()
        code, _ = self.post("/media/control", {"action": "next"})
        self.assertEqual(code, 200)
        self.assertLess(time.time() - t, 0.5)
        self.assertEqual(self.get("/media/now")[1]["title"], "New")

    def test_mute_parsed_strictly(self):
        self.helper.replies["volume"] = lambda p: {"ok": True, "percent": 10, "muted": p["mute"], "message": "m"}
        self.helper.gsmtc_state()
        for raw, want in ((True, True), (False, False), (1, True), (0, False), ("true", True), ("false", False),
                          ("Yes", True), ("no", False), ("on", True), ("off", False), ("1", True), ("0", False)):
            code, j = self.post("/media/volume", {"mute": raw})
            self.assertEqual(code, 200, raw)
            self.assertIs(self.helper.requests[-1]["mute"], want, raw)
        n = len(self.helper.requests)
        for bad in ("maybe", "", 2, -1, 0.5, [], {}, "ложь"):
            self.assertEqual(self.post("/media/volume", {"mute": bad})[0], 400, bad)
        self.assertEqual(len(self.helper.requests), n)  # некорректное значение никуда не отправлено

    def test_tab_closed_mid_command_does_not_fall_back(self):
        # Расширение 1.1.2: вкладку закрыли во время команды — она могла выполниться
        self.helper.ytm_state()
        self.helper.replies["ytm:next"] = {"ok": False, "code": "interrupted",
                                           "message": "Вкладка YouTube Music закрылась во время команды"}
        self.assertEqual(self.post("/media/control", {"action": "next"})[0], 400)
        self.assertEqual([r["cmd"] for r in self.helper.requests], ["ytm"])

    def test_not_delivered_code_falls_back(self):
        self.helper.ytm_state()
        self.helper.replies["ytm:pause"] = {"ok": False, "code": "not_delivered", "message": "Вкладка YouTube Music недоступна"}
        self.assertEqual(self.post("/media/control", {"action": "pause"})[0], 200)
        self.assertEqual([r["cmd"] for r in self.helper.requests], ["ytm", "control"])

    def test_old_extension_unavailable_tab_is_not_repeated(self):
        # Старое расширение (без code) отвечало «недоступна» и при закрытии вкладки посреди команды
        self.helper.ytm_state()
        self.helper.replies["ytm:next"] = {"ok": False, "message": "Вкладка YouTube Music недоступна"}
        self.assertEqual(self.post("/media/control", {"action": "next"})[0], 400)
        self.assertEqual([r["cmd"] for r in self.helper.requests], ["ytm"])

    def test_extension_expected_version_matches_manifest(self):
        manifest = json.loads((Path(player.BASE_DIR) / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(self.get("/media/status")[1]["extension_expected_version"], manifest["version"])
        js = (Path(player.BASE_DIR) / "chrome_extension" / "background.js").read_text(encoding="utf-8")
        self.assertIn("code: 'interrupted'", js)
        self.assertIn("code: 'not_delivered'", js)


class QueueTests(PlayerTestBase):
    QUEUE = [{"title": "T0", "artist": "a", "duration": "3:00", "video_id": "AAAAAAAAAAA"},
             {"title": "T1", "artist": "b", "duration": "2:00", "video_id": "BBBBBBBBBBB"}]

    def test_remove_sends_video_id_and_returns_fresh_queue(self):
        self.helper._handle({"type": "ytm", "state": {"status": "paused", "title": "T0", "queue_current_index": 0,
                                                      "queue": list(self.QUEUE)}})

        def reply(_payload):
            threading.Timer(0.3, lambda: self.helper._handle({"type": "ytm", "state": {
                "status": "paused", "title": "T0", "queue_current_index": 0, "queue": self.QUEUE[:1]}})).start()
            return {"ok": True}

        self.helper.replies["ytm:queue_remove"] = reply
        code, j = self.post("/media/queue/remove", {"index": 1, "title": "T1"})  # веб-пульт не шлёт video_id
        self.assertEqual(code, 200, j)
        self.assertEqual(self.helper.requests[-1]["payload"]["video_id"], "BBBBBBBBBBB")
        self.assertEqual(len(j["tracks"]), 1)

    def test_queue_source_generic_label_hidden(self):
        self.helper._handle({"type": "ytm", "state": {"status": "paused", "title": "T0", "queue_current_index": 0,
                                                      "queue_source": "Playing from", "queue": list(self.QUEUE)}})
        self.assertEqual(self.get("/media/queue")[1]["queue_source"], "YouTube Music")

    def test_history_payload_has_no_data_urls(self):
        mh._listening_history[:] = [{"title": "X", "thumbnail": "data:image/png;base64," + "A" * 50000, "ts": 1}]
        r = self.client.get("/media/queue")
        self.assertLess(len(r.data), 5000)
        self.assertEqual(r.get_json()["history"][0]["thumbnail"], "")

    def test_queue_cmd_needs_extension(self):
        code, j = self.post("/media/queue/play", {"index": 0})
        self.assertEqual(code, 400)
        self.assertIn("расширение", j["message"])


class HistoryTests(PlayerTestBase):
    def test_skipped_track_not_recorded(self):
        self.helper.ytm_state(title="Skipped", position=2, duration=180)
        self.assertEqual(mh._listening_history, [])
        self.helper.ytm_state(title="Skipped", position=12, duration=180)
        self.assertEqual([h["title"] for h in mh._listening_history], ["Skipped"])
        self.assertEqual(mh._listening_history[0]["duration"], "3:00")

    def test_ads_and_browser_movies_not_recorded(self):
        self.helper.ytm_state(title="Ad", ad=True, position=15)
        self.helper._handle({"type": "ext", "connected": False})
        self.helper.gsmtc_state(app_id="Chrome", title="Episode 10", duration=1427, position=300)
        self.assertEqual(mh._listening_history, [])

    def test_similar_title_does_not_steal_video_id(self):
        with player._hist_lock:
            mh._record_listening_history_locked_impl(title="Серия 1", video_id="AAAAAAAAAAA", norm_title_fn=player._norm)
            mh._record_listening_history_locked_impl(title="Серия 10", norm_title_fn=player._norm)
        titles = {h["title"]: h["video_id"] for h in mh._listening_history}
        self.assertEqual(titles, {"Серия 1": "AAAAAAAAAAA", "Серия 10": ""})

    def test_sanitize_repairs_wrong_video_ids(self):
        fixed = mh._sanitize_history([
            {"title": "Policy of Truth", "video_id": "M2VBmHOYpV8", "thumbnail": "https://i.ytimg.com/vi/M2VBmHOYpV8/hq720.jpg"},
            {"title": "Never Gonna Give You Up", "video_id": "M2VBmHOYpV8", "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hq.jpg"},
            {"title": "Big in Japan", "video_id": "M2VBmHOYpV8", "thumbnail": "data:image/png;base64,AAAA"},
            {"title": "Policy of Truth", "video_id": "M2VBmHOYpV8", "thumbnail": "https://lh3.googleusercontent.com/x"},
            {"title": ""},
        ])
        self.assertEqual([(h["title"], h["video_id"], h["thumbnail"][:5]) for h in fixed], [
            ("Policy of Truth", "M2VBmHOYpV8", "https"),
            ("Never Gonna Give You Up", "dQw4w9WgXcQ", "https"),
            ("Big in Japan", "", ""),
            ("Policy of Truth", "", "https"),
        ])


class HelperClientTests(unittest.TestCase):
    def test_request_without_process(self):
        h = MediaHelper("nope.exe")
        self.assertFalse(h.request({"cmd": "ping"})["ok"])

    def test_result_routing_and_ext_disconnect(self):
        h = MediaHelper("nope.exe")
        h._handle({"type": "ytm", "state": {"title": "A", "queue": [{"title": "A"}]}})
        self.assertTrue(h.snapshot()["ext_connected"])
        self.assertEqual(len(h.snapshot()["ytm_queue"]), 1)
        h._handle({"type": "ext", "connected": False})
        self.assertIsNone(h.snapshot()["ytm"])
        h._handle({"type": "result", "id": "junk"})  # не падает

    def test_watchdog_kills_stalled_helper(self):
        h = MediaHelper("nope.exe")
        proc = mock.Mock()
        h._proc, h.running, h._last_msg_at = proc, True, time.time() - 100
        with mock.patch("modules.player_helper.time.sleep", side_effect=[None, StopIteration]):
            with self.assertRaises(StopIteration):
                h._watchdog()
        proc.kill.assert_called_once()


class NoDoubleExecutionTests(PlayerTestBase):
    """QA: тайм-аут команды расширению не должен приводить к повторному запуску того же трека."""

    def test_history_play_timeout_does_not_open_browser(self):
        self.helper.ytm_state(status="paused", queue=[{"title": "Song", "video_id": "AAAAAAAAAAA"}])
        self.helper.replies["ytm:queue_play"] = {"ok": False, "message": "Плеер не ответил вовремя"}
        with mock.patch.object(player, "_open_in_browser") as ob:
            code, _ = self.post("/media/history/play", {"title": "Song", "video_id": "AAAAAAAAAAA"})
        self.assertEqual(code, 400)
        ob.assert_not_called()
        self.assertNotIn("ytm:add", [("ytm:" + str(r["payload"].get("action"))) for r in self.helper.requests if r.get("cmd") == "ytm"])

    def test_queue_add_play_timeout_does_not_open_browser(self):
        self.helper.ytm_state(status="paused")
        self.helper.replies["ytm:add"] = {"ok": False, "message": "Плеер не ответил вовремя"}
        with mock.patch.object(player, "_open_in_browser") as ob:
            code, _ = self.post("/media/queue/add", {"video_id": "BBBBBBBBBBB", "title": "X", "play_now": True})
        self.assertEqual(code, 400)
        ob.assert_not_called()

    def test_queue_add_play_tab_missing_opens_browser(self):
        self.helper.ytm_state(status="paused")
        self.helper.replies["ytm:add"] = {"ok": False, "message": "Вкладка YouTube Music не открыта"}
        with mock.patch.object(player, "_open_in_browser", return_value=True) as ob:
            code, _ = self.post("/media/queue/add", {"video_id": "BBBBBBBBBBB", "title": "X", "play_now": True})
        self.assertEqual(code, 200)
        ob.assert_called_once()

    def test_malformed_tab_state_is_not_500(self):
        self.helper._handle({"type": "ytm", "state": {"status": "playing", "title": "T", "duration": "zz",
                                                      "position": None, "queue_current_index": "x",
                                                      "queue": ["str", None, 5, {"title": "Ok", "duration": "1:00"}]}})
        for path in ("/media/now", "/media/queue"):
            self.assertEqual(self.get(path)[0], 200, path)
        self.assertEqual(len(self.helper.ytm_queue), 1)

    def test_junk_volume_from_page_is_not_500(self):
        self.helper.ytm_state(volume="abc")
        code, j = self.get("/media/now")
        self.assertEqual(code, 200)
        self.assertEqual(j["volume"], 100)


class MultiServiceExtensionTests(PlayerTestBase):
    """Мультисервисное расширение: Spotify, Яндекс Музыка, VK, YouTube, Twitch и безопасность URL."""

    def test_spotify_state_reports_service_and_shuffle(self):
        self.helper.ytm_state(
            service="spotify",
            service_name="Spotify",
            title="Blinding Lights",
            artist="The Weeknd",
            shuffle=True,
            repeat="none",
            liked=True,
            queue=[{"title": "Blinding Lights", "artist": "The Weeknd", "duration": "3:20"}],
            queue_current_index=0,
        )
        code, j = self.get("/media/now")
        self.assertEqual(code, 200)
        self.assertEqual(j["source"], "spotify")
        self.assertEqual(j["service"], "spotify")
        self.assertEqual(j["app"], "Spotify")
        self.assertEqual(j["mode"], "shuffle")
        self.assertIs(j["liked"], True)
        qcode, qj = self.get("/media/queue")
        self.assertEqual(qcode, 200)
        self.assertEqual(qj["queue_source"], "Spotify")
        self.assertEqual(qj["service"], "spotify")

    def test_yandex_music_volume_and_mode_messages_use_service_name(self):
        self.helper.ytm_state(service="yandex-music", service_name="Яндекс Музыка", title="Track")
        self.helper.replies["ytm:volume"] = {"ok": True, "percent": 65, "muted": False}
        code, j = self.post("/media/volume", {"percent": 65})
        self.assertEqual(code, 200)
        self.assertIn("Яндекс Музыка", j["message"])
        code2, j2 = self.post("/media/mode", {"mode": "repeat"})
        self.assertEqual(code2, 200)
        self.assertEqual(j2["backend"], "yandex-music")
        self.assertIn("Яндекс Музыка", j2["message"])

    def test_like_action_routed_to_extension(self):
        self.helper.ytm_state(service="vk-music", service_name="VK Музыка", title="Track")
        code, j = self.post("/media/control", {"action": "like"})
        self.assertEqual(code, 200)
        self.assertEqual(self.helper.requests[-1]["payload"]["action"], "like")

    def test_twitch_live_and_long_youtube_video_not_recorded_in_history(self):
        self.helper.ytm_state(service="twitch", service_name="Twitch", title="Live Stream", is_live=True, position=60, duration=0)
        self.assertEqual(mh._listening_history, [])
        self.helper.ytm_state(service="youtube", service_name="YouTube", title="2h Podcast", position=120, duration=7200)
        self.assertEqual(mh._listening_history, [])
        self.helper.ytm_state(service="spotify", service_name="Spotify", title="Real Song", position=25, duration=210)
        self.assertEqual([h["title"] for h in mh._listening_history], ["Real Song"])

    def test_unsafe_thumbnail_urls_stripped(self):
        self.helper.ytm_state(
            service="web",
            service_name="example.com",
            title="Track",
            thumbnail="javascript:alert(1)",
            queue=[{"title": "T1", "thumbnail": "javascript:alert(2)"}],
        )
        self.assertEqual(self.get("/media/now")[1]["thumbnail"], "")
        self.assertEqual(self.get("/media/queue")[1]["tracks"][0]["thumbnail"], "")

    def test_extension_manifest_multiservice_and_utf8(self):
        ext_dir = Path(player.BASE_DIR) / "chrome_extension"
        manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("РЈР", manifest["description"])
        self.assertNotIn("вЂ", manifest["name"])
        matches = manifest["content_scripts"][0]["matches"]
        for expected in (
            "https://music.youtube.com/*",
            "https://open.spotify.com/*",
            "https://music.yandex.ru/*",
            "https://vk.com/*",
            "https://soundcloud.com/*",
            "https://www.deezer.com/*",
            "https://music.apple.com/*",
            "https://listen.tidal.com/*",
            "https://www.twitch.tv/*",
        ):
            self.assertIn(expected, matches)
        for fname in ("adapters.js", "page.js", "content.js", "background.js", "popup.js", "popup.html"):
            self.assertTrue((ext_dir / fname).exists(), fname)


if __name__ == "__main__":
    unittest.main()
