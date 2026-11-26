#!/usr/bin/env python3
"""
Yahoo! Messenger Mobile (iOS 2.0.1) revival server.

Emulates, for the original iOS client:
  * mobile.login.yahoo.com : /config/pwtoken_get, /config/pwtoken_login
  * proton2.msg.yahoo.com  : /v1/...  (JSON REST protocol)
plus harmless stubs for the other hosts the app talks to.

Standard library only (Python 3.6+).  Run:  python ymrevival_server.py
Point the device's /etc/hosts at this PC (see README.md).
"""
import argparse, base64, hashlib, hmac, json, os, re, secrets, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(HERE, "ym_data.json")
LOG_FILE = os.path.join(HERE, "ym_server.log")
PROTON_HOST = "proton2.msg.yahoo.com"
ONLINE_TIMEOUT = 150          # seconds without any request => treated as offline
LOCK = threading.RLock()

# ---------------------------------------------------------------- data ----
class Store:
    def __init__(self, path):
        self.path = path
        self.d = {"secret": secrets.token_hex(16), "users": {}, "offline": {}}
        if os.path.exists(path):
            try:
                self.d.update(json.load(open(path, encoding="utf-8")))
            except Exception as e:
                print("could not read", path, e)
        self.save()

    def save(self):
        with LOCK:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.d, f, indent=1)
            os.replace(tmp, self.path)

    @property
    def secret(self):
        return self.d["secret"].encode()

    def hashpw(self, user, pw):
        return hashlib.sha256((self.d["secret"] + user + "\0" + pw).encode()).hexdigest()


class Session:
    def __init__(self, user, sid):
        self.user, self.sid = user, sid
        self.seq = 0
        self.queue = []            # pending notifications
        self.presence = 0          # yahoo presence state (0 = available)
        self.message = ""
        self.last = time.time()
        self.alive = True
        self.ip = ""


STORE = None
SESSIONS = {}          # sid -> Session
BY_USER = {}           # user -> Session (latest)
USER_SESSIONS = {}     # user -> [Session] (one per device, e.g. iPhone + Android with the same ID)
LAST_LOGIN_BY_IP = {}  # ip -> user
ANDROID_IPS = set()    # client IPs recognised as the Android app
SRC_BY_IP = {}         # ip -> src of last pwtoken request (Android: "yandr...")
BOTS = {"echobot": "Echo bot - replies with whatever you send",
        "helpbot": "Type 'help' to me"}

def log(*a):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def norm(uid):
    return uid.strip().lower().split("@")[0] if uid else ""

def all_ids():
    return sorted(set(STORE.d["users"]) | set(BOTS))

def live_sessions(uid):
    return [x for x in USER_SESSIONS.get(uid, []) if x.alive and time.time() - x.last < ONLINE_TIMEOUT]

def get_session(sid, ip="", fallback_user=None):
    """Look up a session; after a server restart, rebuild it from the signed session id."""
    sess = SESSIONS.get(sid)
    if sess or not sid:
        return sess
    who = check_token(sid, "sid")
    user = who.split("|")[0] if who else fallback_user     # old-style sid: trust the cookie / last login of this device
    if user and user in STORE.d["users"]:
        sess = Session(user, sid)
        sess.ip = ip
        SESSIONS[sid] = sess
        USER_SESSIONS[user] = [x for x in USER_SESSIONS.get(user, []) if x.alive] + [sess]
        BY_USER[user] = sess
        log("session restored for", user, sid[:12])
        broadcast_presence(user)
    return sess

def is_online(uid):
    if uid in BOTS:
        return True
    return bool(live_sessions(uid))

def presence_of(uid):
    if uid in BOTS:
        return 0, BOTS[uid]
    ls = live_sessions(uid)
    if ls:
        s = ls[-1]
        return s.presence, s.message
    return -1, ""

# ------------------------------------------------------------ crypto -----
def make_token(user, kind):
    body = base64.urlsafe_b64encode(user.encode()).decode().rstrip("=")
    sig = hmac.new(STORE.secret, (kind + body).encode(), hashlib.sha256).hexdigest()[:20]
    return "%s.%s" % (body, sig)

def check_token(tok, kind):
    try:
        body, sig = tok.split(".")
        good = hmac.new(STORE.secret, (kind + body).encode(), hashlib.sha256).hexdigest()[:20]
        if hmac.compare_digest(sig, good):
            return base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
    except Exception:
        pass
    return None

