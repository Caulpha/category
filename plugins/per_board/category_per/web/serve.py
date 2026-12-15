#!/usr/bin/env python3
"""per 的本地服务：登录、发 index.html、读写 data.json、读写 diary/<日期>.md。
只用标准库，绑 127.0.0.1，不出网。

登录是“同机账号”：密码和会话只保护浏览器里的入口，不是对抗本机其他
进程的安全边界。账号表就是 ~/.config/caulpha/profiles.json（与
caulpha-profile 共用），每个账号的 per 数据目录也由它决定。
"""
import json, os, pathlib, re, subprocess, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent

# 账号模块在 caulpha/lib/；没有它时退回单用户模式（没有登录页）。
_LIB = ROOT.parent / "lib"
if _LIB.is_dir() and str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))
try:
    import caulpha_auth as auth
except Exception:  # pragma: no cover - 单独拷走 per 时仍能用
    auth = None

AUTH_ON = bool(auth) and os.environ.get("PER_AUTH", "on").lower() not in ("0", "off", "no")

# 阅读页只调用 readplan.py，自己不留一份阅读状态。
READPLAN = pathlib.Path(
    os.environ.get("PER_READPLAN") or (ROOT.parent / "src" / "readplan" / "readplan.py")
).expanduser()
READPLAN_LOCK = threading.Lock()


def home():
    """单用户/老模式的数据根：默认是脚本所在目录。"""
    env = os.environ.get("PER_HOME")
    return pathlib.Path(env).expanduser() if env else ROOT


DATA = home() / "data.json"
DIARY = home() / "diary"
BLANK = {"version": 1, "availability": {"weekly": {}, "overrides": {}}, "items": []}
PORT = int(os.environ.get("PER_PORT") or os.environ.get("NOW_PORT") or "8899")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_BODY = 8 * 1024 * 1024


# ── 账号 ────────────────────────────────────────────────
def accounts():
    return auth.load() if AUTH_ON else auth.blank()


def setup_needed():
    return AUTH_ON and not auth.has_accounts(accounts())


def paths_for(user):
    """返回 (home, data.json, diary/)。user 为空时用老路径。"""
    if not (AUTH_ON and user):
        return home(), DATA, DIARY
    data = accounts()
    root = auth.profile_home(data, user, "per")
    return root, root / "data.json", root / "diary"


def first_profile(data, name):
    """第一次建账号：caulpha 接管现有数据，其他人用 users/<name>/per。"""
    prof = (data.get("profiles") or {}).get(name)
    if prof:
        return prof
    if name == "caulpha":
        homes = auth.legacy_homes()
        prof = {"per": {"home": str(homes["per"]), "port": PORT},
                "potentia": {"home": str(homes["potentia"]), "port": 8765}}
    else:
        prof = auth.new_profile(name)
    data.setdefault("profiles", {})[name] = prof
    return prof


# 登录限速：同一来源 1 分钟内最多错 5 次。
FAILS = {}
FAILS_LOCK = threading.Lock()


def throttled(key):
    now = time.time()
    with FAILS_LOCK:
        n, ts = FAILS.get(key, (0, 0))
        if now - ts > 60:
            FAILS.pop(key, None)
            return False
        return n >= 5


def note_fail(key):
    now = time.time()
    with FAILS_LOCK:
        n, ts = FAILS.get(key, (0, 0))
        FAILS[key] = (1 if now - ts > 60 else n + 1, now)


def clear_fails(key):
    with FAILS_LOCK:
        FAILS.pop(key, None)


def migrate_legacy():
    """老版本把数据放在 ~/.local/share/per/，第一次启动搬回来。"""
    if DATA.exists():
        return None
    xdg = pathlib.Path(os.environ.get("XDG_DATA_HOME") or
                       (pathlib.Path.home() / ".local" / "share"))
    stale = xdg / "per" / "data.json"
    if stale.exists() and stale.resolve() != DATA.resolve():
        DATA.parent.mkdir(parents=True, exist_ok=True)
        stale.replace(DATA)
        try:
            stale.parent.rmdir()
        except OSError:
            pass
        return stale
    return None


def diary_path(directory, day):
    return directory / f"{day}.md" if DATE_RE.match(day or "") else None


def atomic_write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)


def reading_args():
    """给 readplan 的全局参数；测试时可以用环境变量指到临时计划。"""
    args = []
    if os.environ.get("PER_READPLAN_PLANS"):
        args += ["--plans-dir", os.environ["PER_READPLAN_PLANS"]]
    if os.environ.get("PER_READPLAN_STATE"):
        args += ["--state-dir", os.environ["PER_READPLAN_STATE"]]
    return args


