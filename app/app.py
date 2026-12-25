"""Dastaras AI. Run: python app.py   (add --public so any phone can reply, --hosted on a web host). Standard library only."""
import base64
import csv
import io
import gzip
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import ai
from logic import parse_reply, priority_list, strip_private
from qr import qr_svg

HERE = Path(__file__).parent
PORT = int(os.environ.get("PORT", 3000))  # --port N overrides
if "--port" in sys.argv:
    PORT = int(sys.argv[sys.argv.index("--port") + 1])
PUBLIC_PORT = int(os.environ.get("PUBLIC_PORT", PORT + 1))
WINDOW = float(os.environ.get("WINDOW_SECONDS", 60))
SPEED = float(os.environ.get("SPEED", 1))  # tests use a small value
STATE_FILE = Path(os.environ.get("STATE_FILE", HERE / "state.json"))
PIN = os.environ.get("PIN") or f"{secrets.randbelow(10000):04d}"  # volunteer code, new each start
PASSWORD_FILE = HERE / "dashboard_password.txt"
# Coordinator pages and actions; on the internet side they need the dashboard password.
ADMIN_ROUTES = {"GET /app", "GET /qr.svg", "GET /report.csv", "GET /api/state", "POST /api/checkins",
                "POST /api/close", "POST /api/approve", "POST /api/check", "POST /api/result", "POST /api/reset"}
wrong_passwords = []
LIVE_ID = "noor"  # used when a phone does not say which village it is

# The only things reachable from the internet side.
PHONE_ROUTES = {"GET /reply", "GET /api/phone", "POST /api/reply",
                "GET /volunteer", "POST /api/tasks", "POST /api/report",
                "POST /api/understand", "POST /api/field_report", "POST /api/neighbour"}

# Invented villages. x/y are positions on the schematic map.
VILLAGES = [
    ("noor", "Basti Noor", 455, 240, 60, True), ("kot", "Kot Sabzal", 520, 345, 85, True),
    ("rehman", "Chak Rehman", 385, 455, 40, True), ("sher", "Sher Garh", 390, 135, 70, True),
    ("mohri", "Mohri Wala", 560, 165, 45, True), ("pir", "Pir Jo Goth", 615, 285, 90, True),
    ("lal", "Lal Bakhsh", 610, 405, 55, True), ("jhok", "Jhok Mitha", 490, 425, 35, True),
    ("dera", "Dera Kalan", 310, 250, 65, True), ("nai", "Nai Abadi", 300, 355, 50, True),
    ("tibba", "Tibba Faiz", 655, 505, 30, True), ("bela", "Bela Sharif", 340, 45, 75, True),
    ("ucha", "Ucha Tibba", 120, 130, 40, False), ("roshan", "Roshan Pur", 810, 190, 55, False),
]
# Scripted replies (seconds after check-in). Kot Sabzal and Chak Rehman never answer.
SCRIPT = [
    (2, "sher", "1"), (3, "mohri", "pani ghar mein aa gaya, khana chahiye, 30 families"),
    (5, "dera", "ہم محفوظ ہیں"), (6, "pir", "need drinking water and doctor, 55 families"),
    (7, "jhok", "madad chahiye, khema aur ration"), (8, "nai", "theek hain"), (9, "bela", "we are safe"),
    (11, "jhok", "20 families"), (12, "lal", "کھانا چاہیے، 25 خاندان"), (13, "tibba", "1"),
]

lock = threading.RLock()
timers = []
recent_replies, wrong_pins, recent_ai = [], [], []
public_url = None
tunnel = None


def fresh_state():
    return {"phase": "ready", "deadline": None, "log": [], "villages": [
        {"id": i, "name": n, "x": x, "y": y, "families": f, "flooded": fl, "status": "idle", "needs": [],
         "needFamilies": None, "helpReported": False, "message": "", "question": "", "task": None,
         "history": [], "lastAid": "dry rations yesterday" if i == "mohri" else None}
        for i, n, x, y, f, fl in VILLAGES]}


try:
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
except (OSError, ValueError):
    state = fresh_state()