# ----------------------------------------------------- JSON builders -----
CAPS = [{"clientCapability": c} for c in ("richText", "smiley", "buzz")]

def contact_json(uid):
    st, msg = presence_of(uid)
    c = {"id": uid, "authorized": True, "groups": [{"name": "Friends"}]}
    if st != -1:
        c["presence"] = {"presenceState": st, "presenceMessage": msg or ""}
        c["clientCapabilities"] = CAPS
    return {"contact": c}

def contacts_for(user):
    return [contact_json(u) for u in all_ids() if u != user]

def notify(uid, kind, payload):
    """Queue a notification for user uid."""
    targets = [x for x in USER_SESSIONS.get(uid, []) if x.alive]
    if not targets:
        if kind == "message":                       # keep messages for later
            STORE.d["offline"].setdefault(uid, []).append(payload)
            STORE.save()
        return
    for s in targets:
        s.seq += 1
        p = dict(payload)
        p["sequence"] = s.seq
        s.queue.append({kind: p})

def broadcast_presence(user):
    st, msg = presence_of(user)
    for other in list(USER_SESSIONS):
        if other != user:
            if st == -1:
                notify(other, "logOff", {"buddy": user})
            else:
                notify(other, "buddyStatus", {"sender": user, "presenceState": st,
                                              "presenceMessage": msg or ""})

def deliver_message(sender, target, text):
    ts = int(time.time())
    payload = {"sender": sender, "receiver": target, "msg": text, "timeStamp": ts}
    if target in BOTS:
        reply = bot_reply(target, text)
        notify(sender, "message", {"sender": target, "receiver": sender,
                                   "msg": reply, "timeStamp": int(time.time())})
    elif target in STORE.d["users"]:
        notify(target, "message", payload)
    else:
        log("message to unknown user", target)

def bot_reply(bot, text):
    t = re.sub(r"<[^>]*>|\x1b\[[0-9;]*m", "", text).strip()
    if bot == "helpbot":
        if t.lower() == "help":
            return "Yahoo! Messenger revival server. Add accounts by just signing in with a new ID. Talk to echobot to test."
        return "Say 'help' for help."
    return "You said: " + t

