"""Run: python -m unittest -v"""
import base64
import json
import os
import threading
import subprocess
import sys
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import ai
from logic import parse_reply, strip_private

HERE = Path(__file__).parent
PORT = 3457


def call(path, body=None, port=PORT, password=None):
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"} if data else {}
    if password:
        headers["Authorization"] = "Basic " + base64.b64encode(f"team:{password}".encode()).decode()
    req = Request(f"http://127.0.0.1:{port}{path}", data, headers)
    try:
        with urlopen(req, timeout=10) as res:
            return res.status, res.read().decode("utf-8")
    except HTTPError as e:
        return e.code, e.read().decode("utf-8")


class Rules(unittest.TestCase):
    def test_replies(self):
        for text, intent in [("1", "safe"), ("2", "help"), ("ہم محفوظ ہیں", "safe"), ("we are not safe", "help"),
                             ("look outside", "unclear")]:
            self.assertEqual(parse_reply(text)["intent"], intent, text)
        self.assertEqual(parse_reply("کھانا چاہیے، ۲۵ خاندان"), {"intent": "help", "needs": ["food"], "families": 25})

    def test_private_numbers_removed(self):
        self.assertNotIn("1234567", strip_private("call 0300 1234567, cnic 35202-1234567-1"))


class FakeGemini(BaseHTTPRequestHandler):
    """Stands in for Google so no key or internet is needed."""
    seen = []
    broken = False
    busy = False

    def log_message(self, *args):
        pass

    def do_POST(self):
        FakeGemini.seen.append((dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        out = {"transcript": "Basti Noor mein 40 ghar, dawai chahiye", "village": "Basti Noor", "intent": "help",
               "families": 40, "needs": ["medical"], "question": ""}
        body = json.dumps({"steps": [{"type": "model_output", "content": [{"type": "text", "text": json.dumps(out)}]}]})
        busy = FakeGemini.seen[-1][1]["model"] == ai.MODEL and FakeGemini.busy
        self.send_response(503 if busy else 429 if FakeGemini.broken else 200)
        self.end_headers()
        self.wfile.write(body.encode())


class AI(unittest.TestCase):
    def test_reading_and_fallback(self):
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeGemini)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake.shutdown)
        ai.URL = f"http://127.0.0.1:{fake.server_port}"
        os.environ["GEMINI_API_KEY"] = "test-key"
        self.addCleanup(os.environ.pop, "GEMINI_API_KEY")

        found = ai.read_message(["Basti Noor"], audio="UklGRg==")
        self.assertEqual((found["village"], found["families"], found["needs"]), ("Basti Noor", 40, ["medical"]))
        headers, body = FakeGemini.seen[-1]
        self.assertEqual({k.lower(): v for k, v in headers.items()}["x-goog-api-key"], "test-key")
        self.assertEqual(body["input"][0]["type"], "audio")
        self.assertFalse(body["store"])

        FakeGemini.busy = True
        self.assertIsNotNone(ai.read_message(["Basti Noor"], text="help"))
        self.assertEqual(ai.used_model, ai.BACKUPS[0])
        FakeGemini.busy = False

        FakeGemini.broken = True
        self.assertIsNone(ai.read_message(["Basti Noor"], text="help"))


class Hosted(unittest.TestCase):
    def test_one_port_with_password(self):
        port = PORT + 7
        env = {**os.environ, "PORT": str(port), "DASHBOARD_PASSWORD": "test-only-pass", "PUBLIC_URL": "https://example.test",
               "GEMINI_API_KEY": "bad", "GEMINI_URL": "http://127.0.0.1:9",
               "STATE_FILE": str(Path(tempfile.gettempdir()) / f"dastaras-hosted-{os.getpid()}.json")}
        server = subprocess.Popen([sys.executable, str(HERE / "app.py"), "--hosted"], env=env, stdout=subprocess.PIPE, cwd=HERE)
        self.addCleanup(server.wait)
        self.addCleanup(server.stdout.close)
        self.addCleanup(server.kill)
        server.stdout.readline()
        time.sleep(0.5)
        for path in ["/", "/start", "/reply", "/volunteer"]:
            self.assertEqual(call(path, port=port)[0], 200, path)
        self.assertEqual(call("/app", port=port)[0], 401)
        status, body = call("/api/state", port=port, password="test-only-pass")
        self.assertEqual((status, json.loads(body)["startUrl"]), (200, "https://example.test/"))


