"""The Browser's backend, a process of its own (app.toml's `[backend] command`, galaxia_app): its instances, the agent's
tools, its panel's requests, what its agent is told, and the desktop app's link -- the app's side of what core.py does
(module doc there).

    BrowserApp   the App Galaxia runs: an instance is a Browser (its key the instance's id, its folder the agent's);
                 a tool call run by core.py's Browsers; a request of its panel (on the app's own origin) answered by
                 its Browser; what the user did there told the attached agents as context_stream events in their
                 channels; their next message to it seen (`_seen`: picks put away, a stop lifted); the desktop app's
                 link (`native.on_link`) handed to the Chrome, the app's pages its own

Everything it keeps is in its own folder (galaxia.data.folder(), `<home>/apps/browser/data`): its database
(browser.db: each Browser's tabs, and the pages the Browsers went to, visited.py), its Chrome's profile, log and
downloads, the files given pages, the picks' pictures. A home whose dashboard ran the Browser in its own process has
those in <home>/dashboard/ and dashboard.db: taken over once, the first time (`_from_before`). Which Chrome it runs,
whose, and whether as video, the home's config.toml says ([dashboard] browser, browser_profile, browser_video), beside
the home's apps/ folder.

Its panel's requests (under /api/w/<gatherer>/<instance>/ on its origin):

    GET  stream?video=&page=&hidden=&native=   its state as it changes, and its screen: a body of messages (SCREEN),
                                               each its head in JSON and its bytes raw -- the JPEG frames' and the
                                               video's chunks never as base64
    POST input {events}, nav {url | action}, resize {width, height, dpr}, hover {x, y}, mode {mode}, pick {x, y | box},
         unpick {id}, dialog {accept, text}, copy {cut}, choose {n, index, value}, find {q, back, again},
         file {name, data}, chosen {n, ids}, drop {x, y, ids}, reveal {i}, tab {action, index, url}, stop, watch
         {page, visible}, where {i}, open {url}
    POST scheme {scheme}     the dashboard's theme, light or dark: every Browser's pages shown in it
    GET  logins / POST logins {sites}   the user's Chrome's sites with logins / those copied into the Browsers' Chrome
    GET  visited?q= / POST visited {forget}   the pages to suggest for what is typed in the address bar, {pages: [{url,
         title}]} (visited.py: every Browser's) / one of them forgotten

SCREEN, the stream's body: one message after another, each

    <length of its head: 4 bytes, big-endian> <its head: JSON> <length of its bytes: 4 bytes, big-endian> <its bytes>

its head's `e` what it is: "state" (`s` the Browser's state, core.py's `Browser.state`; no bytes), "frame" (a JPEG
frame of the screencast: `w`, `h`; its bytes the JPEG), "video" (a chunk of the video, video.py: `t` key or delta,
`ts`, and on a key frame `codec`, `w`, `h`; its bytes the chunk), "retry" (`ms`: how long the panel waits to join
again once the stream ends; 2 s unless said)."""

import json
import os
import shutil
import sqlite3
import struct
import threading
from typing import Dict, Iterator, Optional, Tuple

import core
import visited
from galaxia_app import App, Response
from galaxia_app.errors import GalaxiaError, Invalid, Refused
from galaxia_app.events import context_stream

STREAM = "Browser"              # the context stream what the user did is told in, as its agent sees it named
SEEN_EVERY = 3.0                # seconds between looks for the user's next message, while a Browser waits on one
SCREEN_WAIT = 15.0              # seconds the stream waits for something to send before it looks again
IMPORTED = "imported:dashboard.db"
SEEDED = "seeded:chrome history"
BODY_POSTS = {"input", "nav", "resize", "hover", "mode", "pick", "unpick", "dialog", "copy", "choose", "find", "file",
              "chosen", "drop", "reveal", "tab", "stop", "watch", "where", "open"}