def dashboard_password():
    """From the environment or a private file; a random one is created on first use."""
    value = os.environ.get("DASHBOARD_PASSWORD", "")
    if not value and PASSWORD_FILE.exists():
        value = PASSWORD_FILE.read_text(encoding="utf-8-sig")
    if not value.strip():
        value = secrets.token_urlsafe(9)
        PASSWORD_FILE.write_text(value, encoding="utf-8")
    return value.strip()


def find(vid):
    return next((v for v in state["villages"] if v["id"] == vid), None)


def save():
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def log(text, village=None):
    now = int(time.time() * 1000)
    state["log"].insert(0, {"at": now, "text": text})
    del state["log"][60:]
    if village:
        village["history"].append({"at": now, "text": text})


def names():
    return [v["name"] for v in state["villages"]]


def read(raw):
    """AI reading when available, fixed rules otherwise. Call without holding the lock."""
    rules = {**parse_reply(raw), "by": "rules"}
    found = ai.read_message(names(), text=strip_private(raw)) if raw.strip() not in ("1", "2") else None
    if not found:
        return rules
    # If either reader sees a call for help, treat it as one.
    intent = "help" if "help" in (rules["intent"], found["intent"]) else found["intent"]
    return {"intent": intent, "needs": found["needs"], "families": found["families"] or rules["families"], "by": "AI"}


def read_voice(text, audio, mime):
    """A villager's voice note, plus anything they tapped or typed. Returns (words heard, reading or None)."""
    found = ai.read_message(names(), audio=audio, mime=mime)
    if not found:
        return "", None
    heard = strip_private(found["transcript"])
    rules = parse_reply(f"{text} {heard}")
    intent = "help" if "help" in (rules["intent"], found["intent"]) else found["intent"]
    needs = list(dict.fromkeys(found["needs"] + parse_reply(text)["needs"]))
    families = parse_reply(text)["families"] or found["families"] or rules["families"]
    return heard, {"intent": intent, "needs": needs, "families": families, "by": "AI"}


def field_draft(text, audio="", mime="audio/wav"):
    """A volunteer's report turned into a form for them to check before sending."""
    found = ai.read_message(names(), text=strip_private(text), audio=audio, mime=mime)
    if found:
        message, by = found["transcript"] or text, "AI"
    elif audio:
        return None
    else:
        found, message, by = {**parse_reply(text), "village": "", "question": ""}, text, "rules"
    wanted = (found["village"] or "").lower()
    village = next((v for v in state["villages"] if v["name"].lower() == wanted), None) or \
        next((v for v in state["villages"] if v["name"].lower() in message.lower()), None)
    return {"message": strip_private(message), "village_id": village["id"] if village else "",
            "intent": found["intent"], "families": found["families"], "needs": found["needs"],
            "question": found["question"], "by": by}


def set_families(v, n):
    """A count that doesn't add up is held for the coordinator instead of being trusted."""
    before = v["needFamilies"]
    if n > v["families"] or (before and n >= before * 2):
        v["check"] = {"reported": n, "current": before}
        log(f'{v["name"]}: "{n} families" held for a person to check', v)
    else:
        v["needFamilies"], v["check"] = n, None


def settle_check(vid, accept):
    v = find(vid)
    if not v or not v.get("check"):
        return
    if accept:
        v["needFamilies"] = v["check"]["reported"]
    log(f'Coordinator {"accepted" if accept else "rejected"} the count of {v["check"]["reported"]} families for {v["name"]}', v)
    v["check"] = None
    save()


def apply_report(data):
    v = find(data.get("village_id"))
    intent, families = data.get("intent"), data.get("families")
    if not v or intent not in ("help", "safe"):
        return False
    needs = [n for n in data.get("needs") or [] if n in ai.NEEDS]
    v["message"] = strip_private(data.get("message")) or f"Volunteer: {intent}"
    v["concern"] = ""
    log(f'{v["name"]} (volunteer report): "{v["message"]}"', v)
    if intent == "safe":
        v.update(status="safe", needs=[], needFamilies=None, task=None, question="", check=None)
    else:
        if v["status"] != "assigned":
            v["status"] = "help"
        v.update(helpReported=True, needs=needs, question="")
        if isinstance(families, int) and 0 < families < 10000:
            set_families(v, families)
    save()
    return True