# ------------------------------------------------------- HTTP layer -----
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "YMRevival/1.0"

    def log_message(self, *a):
        pass

    # ---- helpers
    def send(self, code=200, body=b"", ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, separators=(",", ":")).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        items = extra.items() if isinstance(extra, dict) else (extra or [])
        for k, v in items:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def is_android(self):
        ip = self.client_address[0]
        if ".rand=" in self.path:                 # the iOS app always appends .rand=
            return False
        ua = self.headers.get("User-Agent", "")
        if ("Android" in ua or "Dalvik" in ua or SRC_BY_IP.get(ip, "").startswith("yandr")
                or "notifyServerToken" in self.path or "/pushchannel/" in self.path):
            ANDROID_IPS.add(ip)
            return True
        return ip in ANDROID_IPS or self.path.startswith("/v1/")

    def im_cookie(self):
        """Android client wants 'Set-Cookie: IM=..; expires=..; path=/' (needs a ';' after expires)."""
        if not self.is_android():
            return {}
        exp = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() + 3600))
        return {"set-cookie": "IM=%s; expires=%s; path=/" % (secrets.token_hex(8), exp)}

    def err(self, code, ycode, text):
        self.send(code, {"error": {"code": ycode, "detail": text}})

    def session_from_cookie(self):
        m = re.search(r"(?:^|;\s*)Y=([^;]*)", self.headers.get("Cookie", ""))
        if m:
            u = check_token(m.group(1), "Y")
            if u:
                return u
        ip = self.client_address[0]
        return LAST_LOGIN_BY_IP.get(ip) or STORE.d.get("ipuser", {}).get(ip)

    def handle_any(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query, keep_blank_values=True).items()}
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        shown = u.path + ("?" + u.query[:110] if u.query else "")
        log("%s %s %s%s  %s" % (self.client_address[0], self.command, host, shown,
                                body[:300].decode("utf8", "replace") if body else ""))
        try:
            if host.startswith(("rest-img", "img.", "relay.", "insider.", "submit.")):
                return self.send(404, b"", "text/plain")          # no avatars / uploads yet
            if host.startswith("mobile.login") or host.startswith("login.") or u.path.startswith("/config/"):
                return self.login_server(u.path, q)
            if "/pushchannel/" in u.path:
                return self.pushchannel(q)
            if host.startswith(("proton", "mobile.rest-core")) or u.path.startswith("/v1"):
                with LOCK:
                    return self.proton(u.path, q, body)
            if host.startswith("address."):
                return self.send(200, '<?xml version="1.0" encoding="UTF-8"?><ab/>', "text/xml")
            return self.send(404, b"", "text/plain")
        except Exception as e:                       # never kill the connection silently
            import traceback; log("EXCEPTION", traceback.format_exc())
            self.send(500, {"error": {"code": 0, "detail": str(e)}})

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = handle_any

    # ---- login.yahoo.com
    def login_server(self, path, q):
        if path.endswith("pwtoken_get"):
            user, pw, src = norm(unquote(q.get("login", ""))), q.get("passwd", ""), q.get("src", "ymsgr")
            SRC_BY_IP[self.client_address[0]] = src
            if not re.fullmatch(r"[a-z0-9_.\-]{1,32}", user or ""):
                return self.send(200, "1235\r\n", "text/plain")        # ID does not exist
            with LOCK:
                u = STORE.d["users"].get(user)
                if u is None:
                    if not ARGS.open:
                        return self.send(200, "1235\r\n", "text/plain")
                    STORE.d["users"][user] = {"pw": STORE.hashpw(user, pw), "created": int(time.time())}
                    STORE.save()
                    log("created account", user)
                elif u["pw"] != STORE.hashpw(user, pw):
                    log("bad password for", user)
                    return self.send(200, "1212\r\n", "text/plain")    # invalid password
            tok = make_token(user, "token")
            return self.send(200, "0\r\n%s=%s\r\npartnerid=%s\r\n" % (src, tok, user), "text/plain")
        if path.endswith("pwtoken_login"):
            user = check_token(q.get("token", ""), "token")
            if not user:
                return self.send(200, "1212\r\n", "text/plain")
            LAST_LOGIN_BY_IP[self.client_address[0]] = user
            STORE.d.setdefault("ipuser", {})[self.client_address[0]] = user     # survives a server restart
            STORE.save()
            crumb = hashlib.md5((user + str(time.time())).encode()).hexdigest()[:16]
            y, t = make_token(user, "Y"), make_token(user, "T")
            # NB: no "Expiration=" line: the client has a default (14 days)
            # Android reads the cookies from Set-Cookie headers, iOS from the body: send both
            return self.send(200, "0\r\ncrumb=%s\r\nY=%s; path=/; domain=.yahoo.com\r\nT=%s; path=/; domain=.yahoo.com\r\n"
                             % (crumb, y, t), "text/plain",
                             extra=[("Set-Cookie", "Y=%s; path=/; domain=.yahoo.com" % y),
                                    ("Set-Cookie", "T=%s; path=/; domain=.yahoo.com" % t)]
                             if q.get("src", "").startswith("yandr") or self.is_android() else None)
        return self.send(200, "0\r\n", "text/plain")

    # ---- Android push channel: GET /v1/pushchannel/<id>?c=&sid=&seq=&idle=
    def pushchannel(self, q):
        sid = q.get("sid", "")
        wait = max(1, min(int(q.get("idle", "25") or 25), 25))
        end = time.time() + wait
        while True:
            with LOCK:
                sess = get_session(sid, self.client_address[0], self.session_from_cookie())
                if not sess or not sess.alive:
                    return self.err(403, 28, "session expired")
                sess.last = time.time()
                if sess.queue:
                    items, sess.queue = sess.queue, []
                    return self.send(200, {"responses": items},
                                     extra={"X-Max-Sequence": str(sess.seq)})
            if time.time() >= end:
                return self.send(200, b"", "application/json; charset=utf-8",
                                 extra={"X-Max-Sequence": str(sess.seq)})
            time.sleep(0.3)

    # ---- proton2.msg.yahoo.com /v1
    def proton(self, path, q, body):
        p = [x for x in path.split("/") if x]
        if p and p[0] == "v1":
            p = p[1:]
        user = self.session_from_cookie()
        sid = q.get("sid", "")
        sess = get_session(sid, self.client_address[0], self.session_from_cookie())
        if sess:
            sess.last = time.time()
            user = sess.user
        m = self.command
        res = p[0] if p else ""

        if res == "session":
            if len(p) == 2 and p[1] == "keepalive":
                return self.send(200, {}, extra=self.im_cookie())
            if m == "GET" and "c" not in q:                       # crumb request
                crumb = hashlib.md5(((user or "") + "crumb").encode()).hexdigest()[:16]
                return self.send(200, {"loggedIn": 0 if self.is_android() else False, "crumb": crumb})
            if m == "GET":                                         # login info
                return self.send(200, {"profileLoginIds": [{"profileLoginId": user}], "primaryLoginId": user})
            if m == "POST":
                if not user:
                    return self.err(401, 5, "invalid cookies")
                try:
                    req = json.loads(body.decode("utf8") or "{}")
                except Exception:
                    req = {}
                for old in USER_SESSIONS.get(user, []):     # same device logging in again replaces its old session
                    if old.ip == self.client_address[0]:
                        old.alive = False
                sid = make_token(user + "|" + secrets.token_hex(6), "sid")
                s = Session(user, sid)
                s.ip = self.client_address[0]
                USER_SESSIONS[user] = [x for x in USER_SESSIONS.get(user, []) if x.alive] + [s]
                st = req.get("presenceState", 0)
                s.presence = st if isinstance(st, int) else 0
                s.message = req.get("presenceMessage", "") or ""
                SESSIONS[sid] = s
                BY_USER[user] = s
                for m_ in STORE.d["offline"].pop(user, []):       # pending messages
                    notify(user, "message", m_)
                STORE.save()
                broadcast_presence(user)
                log("login:", user, "session", sid)
                hosthdr = self.headers.get("Host") or PROTON_HOST
                return self.send(200, {"server": hosthdr.split(":")[0], **({"notifyServer": hosthdr} if self.is_android() else {}), "sessionId": sid,
                                       "contacts": contacts_for(user),
                                       "profileLoginIds": [{"profileLoginId": user}],
                                       "primaryLoginId": user}, extra=self.im_cookie())
            if m == "DELETE":
                if sess:
                    sess.alive = False
                    broadcast_presence(sess.user)
                    log("logout:", sess.user)
                return self.send(200, {})
        if not sess:
            return self.err(401, 5, "session expired") if res not in ("", ) else self.send(200, {})

        if res == "notifications":
            items, sess.queue = sess.queue, []
            return self.send(200, {"@syncStatus": 0, "responses": items})
        if res == "message":
            target = norm(unquote(p[-1])) if len(p) > 1 else ""
            try:
                text = json.loads(body.decode("utf8")).get("message", "")
            except Exception:
                text = ""
            deliver_message(sess.user, target, text)
            if self.is_android():          # Android treats a JSON reply as "send failed"; success = empty 200
                return self.send(200, b"", "text/plain")
            return self.send(200, {})
        if res == "presence" and m == "PUT":
            try:
                req = json.loads(body.decode("utf8"))
            except Exception:
                req = {}
            st = req.get("presenceState", 0)
            sess.presence = st if isinstance(st, int) else 0
            sess.message = req.get("presenceMessage", "") or ""
            broadcast_presence(sess.user)
            return self.send(200, {})
        if res == "presence":
            st, msg = presence_of(sess.user)
            return self.send(200, {"presenceState": st, "presenceMessage": msg})
        if res == "contacts":
            return self.send(200, {"contacts": contacts_for(sess.user)})
        if res == "preferences":
            return self.send(200, {"preferences": []})
        if res == "ignorelist":
            return self.send(200, {"ignoredUsers": []})
        if res in ("subscription", "alertchannel", "summaries", "groups", "group", "contact",
                   "buddyrequest", "filetransfer", "abuse"):
            if res == "groups" or res == "group":
                return self.send(200, {"groups": [{"name": "Friends"}]})
            return self.send(200, {})
        log("UNHANDLED", m, path)
        return self.send(200, {})

def main():
    global STORE, ARGS
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=80)
    ap.add_argument("--closed", dest="open", action="store_false",
                    help="do not auto-create accounts on first sign-in")
    ap.set_defaults(open=True)
    ARGS = ap.parse_args()
    STORE = Store(DATA_FILE)
    srv = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    srv.daemon_threads = True
    log("YM revival server on %s:%d  (accounts are %s)" % (ARGS.host, ARGS.port,
        "auto-created on first sign-in" if ARGS.open else "closed"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