def readplan(args, stdin=None):
    """跑一次 readplan --json，返回解析后的对象；失败抛 RuntimeError。"""
    if not READPLAN.is_file():
        raise RuntimeError(f"找不到 readplan: {READPLAN}")
    cmd = [sys.executable, str(READPLAN), *args, *reading_args()]
    with READPLAN_LOCK:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                input=stdin,
                timeout=30,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("readplan 超时（30 秒）") from exc
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(message or f"readplan 退出码 {proc.returncode}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"readplan 没有返回 JSON: {proc.stdout[:200]}") from exc
    data.setdefault("ok", True)
    return data


class H(BaseHTTPRequestHandler):
    # ── 响应 ──
    def _send(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or []):
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, where):
        self.send_response(302)
        self.send_header("Location", where)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        return self.rfile.read(max(0, min(n, MAX_BODY)))

    def _send_json(self, code, obj, headers=None):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        return self._send(code, raw, "application/json; charset=utf-8", headers=headers)

    def _json_body(self):
        raw = self._body()
        if not raw:
            return {}
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return obj if isinstance(obj, dict) else None

    # ── 会话与防护 ──
    def _token(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            key, _, value = part.strip().partition("=")
            if auth and key == auth.COOKIE:
                return value
        return ""

    def _user(self):
        if not AUTH_ON:
            return None
        return auth.read_session(accounts(), self._token())

    def _session_headers(self, user=None):
        if not (AUTH_ON and user):
            return []
        data = accounts()
        token = auth.make_session(data, user)
        auth.ensure_secret(data)
        auth.save(data)
        max_age = auth.SESSION_TTL
        return [("Set-Cookie",
                 f"{auth.COOKIE}={token}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax")]

    def _clear_cookie(self):
        return [("Set-Cookie",
                 f"{auth.COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")]

    def _origin_ok(self):
        """有 Origin 就必须是同源；本机 http，端口以 Host 为准。"""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host") or ""
        return origin == "http://" + host

    def _is_json(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        return ctype == "application/json"

    def _need_login(self):
        return self._send_json(401, {"ok": False, "error": "unauthorized"})

    def _api_user(self, write=False):
        """需要登录的 API 统一入口。

        返回用户名；老的单用户模式返回空字符串；被拒时已经回过响应，返回 None。
        """
        if not AUTH_ON:
            if write and not self._origin_ok():
                self._send_json(403, {"ok": False, "error": "bad origin"})
                return None
            return ""
        user = self._user()
        if not user:
            self._need_login()
            return None
        if write and not self._origin_ok():
            self._send_json(403, {"ok": False, "error": "bad origin"})
            return None
        return user

    # ── 登录页 ──
    def _login_page(self):
        return self._send(200, (ROOT / "login.html").read_bytes(), "text/html; charset=utf-8")

    def _login(self, body, setup=False):
        data = accounts()
        user = str(body.get("user") or "").strip().lower() or "caulpha"
        password = str(body.get("password") or "")
        key = f"{self.client_address[0]}:{user}"
        if throttled(key):
            return self._send_json(429, {"ok": False, "error": "试得太多，等一分钟再试"})
        if not auth.valid_name(user):
            note_fail(key)
            return self._send_json(400, {"ok": False, "error": "名字只能用 a-z 0-9 _ -"})
        if setup:
            if auth.has_accounts(data):
                return self._send_json(409, {"ok": False, "error": "已经有账号了，直接登录"})
            if len(password) < auth.MIN_PASSWORD:
                return self._send_json(400, {"ok": False,
                                             "error": f"密码至少 {auth.MIN_PASSWORD} 位"})
            first_profile(data, user)
            auth.set_password(data, user, password, force=True)
            auth.ensure_secret(data)
            auth.save(data)
            clear_fails(key)
            return self._send_json(200, {"ok": True, "user": user},
                                   headers=self._session_headers(user))
        stored = (((data.get("profiles") or {}).get(user) or {})
                  .get("auth", {}).get("hash"))
        if not stored or not auth.check_password(password, stored):
            note_fail(key)
            return self._send_json(401, {"ok": False, "error": "账号或密码不对"})
        auth.ensure_secret(data)
        auth.save(data)
        clear_fails(key)
        return self._send_json(200, {"ok": True, "user": user},
                               headers=self._session_headers(user))

    # ── GET ──
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if u.path == "/login":
            return self._login_page()
        if u.path == "/api/session":
            user = self._user()
            return self._send_json(200, {"ok": True, "setup": setup_needed(), "user": user})
        if u.path == "/api/ping":
            return self._send_json(200, {"app": "per", "auth": AUTH_ON,
                                         "setup": setup_needed(), "port": PORT})
        if u.path in ("/", "/index.html"):
            if AUTH_ON and not self._user():
                return self._redirect("/login")
            return self._send(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        user = self._user()
        if AUTH_ON and not user:
            return self._need_login()
        _, data_path, diary_dir = paths_for(user)
        if u.path == "/api/whoami":
            return self._send_json(200, {"app": "per", "user": user,
                                         "data": str(data_path), "diary": str(diary_dir)})
        if u.path == "/api/data":
            return self._send(200, data_path.read_bytes() if data_path.exists()
                              else json.dumps(BLANK).encode())
        if u.path == "/api/diary":
            day = urllib.parse.parse_qs(u.query).get("date", [""])[0]
            p = diary_path(diary_dir, day)
            if not p:
                return self._send(400, b'{"error":"bad date"}')
            return self._send(200, p.read_bytes() if p.exists() else b"", "text/plain; charset=utf-8")
        if u.path == "/api/diary/days":
            days = sorted(p.stem for p in diary_dir.glob("*.md")) if diary_dir.exists() else []
            return self._send(200, json.dumps(days).encode())
        if u.path == "/api/reading":
            try:
                data = readplan(["status", "--json"])
            except RuntimeError as exc:
                return self._send_json(502, {"ok": False, "error": str(exc)})
            return self._send_json(200, data)
        self._send(404, b'{"error":"not found"}')

    # ── POST ──
    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        body = self._json_body()
        if body is None:
            return self._send(400, b'{"ok":false,"error":"bad json"}')
        if not self._origin_ok():
            return self._send_json(403, {"ok": False, "error": "bad origin"})
        if u.path == "/api/login":
            if not AUTH_ON:
                return self._send_json(400, {"ok": False, "error": "登录没开"})
            return self._login(body, setup=False)
        if u.path == "/api/setup":
            if not AUTH_ON:
                return self._send_json(400, {"ok": False, "error": "登录没开"})
            return self._login(body, setup=True)
        if u.path == "/api/logout":
            return self._send_json(200, {"ok": True}, headers=self._clear_cookie())
        user = self._api_user(write=True)
        if user is None:
            return
        if u.path == "/api/reading/start":
            try:
                data = readplan(["next", "--json"])
            except RuntimeError as exc:
                return self._send_json(502, {"ok": False, "error": str(exc)})
            return self._send_json(200, data)
        if u.path == "/api/reading/answer":
            item_id = str(body.get("id") or "").strip()
            if not item_id:
                return self._send(400, b'{"ok":false,"error":"missing id"}')
            args = ["done", "--json", "--id", item_id]
            force = bool(body.get("force"))
            if force:
                reason = str(body.get("reason") or "看板上强制完成").strip()
                args += ["--force", "--reason", reason]
                stdin = None
            else:
                args += ["--answer-file", "-"]
                stdin = str(body.get("answer") or "")
            try:
                data = readplan(args, stdin=stdin)
            except RuntimeError as exc:
                return self._send_json(502, {"ok": False, "error": str(exc)})
            return self._send_json(200, data)
        if u.path == "/api/reading/skip":
            item_id = str(body.get("id") or "").strip()
            reason = str(body.get("reason") or "").strip()
            if not item_id:
                return self._send(400, b'{"ok":false,"error":"missing id"}')
            if not reason:
                return self._send(400, b'{"ok":false,"error":"missing reason"}')
            try:
                data = readplan(["skip", "--json", "--id", item_id, "--reason", reason])
            except RuntimeError as exc:
                return self._send_json(502, {"ok": False, "error": str(exc)})
            return self._send_json(200, data)
        self._send(404, b'{"error":"not found"}')

    # ── PUT ──
    def do_PUT(self):
        u = urllib.parse.urlparse(self.path)
        user = self._api_user(write=True)
        if user is None:
            return
        raw = self._body()
        _, data_path, diary_dir = paths_for(user)
        if u.path == "/api/data":
            if not self._is_json():
                return self._send_json(415, {"ok": False, "error": "需要 application/json"})
            try:
                json.loads(raw)
            except Exception:
                return self._send(400, b'{"error":"bad json"}')
            atomic_write(data_path, raw)
            return self._send(200, b'{"ok":true}')
        if u.path == "/api/diary":
            day = urllib.parse.parse_qs(u.query).get("date", [""])[0]
            p = diary_path(diary_dir, day)
            if not p:
                return self._send(400, b'{"error":"bad date"}')
            atomic_write(p, raw)
            return self._send(200, b'{"ok":true}')
        self._send(404, b'{"error":"not found"}')

    def log_message(self, *a):
        pass


def make_server(port):
    return ThreadingHTTPServer(("127.0.0.1", port), H)


if __name__ == "__main__":
    moved = migrate_legacy()
    if moved:
        print(f"已迁回 {moved} → {DATA}", flush=True)
    if AUTH_ON:
        data = accounts()
        if auth.has_accounts(data):
            auth.ensure_secret(data)
            auth.save(data)
        print(f"账号表 → {auth.profiles_path()}", flush=True)
        if not auth.has_accounts(data):
            print("还没有账号：第一次打开页面会引导创建", flush=True)
    else:
        print("登录未启用（PER_AUTH=off 或缺少 caulpha_auth）", flush=True)
    print(f"per → http://127.0.0.1:{PORT}/", flush=True)
    print(f"数据 → {DATA}", flush=True)
    print(f"日记 → {DIARY}", flush=True)
    try:
        make_server(PORT).serve_forever()
    except KeyboardInterrupt:
        pass