class BrowserApp(App):
    def start(self, galaxia) -> None:
        super().start(galaxia)
        data = galaxia.data.folder()
        home = home_of(data)
        core.DATA = data
        core.CONFIG = os.path.join(home, "config.toml")
        _from_before(home)
        self.lock = threading.Lock()
        self.by_key: Dict[str, object] = {}              # each Browser in use: the instance it is (galaxia_app's)
        self.seen: Dict[Tuple[str, str], int] = {}       # (key, channel) -> the last row of the agent's read for messages
        self.bs = core.Browsers(self._tell)
        self.stopped = threading.Event()
        threading.Thread(target=self._watch, name="browser-seen", daemon=True).start()
        galaxia.instances.on_open(self.opened)
        galaxia.instances.on_close(self.closed)
        galaxia.instances.on_sleep(self.slept)
        for t in core.TOOLS:
            galaxia.tools.handle(t["name"], lambda here, args, caller, name=t["name"]: self.call(here, name, args))
        galaxia.requests.handle(self.request)
        galaxia.native.on_link(self.native)

    def stop(self) -> None:
        self.stopped.set()
        self.bs.close()

    # -- instances

    def _keep(self, instance) -> None:
        with self.lock:
            known = instance.id in self.by_key
            self.by_key[instance.id] = instance
        if not known:
            self.bs.keep(instance.id, instance.folder or "", instance.gatherer)

    def _instance(self, key: str):
        with self.lock:
            return self.by_key.get(key)

    def opened(self, here, args: dict) -> dict:
        if not core.available():
            raise Refused("no Chrome here: install Google Chrome (or Chromium), or name one in config.toml's "
                          "[dashboard] browser")
        folder = here.instance.folder or ""
        if folder and not os.path.isdir(folder):
            raise Invalid(f"no directory {folder}")
        self._keep(here.instance)
        return {"title": os.path.basename(folder.rstrip("/")) or "Browser"}

    def closed(self, here) -> None:
        with self.lock:
            self.by_key.pop(here.instance.id, None)

    def slept(self, here) -> None:
        """Its task closed: its tabs closed, their pages kept, opened again as they were on its next use."""
        self.bs.sleep(here.instance.id)

    # -- the agent's tools

    def call(self, here, tool: str, args: dict) -> dict:
        self._keep(here.instance)
        self._seen(here)                                 # its next message seen first: a stop it lifts, lifted
        return self.bs.call(here.instance.id, tool, args)

    # -- what its agent is told, and its next message

    def _tell(self, key: str, text: str) -> None:
        """What the user did in Browser `key`, told each agent attached to it, in its channel."""
        i = self._instance(key)
        if i is None:
            return
        here = self.galaxia.at(i)
        for channel in here.agents.attached():
            here.events.insert([context_stream(STREAM, "the user", text)], channel=channel)

    def _seen(self, here) -> None:
        """The user's message to an agent attached to the Browser, since it last looked: the Browser's `sent`."""
        b = self.bs.open.get(here.instance.id)
        if b is None:
            return
        new = False
        for channel in here.agents.attached():
            mark = self.seen.get((here.instance.id, channel))
            last = self._last_message(here, channel, mark or 0)
            if mark is not None and last > mark:
                new = True
            self.seen[(here.instance.id, channel)] = max(last, mark or 0)
        if new and (b.picks or b.halt.is_set()):
            b.sent()

    def _last_message(self, here, channel: str, after: int) -> int:
        """The row of the agent's latest message from the user after row `after` (`after` when none)."""
        last = after
        while True:
            got = here.events.read(["user_message"], after=last, channel=channel, limit=500)
            if not got:
                return last
            last = max(e["row_id"] for e in got)
            if len(got) < 500:
                return last

    def _watch(self) -> None:
        """Each Browser in use looked at every SEEN_EVERY: where its agents' messages are now (so a message after the
        user's Esc is one after it), and, one waiting on the next (a pick shown, a stop to lift), whether it came."""
        while not self.stopped.wait(SEEN_EVERY):
            for key in list(self.bs.open):
                i = self._instance(key)
                if i is not None:
                    try:
                        self._seen(self.galaxia.at(i))
                    except Exception:  # noqa: BLE001 - looked at again next time
                        pass

    # -- the desktop app's link

    def native(self, link):
        """The desktop app connected: its link is the Chrome the Browsers' pages are in from now on (core's AppCdp)."""
        def send(text: str) -> None:
            try:
                link.send(text)
            except GalaxiaError as exc:
                raise OSError(str(exc)) from None        # (the Chrome's connection gone: core's word for it)
        return self.bs.chrome.attach_app(send, link.close).got

    # -- its panel's requests

    def request(self, here, req) -> Response:
        method, path, query = req.method, req.path, req.query
        try:
            if path == "scheme" and method == "POST":
                return Response.json(self.bs.set_scheme(str(_body(req.body).get("scheme") or "")))
            if path == "logins":
                if method == "POST":
                    return Response.json(self.bs.import_logins(_body(req.body).get("sites") or []))
                return Response.json(self.bs.login_sites())
            if path == "visited":
                if method == "POST":
                    url = str(_body(req.body).get("forget") or "")
                    core.in_db(lambda conn: visited.forget(conn, url))
                    return Response.json({})
                q = str(query.get("q") or "")[:visited.LONGEST]
                return Response.json({"pages": core.in_db(lambda conn: visited.suggest(conn, q))})
            if here is None:
                return _error(404, "which Browser? (its gatherer and instance)")
            self._keep(here.instance)
            b = self.bs.get(here.instance.id)
            if path == "stream" and method == "GET":
                viewer = b.join(query.get("video") == "1", str(query.get("page") or "")[:64],
                                query.get("hidden") != "1", query.get("native") == "1")
                return Response.chunks(Screen(b, viewer))
            if path == "config" and method == "GET":
                return Response.json(self.bs.config(here.instance.id))
            if method != "POST" or path not in BODY_POSTS:
                return _error(404, "not found")
            return Response.json(_post(b, path, _body(req.body)))
        except core.BrowserError as exc:
            return _error(getattr(exc, "status", 400), str(exc))
        except (ValueError, TypeError, OSError) as exc:
            return _error(400, f"{type(exc).__name__}: {exc}")