def receive(v, raw, source, p=None):
    message = strip_private(raw)
    p = p or {**parse_reply(raw), "by": "rules"}
    count = v["question"] and re.fullmatch(r"\s*(\d{1,4})\s*(families|family)?\s*", message, re.I)
    v["message"] = message
    v["concern"] = ""
    log(f'{v["name"]} ({source}, read by {p["by"]}): "{message}"', v)
    if count:
        v["question"] = ""
        set_families(v, int(count.group(1)))
    elif p["intent"] == "unclear":
        v["question"] = "Please reply 1 if you are safe, or 2 if you need help."
        if v["status"] in ("idle", "waiting", "silent"):
            v["status"] = "help"
        log(f"Unclear reply from {v['name']}: asked again", v)
    elif p["intent"] == "safe":
        v.update(status="safe", question="", needs=[], needFamilies=None, task=None, check=None)
    else:
        if v["status"] != "assigned":
            v["status"] = "help"
        v["helpReported"] = True
        v["needs"] += [n for n in p["needs"] if n not in v["needs"]]
        if p["families"]:
            set_families(v, p["families"])
        v["question"] = "" if v["needFamilies"] or v.get("check") else "How many families need help?"
        if v["question"]:
            log(f"Asked {v['name']}: {v['question']}", v)
    save()


def neighbour_report(reporter, v):
    """Someone says a nearby village may be in danger. It goes on the list to be checked."""
    log(f'{reporter["name"]} is worried about {v["name"]} (neighbour report)', v)
    if v["status"] not in ("help", "assigned"):  # already being dealt with
        v["concern"] = reporter["name"]
    save()


def close_window():
    with lock:
        if state["phase"] != "waiting":
            return
        state["phase"] = "closed"
        for v in state["villages"]:
            if v["status"] == "waiting":
                v["status"] = "silent"
                log(f"No reply from {v['name']}: marked silent", v)
        save()


def later(seconds, fn):
    t = threading.Timer(seconds * SPEED, fn)
    t.daemon = True
    timers.append(t)
    t.start()


def scripted(vid, text, batch):
    with lock:
        if batch is state:  # ignore timers left over from before a reset
            receive(find(vid), text, "simulated reply")


def send_checkins():
    if state["phase"] != "ready":
        return
    state["phase"] = "waiting"
    state["deadline"] = time.time() + WINDOW * SPEED
    for v in state["villages"]:
        if v["flooded"] and v["status"] == "idle":
            v["status"] = "waiting"
            v["history"].append({"at": int(time.time() * 1000), "text": "Check-in sent (simulated SMS)"})
    log("Check-in sent to every village in the flood area (simulated SMS)")
    batch = state
    for at, vid, text in SCRIPT:
        later(at, lambda vid=vid, text=text: scripted(vid, text, batch))
    later(WINDOW, close_window)
    save()


def approve(vid):
    v = find(vid)
    if not v or not (v["status"] in ("silent", "help") or v.get("concern")):
        return
    kind = "delivery" if v["status"] == "help" else "check"
    names = ["Volunteer A", "Volunteer B", "Volunteer C"]
    v["task"] = {"type": kind, "volunteer": names[sum(1 for x in state["villages"] if x["task"]) % 3]}
    v["status"] = "assigned"
    log(f"Coordinator approved a {kind} for {v['name']} ({v['task']['volunteer']})", v)
    save()


def record_result(vid, result):
    v = find(vid)
    words = {"safe": "confirmed safe", "help": "needs help", "delivered": "aid delivered"}
    if not v or v["status"] != "assigned" or result not in words:
        return False
    if result == "help":
        v.update(status="help", helpReported=True, needFamilies=v["needFamilies"] or v["families"])
    else:
        if result == "delivered":
            v["lastAid"] = f"{', '.join(v['needs']) or 'aid'} today"
        v.update(status="safe", needs=[], check=None)
    v.update(task=None, question="", concern="")
    log(f"{v['name']}: volunteer reports {words[result]}", v)
    save()
    return True


def reset():
    global state
    for t in timers:
        t.cancel()
    timers.clear()
    state = fresh_state()
    save()