class Flow(unittest.TestCase):
    def test_full_flow(self):
        ai.KEY_FILE = HERE / "no-such-file"
        env = {**os.environ, "GEMINI_API_KEY": "bad", "GEMINI_URL": "http://127.0.0.1:9", "PORT": str(PORT), "SPEED": "0.02", "TUNNEL": "off", "PIN": "4321", "DASHBOARD_PASSWORD": "test-only-pass",
               "STATE_FILE": str(Path(tempfile.gettempdir()) / f"dastaras-py-{os.getpid()}.json")}
        server = subprocess.Popen([sys.executable, str(HERE / "app.py"), "--public"], env=env,
                                  stdout=subprocess.PIPE, cwd=HERE)
        self.addCleanup(server.wait)
        self.addCleanup(server.stdout.close)
        self.addCleanup(server.kill)
        server.stdout.readline()
        state = lambda: json.loads(call("/api/state")[1])
        village = lambda i: next(v for v in state()["villages"] if v["id"] == i)

        call("/api/reset", {})
        # A village can ask for help before anyone checks on it, and the check-in keeps that.
        self.assertEqual(call("/api/reply", {"text": "help food"})[0], 200)
        self.assertEqual((state()["phase"], village("noor")["status"]), ("ready", "help"))
        call("/api/checkins", {})
        self.assertEqual(village("noor")["status"], "help")
        # AI unreachable: a voice note alone is refused, but what was tapped with it still arrives.
        voice = {"audio": "UklGRg==", "mime": "audio/webm"}
        self.assertEqual(call("/api/reply", voice)[0], 503)
        self.assertTrue(json.loads(call("/api/reply", {**voice, "text": "help water"})[1])["voiceLost"])
        self.assertIn("water", village("noor")["needs"])
        self.assertEqual(village("noor")["question"], "How many families need help?")
        call("/api/reply", {"text": "40"})
        self.assertEqual(village("noor")["needFamilies"], 40)
        time.sleep(1.6)
        s = state()
        self.assertEqual([v["id"] for v in s["villages"] if v["status"] == "silent"], ["kot", "rehman"])
        self.assertEqual(s["priorities"][0]["id"], "kot")

        # A neighbour's worry puts even a "safe" village back on the list for a visit.
        self.assertEqual(call("/api/neighbour", {"id": "noor"}, PORT + 1)[0], 400)
        self.assertEqual(call("/api/neighbour", {"id": "sher"}, PORT + 1)[0], 200)
        self.assertIn("Basti Noor is worried about them", next(p for p in state()["priorities"] if p["id"] == "sher")["why"])
        call("/api/approve", {"id": "sher"})
        self.assertEqual(village("sher")["task"]["type"], "check")
        call("/api/result", {"id": "sher", "result": "safe"})
        self.assertNotIn("sher", [p["id"] for p in state()["priorities"]])

        # More families than the village has: held until the coordinator decides.
        call("/api/reply", {"text": "help food 500 families"})
        self.assertEqual((village("noor")["needFamilies"], village("noor")["check"]["reported"]), (40, 500))
        call("/api/check", {"id": "noor", "accept": False})
        self.assertEqual((village("noor")["needFamilies"], village("noor")["check"]), (40, None))
        self.assertTrue(all(0 <= p["score"] <= 100 for p in state()["priorities"]))

        # A villager picks their own village from the list; an unknown one is refused.
        self.assertEqual(len(json.loads(call("/api/phone", port=PORT + 1)[1])["villages"]), 14)
        self.assertEqual(call("/api/reply", {"text": "help water", "village": "mohri"}, PORT + 1)[0], 200)
        self.assertEqual((village("mohri")["status"], village("mohri")["message"]), ("help", "help water"))
        self.assertIn("question", call("/api/phone?village=mohri", port=PORT + 1)[1])
        self.assertEqual(call("/api/reply", {"text": "1", "village": "nowhere"}, PORT + 1)[0], 400)

        call("/api/approve", {"id": "kot"})
        outside = PORT + 1
        self.assertEqual(call("/api/tasks", {"pin": "0000"}, outside)[0], 401)
        self.assertIn("Kot Sabzal", call("/api/tasks", {"pin": "4321"}, outside)[1])
        self.assertEqual(call("/api/report", {"pin": "4321", "id": "kot", "result": "help"}, outside)[0], 200)
        self.assertEqual(village("kot")["status"], "help")
        self.assertIn("Kot Sabzal", call("/report.csv")[1])

        # Volunteer report: draft first, then send. With the AI unreachable, rules read the text.
        self.assertEqual(call("/api/understand", {"pin": "0000", "text": "x"}, outside)[0], 401)
        draft = json.loads(call("/api/understand", {"pin": "4321", "text": "Sher Garh needs food, 12 families"}, outside)[1])
        self.assertEqual((draft["village_id"], draft["families"], draft["by"]), ("sher", 12, "rules"))
        self.assertEqual(call("/api/understand", {"pin": "4321", "audio": "UklGRg=="}, outside)[0], 503)
        self.assertEqual(call("/api/field_report", {"pin": "4321", **draft}, outside)[0], 200)
        self.assertEqual((village("sher")["status"], village("sher")["needFamilies"]), ("help", 12))

        for path in ["/", "/reply", "/volunteer"]:
            self.assertEqual(call(path, port=outside)[0], 200, path)
        for path in ["/app", "/api/state", "/report.csv", "/qr.svg"]:
            self.assertEqual(call(path, port=outside)[0], 401, path)
            self.assertEqual(call(path, port=outside, password="wrong")[0], 401, path)
            self.assertEqual(call(path, port=outside, password="test-only-pass")[0], 200, path)
        self.assertEqual(call("/api/reset", {}, outside)[0], 401)
        self.assertEqual(call("/api/reset", {}, outside, "test-only-pass")[0], 200)
        self.assertEqual(call("/state.json", port=outside, password="test-only-pass")[0], 404)
        for _ in range(10):
            call("/app", port=outside, password="guess")
        self.assertEqual(call("/app", port=outside, password="test-only-pass")[0], 429)