def message(event: str, head: Optional[dict] = None, data: bytes = b"") -> bytes:
    """One message of the stream's body (module doc's SCREEN)."""
    h = json.dumps({"e": event, **(head or {})}, separators=(",", ":")).encode("utf-8")
    return struct.pack(">I", len(h)) + h + struct.pack(">I", len(data)) + data


def as_message(name: str, value: dict) -> bytes:
    """What a Viewer sends (core.py: ("state", state), ("frame", {data, w, h}), ("video", {t, ts, d, codec?...})), as
    a message: the frame's and the chunk's bytes after its head."""
    if name == "state":
        return message("state", {"s": value})
    if name == "frame":
        return message("frame", {"w": value.get("w"), "h": value.get("h")}, value.get("data") or b"")
    head = {k: v for k, v in value.items() if k not in ("d", "seq")}
    return message(name, head, value.get("d") or b"")


class Screen:
    """A panel's stream (Response.chunks): its viewer's messages as they come, until it is closed -- by the panel going
    (Galaxia then calls `close`, from another thread: the viewer left, so its wait ends) or the Browser's end."""

    def __init__(self, b: "core.Browser", viewer: "core.Viewer"):
        self.b, self.viewer = b, viewer

    def __iter__(self) -> Iterator[bytes]:
        try:
            while True:
                got = self.viewer.take(SCREEN_WAIT)
                if got is None:
                    return
                for name, value in got:
                    yield as_message(name, value)
        finally:
            self.close()

    def close(self) -> None:
        self.b.leave(self.viewer)


def _post(b: "core.Browser", what: str, body: dict):
    """One of the panel's POSTs, as the dashboard's routes answered them (api/browser.py before)."""
    num = lambda k: None if body.get(k) is None else float(body[k])   # noqa: E731
    ids = body.get("ids") if isinstance(body.get("ids"), list) else []
    if what == "input":
        return b.input(body.get("events") if isinstance(body.get("events"), list) else [])
    if what == "nav":
        return {"done": b.navigate(str(body.get("url") or ""), str(body.get("action") or ""))}
    if what == "open":                                   # a link clicked in the dashboard (the open-url intent)
        return {"done": b.open_link(str(body.get("url") or ""))}
    if what == "resize":
        b.resize(int(body.get("width") or 0), int(body.get("height") or 0), float(body.get("dpr") or 1))
    elif what == "hover":
        b.hover(num("x"), num("y"))
    elif what == "mode":
        b.set_mode(body.get("mode") if isinstance(body.get("mode"), str) else None)
    elif what == "pick":
        box = body.get("box")
        return b.pick(num("x"), num("y"), box if isinstance(box, list) and len(box) == 4 else None)
    elif what == "unpick":
        b.unpick(str(body.get("id") or ""))
    elif what == "dialog":
        return {"done": b.answer_dialog(bool(body.get("accept")),
                                        body.get("text") if isinstance(body.get("text"), str) else None)}
    elif what == "copy":
        return b.copy(bool(body.get("cut")))
    elif what == "choose":
        b.choose(int(body.get("n") or 0), None if body.get("index") is None else int(body["index"]),
                 None if body.get("value") is None else str(body["value"]))
    elif what == "find":
        return b.find(str(body.get("q") or ""), bool(body.get("back")), bool(body.get("again")))
    elif what == "file":
        return {"id": b.upload(str(body.get("name") or ""), str(body.get("data") or ""))}
    elif what == "chosen":
        return {"given": b.chosen(int(body.get("n") or 0), ids)}
    elif what == "drop":
        return {"given": b.drop(num("x") or 0.0, num("y") or 0.0, ids)}
    elif what == "reveal":
        b.reveal(int(body.get("i") or 0))
    elif what == "tab":
        action, i = str(body.get("action") or ""), int(body.get("index") or 0)
        if action == "switch":
            b.switch(i)
        elif action == "close":
            b.close_tab(i)
        elif action == "new":
            b.new_tab(str(body.get("url") or ""))
        elif action == "reopen":
            b.reopen_tab()
        elif action == "move":
            b.move_tab(i, int(body.get("to") or 0))
        elif action == "mute":
            return {"muted": b.mute(None if body.get("index") is None else i, bool(body.get("muted")))}
        elif action == "zoom":
            return {"zoom": b.zoom(None if body.get("index") is None else i, int(body.get("step") or 0))}
        else:
            raise core.BrowserError("switch, close, new, reopen, move, mute or zoom")
    elif what == "stop":
        b.stop()
    elif what == "watch":
        b.watch(str(body.get("page") or "")[:64], bool(body.get("visible")))
    elif what == "where":
        return {"box": b.where(int(body.get("i") or 0))}
    return {}