def report_csv():
    def safe(value):  # stop spreadsheet apps running a message as a formula
        s = str(value)
        return "'" + s if s[:1] in "=+-@" else s

    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Village", "Families", "In flood area", "Status", "Needs", "Families affected", "Last message", "Volunteer"])
    for v in state["villages"]:
        w.writerow(map(safe, [v["name"], v["families"], "yes" if v["flooded"] else "no", v["status"],
                              " ".join(v["needs"]), v["needFamilies"] or "", v["message"],
                              v["task"]["volunteer"] if v["task"] else ""]))
    return "\ufeff" + out.getvalue()


def lan_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing; only picks the outgoing adapter
            return s.getsockname()[0]
        except OSError:
            return "localhost"


def base_url():
    return public_url or f"http://{os.environ.get('PHONE_HOST') or lan_address()}:{PORT}"


class Handler(BaseHTTPRequestHandler):
    from_internet = False
    timeout = 20

    def log_message(self, *args):
        pass

    def send(self, code, body, kind="application/json", extra=None):
        data = (json.dumps(body, ensure_ascii=False) if kind == "application/json" else body).encode()
        small = len(data) > 800 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if small:
            data = gzip.compress(data, 6)
        self.send_response(code)
        if small:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def page(self, name):
        self.send(200, (HERE / "static" / name).read_text(encoding="utf-8"), "text/html")

    def is_local(self):
        """Coordinator screens and actions work only on this computer."""
        host = (self.headers.get("Host") or "").split(":")[0]
        # Internet traffic also arrives from 127.0.0.1 through the tunnel, so it is never "local".
        return not self.from_internet and self.client_address[0] == "127.0.0.1" and host in ("localhost", "127.0.0.1")

    def signed_in(self):
        """Browser sign-in box. Any user name; the password must match."""
        given = self.headers.get("Authorization") or ""
        now = time.time()
        wrong_passwords[:] = [t for t in wrong_passwords if now - t < 60]
        if len(wrong_passwords) >= 10:
            self.send(429, {"error": "Too many wrong passwords. Wait a minute."})
            return False
        if given.startswith("Basic "):
            try:
                password = base64.b64decode(given[6:]).decode().split(":", 1)[1]
            except (ValueError, IndexError):
                password = ""
            if secrets.compare_digest(password.encode(), dashboard_password().encode()):
                return True
            wrong_passwords.append(now)
        self.send(401, {"error": "Password needed."},
                  extra={"WWW-Authenticate": 'Basic realm="Dastaras coordinator", charset="UTF-8"'})
        return False

    def do_GET(self):
        self.route({})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            limit = 2_500_000 if urlsplit(self.path).path in ("/api/understand", "/api/reply") else 4000
            if not 0 <= length <= limit:
                return self.send(413, {"error": "Too large"})
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.send(400, {"error": "Bad request"})
        # Requiring JSON stops other websites posting to this app from a browser.
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self.send(415, {"error": "JSON only"})
        self.route(data)

    def route(self, data):
        route = f"{self.command} {urlsplit(self.path).path}"
        if route == "GET /start" or (self.from_internet and route == "GET /"):
            return self.page("start.html")
        self.authed = False
        if self.from_internet and route not in PHONE_ROUTES:
            if route not in ADMIN_ROUTES:
                return self.send(404, {"error": "Not found"})
            with lock:
                self.authed = self.signed_in()
            if not self.authed:
                return
        if route == "POST /api/reply":  # these two may call the AI, so they lock only around state
            return self.reply(data)
        if route == "POST /api/understand":
            return self.understand(data)
        with lock:
            self.answer(route, data)

    def pin_ok(self, data):
        now = time.time()
        wrong_pins[:] = [t for t in wrong_pins if now - t < 60]
        if len(wrong_pins) >= 10:
            self.send(429, {"error": "Too many wrong codes. Wait a minute."})
        elif str(data.get("pin")) != PIN:
            wrong_pins.append(now)
            self.send(401, {"error": "Wrong volunteer code."})
        else:
            return True
        return False

    def reply(self, data):
        text = str(data.get("text") or "")[:600]
        audio, mime = str(data.get("audio") or ""), str(data.get("mime") or "")
        vid = str(data.get("village") or LIVE_ID)
        with lock:
            if not find(vid):
                return self.send(400, {"error": "Choose your village from the list."})
            if audio and mime not in ai.AUDIO_TYPES:
                return self.send(400, {"error": "That voice note format is not supported. Please type."})
            if not (text.strip() or audio):
                return self.send(400, {"error": "Empty message"})
            now = time.time()
            recent_replies[:] = [t for t in recent_replies if now - t < 60]
            if len(recent_replies) >= 30:
                return self.send(429, {"error": "Too many replies. Wait a minute."})
            if audio:
                recent_ai[:] = [t for t in recent_ai if now - t < 60]
                if len(recent_ai) >= 15:
                    return self.send(429, {"error": "Too many voice notes. Wait a minute or type."})
                recent_ai.append(now)
            recent_replies.append(now)
            batch = state
        heard, parsed = read_voice(text, audio, mime) if audio else ("", None)
        lost = bool(audio) and not parsed
        if lost and not text.strip():
            return self.send(503, {"error": "Your voice note could not be read. Tap a need or type, then press Send."})
        if parsed:
            text = f"{text} {heard}".strip()
        else:
            parsed = read(text)
        with lock:
            if batch is not state:
                return self.send(409, {"error": "The demo was reset. Send again."})
            receive(find(vid), text, "live phone", parsed)
            return self.send(200, {"question": find(vid)["question"], "heard": heard, "voiceLost": lost})

    def understand(self, data):
        text = str(data.get("text") or "")[:600]
        audio, mime = str(data.get("audio") or ""), str(data.get("mime") or "audio/wav")
        with lock:
            if not self.pin_ok(data):
                return
            if not (text.strip() or audio) or (audio and mime not in ai.AUDIO_TYPES):
                return self.send(400, {"error": "Record a voice note or type a message."})
            now = time.time()
            recent_ai[:] = [t for t in recent_ai if now - t < 60]
            if len(recent_ai) >= 15:
                return self.send(429, {"error": "Too many reports. Wait a minute."})
            recent_ai.append(now)
        draft = field_draft(text, audio, mime)
        if not draft:
            reason = "The AI could not read it." if ai.key() else "Voice notes need the AI key."
            return self.send(503, {"error": reason + " Please type the message."})
        self.send(200, draft)

    def answer(self, route, data):
        now = time.time()
        if route == "GET /reply":
            return self.page("reply.html")
        if route == "GET /volunteer":
            return self.page("volunteer.html")
        if route == "GET /api/phone":
            v = find(parse_qs(urlsplit(self.path).query).get("village", [""])[0])
            return self.send(200, {"phase": state["phase"], "question": v["question"] if v else "",
                                   "villages": [{"id": n["id"], "name": n["name"], "flooded": n["flooded"]}
                                                for n in state["villages"]]})
        if route == "POST /api/neighbour":
            target, reporter = find(data.get("id")), find(data.get("village") or LIVE_ID)
            if not reporter:
                return self.send(400, {"error": "Choose your village from the list."})
            if not target or not target["flooded"] or target is reporter:
                return self.send(400, {"error": "Choose a village."})
            recent_replies[:] = [t for t in recent_replies if now - t < 60]
            if len(recent_replies) >= 30:
                return self.send(429, {"error": "Too many reports. Wait a minute."})
            recent_replies.append(now)
            neighbour_report(reporter, target)
            return self.send(200, {"ok": True})
        if route in ("POST /api/tasks", "POST /api/report", "POST /api/field_report"):
            if not self.pin_ok(data):
                return
            if route == "POST /api/field_report" and not apply_report(data):
                return self.send(400, {"error": "Choose the village and whether they need help."})
            if route == "POST /api/report" and not record_result(data.get("id"), data.get("result")):
                return self.send(409, {"error": "That task is no longer open."})
            return self.send(200, {"villages": [{"id": v["id"], "name": v["name"]} for v in state["villages"]], "tasks": [
                {"id": v["id"], "name": v["name"], "type": v["task"]["type"],
                 "volunteer": v["task"]["volunteer"], "families": v["families"], "needs": v["needs"]}
                for v in state["villages"] if v["task"]]})

        if not (self.authed or self.is_local()):
            return self.send(403, {"error": "Coordinator screen works only on the host computer."})
        if route == "GET /":
            return self.page("home.html")
        if route == "GET /app":
            return self.page("dashboard.html")
        if route == "GET /qr.svg":
            return self.send(200, qr_svg(base_url() + "/reply"), "image/svg+xml")
        if route == "GET /report.csv":
            return self.send(200, report_csv(), "text/csv",
                             {"Content-Disposition": 'attachment; filename="dastaras-report.csv"'})
        if route == "GET /api/state":
            left = max(0, round(state["deadline"] - now)) if state["phase"] == "waiting" else 0
            return self.send(200, {**state, "priorities": priority_list(state["villages"]), "secondsLeft": left,
                                   "phoneUrl": base_url() + "/reply", "volunteerUrl": base_url() + "/volunteer",
                                   "startUrl": base_url() + ("/" if public_url else "/start"), "pin": PIN, "anyPhone": bool(public_url),
                                   "ai": {"on": bool(ai.key()), "model": ai.used_model, "error": ai.last_error}})
        actions = {
            "POST /api/checkins": send_checkins,
            "POST /api/close": close_window,
            "POST /api/approve": lambda: approve(data.get("id")),
            "POST /api/check": lambda: settle_check(data.get("id"), bool(data.get("accept"))),
            "POST /api/result": lambda: record_result(data.get("id"), data.get("result")),
            "POST /api/reset": reset,
        }
        if route in actions:
            actions[route]()
            return self.send(200, {"ok": True})
        return self.send(404, {"error": "Not found"})