def _body(body: bytes) -> dict:
    try:
        got = json.loads(body or b"{}")
    except ValueError:
        raise core.BrowserError("a JSON body, please") from None
    if not isinstance(got, dict):
        raise core.BrowserError("a JSON object, please")
    return got


def _error(status: int, text: str) -> Response:
    return Response.json({"error": text}, status)


# ---- what a home had before the Browser ran in a process of its own


def home_of(data: str) -> str:
    """The home the app's folder `data` is in: <home>/apps/<name>/data."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(data))))


def _from_before(home: str) -> None:
    """What the dashboard kept of its Browsers before the Browser kept it itself (core.DATA): its Chrome's profile (the
    logins made in it) and the desktop app's mark, copied here -- never moved: an older dashboard on the same home goes
    on using its own, and a Chrome of its may hold the profile open -- leaving out Chrome's locks (Singleton*: a copy
    that kept them would name that other Chrome as the profile's owner); the Browsers' tabs (dashboard.db's `browser`)
    copied (`_import`); and the pages in the Chrome's history added to the address bar's (`_seed`). Each once: what is
    here already stays."""
    old = os.path.join(home, "dashboard")
    for was, now in ((os.path.join(old, "browser"), core.profile_dir()),
                     (os.path.join(old, "desktop-browsers"), core.app_marker())):
        if os.path.lexists(was) and not os.path.lexists(now):
            part = now + ".copying"                      # whole or not at all: a copy cut off is started again
            try:
                os.makedirs(os.path.dirname(now), exist_ok=True)
                shutil.rmtree(part, ignore_errors=True)
                if os.path.isdir(was):
                    shutil.copytree(was, part, symlinks=True, ignore=shutil.ignore_patterns("Singleton*"))
                else:
                    shutil.copy2(was, part)
                os.replace(part, now)
            except OSError:
                shutil.rmtree(part, ignore_errors=True)  # (left there: tried again next time)
    _import(os.path.join(home, "dashboard.db"))
    _seed(core.profile_dir())


def _import(old: str) -> None:
    """The Browsers the dashboard kept before it was an app (dashboard.db's `browser`: their tabs), copied into the
    app's own database once: what is here already wins."""
    conn = core._db()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS kept (name TEXT PRIMARY KEY)")
        if conn.execute("SELECT 1 FROM kept WHERE name = ?", (IMPORTED,)).fetchone():
            return
        if os.path.isfile(old):
            src = sqlite3.connect(f"file:{old}?mode=ro", uri=True, timeout=8)
            try:
                if src.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'browser'").fetchone():
                    cols = [r[1] for r in src.execute("PRAGMA table_info(browser)")]
                    want = [c for c in ("key", "gatherer", "root", "session_id", "created_at", "tabs", "active", "named")
                            if c in cols]
                    for row in src.execute(f"SELECT {', '.join(want)} FROM browser"):
                        conn.execute(f"INSERT OR IGNORE INTO browser ({', '.join(want)}) VALUES "
                                     f"({', '.join('?' for _ in want)})", row)
            finally:
                src.close()
        conn.execute("INSERT OR IGNORE INTO kept (name) VALUES (?)", (IMPORTED,))
    finally:
        conn.close()


def _seed(profile: str) -> None:
    """The pages in the Browsers' Chrome's own history (its profile's), added once to those the address bar suggests:
    a home whose Browsers ran before they were kept here has them from the start. Not the user's own Chrome's."""
    conn = core._db()
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS kept (name TEXT PRIMARY KEY)")
        if conn.execute("SELECT 1 FROM kept WHERE name = ?", (SEEDED,)).fetchone():
            return
        try:
            visited.seed(conn, profile)
        except (OSError, sqlite3.Error):
            return                                       # (tried again next time)
        conn.execute("INSERT OR IGNORE INTO kept (name) VALUES (?)", (SEEDED,))
    finally:
        conn.close()