class InternetHandler(Handler):
    from_internet = True


def open_tunnel():
    """Keep a temporary internet address for the phone pages, through localhost.run."""
    global public_url, tunnel
    while True:
        try:
            tunnel = subprocess.Popen(
                ["ssh", "-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=30",
                 "-o", "ExitOnForwardFailure=yes", "-o", "BatchMode=yes", "-R", f"80:127.0.0.1:{PUBLIC_PORT}", "nokey@localhost.run"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError:
            print("Could not start ssh, so there is no any-phone link.", flush=True)
            return
        for line in tunnel.stdout:
            found = re.search(r"https://[a-z0-9.-]+\.lhr\.life", line.decode("utf-8", "replace"))
            if found and found.group() != public_url:
                public_url = found.group()
                print(f"Public start page:   {public_url}/", flush=True)
        tunnel.wait()
        public_url = None
        print("Any-phone link closed. Trying again in 5 seconds.", flush=True)
        time.sleep(5)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows this would let two copies share a port


def hosted():
    """Run on a web host such as Render: one port, a permanent address, coordinator pages behind the password."""
    global public_url
    public_url = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/") or None
    if not (os.environ.get("DASHBOARD_PASSWORD") or "").strip():
        sys.exit("Set DASHBOARD_PASSWORD in the host's settings first.")
    print(f"Hosted at {public_url or PORT}. Volunteer code: {PIN}", flush=True)
    Server(("0.0.0.0", PORT), InternetHandler).serve_forever()


def main():
    close_window()  # a restart loses the timers, so finish any open reply window
    if "--hosted" in sys.argv:
        return hosted()
    server = Server(("0.0.0.0", PORT), Handler)
    dashboard_password()  # create the file now so it can be opened
    if "--public" in sys.argv:
        phone_side = Server(("127.0.0.1", PUBLIC_PORT), InternetHandler)
        threading.Thread(target=phone_side.serve_forever, daemon=True).start()
        if os.environ.get("TUNNEL") != "off":
            threading.Thread(target=open_tunnel, daemon=True).start()
    print(f"AI reading:          {'on, ' + ai.MODEL if ai.key() else 'off (no key), using fixed rules'}")
    print(f"Open Dastaras AI:    http://localhost:{PORT}\nPhone reply page:    {base_url()}/reply\nVolunteer code:      {PIN}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if tunnel:
            tunnel.kill()


if __name__ == "__main__":
    main()
