"""The Browser's backend: a plain program, run as its manifest says (`python -m galaxia_browser.backend`) --
`setup(galaxia)` registers what it answers on the `galaxia` object (connect()'s, or a test's FakeGalaxia's), then
`galaxia.run()` serves it until the dashboard closes the connection, and its Chrome is stopped. The app's side of what
core.py does (module doc there):

    instances    an instance is a Browser: its key the instance's id, its folder the agent's; asleep with its task
    tools        core's TOOLS, each call run by its Browsers on the instance's Browser
    its agents   told what the user did there (`here.agents.tell`: the stream "Browser", said by "the user"); each
                 one's messages from the user followed (`events.on`, from its latest when it is first seen): the next
                 one puts away what the user picked and lifts a stop (`Browser.sent`) -- looked for before a tool runs
                 too, so the call that answers it never finds the stop still there
    settings     which Chrome, whose, and whether as video (app.toml's [[settings]]: chrome, profile, video -- a home's
                 config.toml's [dashboard] browser, browser_profile and browser_video taken the first time), given core
                 at the start and as the user changes them (`core.use`)
    the desktop  app's link (`native.on_link`): the Chrome the Browsers' pages are in from then on (core's AppCdp)
    its panel    its requests, each a route (below)

Everything it keeps is in its own folder (galaxia.data.folder(), `<home>/galaxia/apps/browser/data`): its database (browser.db:
each Browser's tabs, and the pages the Browsers went to, visited.py), its Chrome's profile, log and downloads, the files
given pages, the picks' pictures. A home whose dashboard ran the Browser in its own process has those in
<home>/dashboard/ and dashboard.db: taken over once, the first time (`_from_before`).

Its panel's requests (its galaxia.request and galaxia.stream):

    GET  stream?video=&page=&hidden=&native=   its state as it changes, and its screen: frames (Response.stream), each
                                               a head -- `e` what it is: "state" (`s` the Browser's state, core.py's
                                               `Browser.state`; no data), "frame" (a JPEG frame of the screencast: `w`,
                                               `h`; its data the JPEG), "video" (a chunk of the video, video.py: `t` key
                                               or delta, `ts`, and on a key frame `codec`, `w`, `h`; its data the chunk)
                                               -- and its bytes raw, never base64
    GET  config                                the Browser's key, folder and group
    POST input {events}, nav {url | action}, open {url}, resize {width, height, dpr}, hover {x, y}, mode {mode},
         pick {x, y | box}, unpick {id}, dialog {accept, text}, copy {cut}, choose {n, index, value}, find {q, back,
         again}, file {name, data}, chosen {n, ids}, drop {x, y, ids}, reveal {i}, tab {action, index, url, to, muted,
         step}, stop, watch {page, visible}, where {i}
    POST scheme {scheme}     the dashboard's theme, light or dark: every Browser's pages shown in it
    GET  logins / POST logins {sites}   the user's Chrome's sites with logins / those copied into the Browsers' Chrome
    GET  visited?q= / POST visited {forget}   the pages to suggest for what is typed in the address bar, {pages: [{url,
         title}]} (visited.py: every Browser's) / one of them forgotten

What core refuses (a BrowserError) and a value a request can't take are answered as a refusal is: {"error": kind,
"message"}, with the BrowserError's status."""

import os
import shutil
import sqlite3
import threading
from typing import Any, Dict, Iterator, Optional, Tuple

from galaxia_app import GalaxiaError, Invalid, NotFound, Refused, Response, connect

from galaxia_browser import core, visited

SCREEN_WAIT = 15.0              # seconds the stream waits for something to send before it looks again
KINDS = {404: "not_found", 409: "refused"}   # a BrowserError's status -> the kind of refusal its panel is told
IMPORTED = "imported:dashboard.db"
SEEDED = "seeded:chrome history"


def setup(galaxia) -> "core.Browsers":
    """The Browser's handlers, registered on `galaxia` -> its Browsers (which the program closes as it ends)."""
    core.use(galaxia.data.folder(), galaxia.settings.get())
    _from_before(galaxia.data.home())
    lock = threading.Lock()
    heres: Dict[str, Any] = {}                       # each Browser in use: its instance, bound (galaxia.at)
    looked: set = set()                              # ... those whose agents attached were looked at in this process
    followers: Dict[Tuple[str, str], Any] = {}       # (its key, an agent's channel) -> that agent's messages followed
    acted: Dict[Tuple[str, str], int] = {}           # ... the row of its message last acted on

    def tell(key: str, text: str) -> None:
        here = heres.get(key)
        if here is not None:
            here.agents.tell(text, author="the user")

    browsers = core.Browsers(tell)

    def keep(here, opening: bool = False) -> None:
        """The instance a Browser of the app's (its row made, if it has none yet); at its first use in this process
        (not as it opens: none is attached yet, each followed as it attaches), the agents attached to it followed -- an
        instance open before the process started, or adopted with its agent."""
        with lock:
            known = here.instance.id in heres
            heres[here.instance.id] = here
            look = not opening and here.instance.id not in looked
            if look:
                looked.add(here.instance.id)
        if not known:
            browsers.keep(here.instance.id, here.instance.folder or "", here.instance.gatherer)
        if look:
            for channel in here.agents.attached():
                follow(here, channel)

    def browser(here) -> "core.Browser":
        if here is None:
            raise NotFound("which Browser? (its gatherer and instance)")
        keep(here)
        return browsers.get(here.instance.id)

    # -- its instances

    @galaxia.instances.on_open
    def opened(here, args):
        if not core.available():
            raise Refused(f"no Chrome here: {core.NO_CHROME}")
        folder = here.instance.folder or ""
        if folder and not os.path.isdir(folder):
            raise Invalid(f"no directory {folder}")
        keep(here, opening=True)
        return {"title": os.path.basename(folder.rstrip("/")) or "Browser"}

    @galaxia.instances.on_close
    def closed(here):
        with lock:
            heres.pop(here.instance.id, None)
            looked.discard(here.instance.id)
        unfollow(here.instance.id)

    @galaxia.instances.on_sleep
    def slept(here):
        """Its task closed: its tabs closed, their pages kept, opened again as they were on its next use."""
        browsers.sleep(here.instance.id)

    # -- its agents: their tools, and their messages from the user

    def tool(name: str):
        def run(here, args, caller):
            keep(here)
            caught_up(here)
            return browsers.call(here.instance.id, name, args)
        return run
    for t in core.TOOLS:
        galaxia.tools.handle(t["name"], tool(t["name"]))

    def follow(here, channel: str) -> None:
        """The agent `channel`'s messages from the user followed, from its latest on."""
        k = (here.instance.id, channel)
        with lock:
            if k in followers:
                return
            followers[k] = None
        try:
            after = _last_message(here, channel)
            with lock:
                acted[k] = max(acted.get(k, 0), after)
            f = here.events.on(["user_message"], lambda h, event: messaged(k, event), channel=channel, after=after)
        except GalaxiaError:
            with lock:
                followers.pop(k, None)                   # (followed when it attaches again, or at a first use)
            return
        with lock:
            if k in followers:
                followers[k] = f
                return
            acted.pop(k, None)                           # (detached meanwhile)
        f.close()

    def unfollow(key: str, channel: Optional[str] = None) -> None:
        with lock:
            gone = [k for k in followers if k[0] == key and channel in (None, k[1])]
            fs = [followers.pop(k) for k in gone]
            for k in gone:
                acted.pop(k, None)
        for f in fs:
            if f is not None:
                f.close()

    def messaged(k: Tuple[str, str], event: dict) -> None:
        """The agent's message from the user, after the last acted on: what the user picked put away, a stop lifted."""
        with lock:
            if k not in acted or event.get("row_id", 0) <= acted[k]:
                return
            acted[k] = event["row_id"]
        b = browsers.open.get(k[0])
        if b is not None and (b.picks or b.halt.is_set()):
            b.sent()

    def caught_up(here) -> None:
        """Before a tool runs, where its Browser waits on one (picks shown, a stop): its agents' messages stored by
        now, though their followers have not been given them yet."""
        b = browsers.open.get(here.instance.id)
        if b is None or not (b.picks or b.halt.is_set()):
            return
        with lock:
            mine = [(k, acted.get(k, 0)) for k in followers if k[0] == here.instance.id]
        for k, after in mine:
            got = here.events.read(["user_message"], after=after, channel=k[1], limit=1)
            if got:
                messaged(k, got[0])

    @galaxia.agents.on_attached
    def attached(here, channel):
        follow(here, channel)

    @galaxia.agents.on_detached
    def detached(here, channel):
        unfollow(here.instance.id, channel)

    # -- its settings, and the desktop app's link

    @galaxia.settings.on_change
    def settings_changed(settings):
        core.use(settings=settings)

    @galaxia.native.on_link
    def native(link):
        """The desktop app connected: its link is the Chrome the Browsers' pages are in from now on (core's AppCdp)."""
        def send(text: str) -> None:
            try:
                link.send(text)
            except GalaxiaError as exc:
                raise OSError(str(exc)) from None        # (the Chrome's connection gone: core's word for it)
        return browsers.chrome.attach_app(send, link.close).got

    # -- its panel's requests

    def route(method: str, path: str):
        """A route of its panel's (requests.route), what core refuses answered as the refusal it is: not the app's
        bug (500)."""
        def register(fn):
            def answered(here, data):
                if method == "POST" and not isinstance(data, dict):
                    return Response.error("invalid", "a JSON object, please")
                try:
                    return fn(here, data)
                except core.BrowserError as exc:
                    return Response.error(KINDS.get(exc.status, "invalid"), str(exc), exc.status)
                except (ValueError, TypeError, OSError) as exc:
                    return Response.error("invalid", f"{type(exc).__name__}: {exc}")
            galaxia.requests.route(method, path, answered)
            return fn
        return register

    @route("GET", "stream")
    def stream(here, query):
        b = browser(here)
        viewer = b.join(query.get("video") == "1", str(query.get("page") or "")[:64], query.get("hidden") != "1",
                        query.get("native") == "1")
        return Response.stream(Screen(b, viewer))

    @route("GET", "config")
    def config(here, query):
        return browsers.config(browser(here).key)

    @route("POST", "input")
    def user_input(here, body):
        return browser(here).input(body.get("events") if isinstance(body.get("events"), list) else [])

    @route("POST", "nav")
    def nav(here, body):
        return {"done": browser(here).navigate(_text(body, "url"), _text(body, "action"))}

    @route("POST", "open")
    def open_link(here, body):                           # a link clicked in the dashboard (the open-url intent)
        return {"done": browser(here).open_link(_text(body, "url"))}

    @route("POST", "resize")
    def resize(here, body):
        browser(here).resize(int(body.get("width") or 0), int(body.get("height") or 0), float(body.get("dpr") or 1))
        return {}

    @route("POST", "hover")
    def hover(here, body):
        browser(here).hover(_number(body, "x"), _number(body, "y"))
        return {}

    @route("POST", "mode")
    def mode(here, body):
        browser(here).set_mode(body.get("mode") if isinstance(body.get("mode"), str) else None)
        return {}

    @route("POST", "pick")
    def pick(here, body):
        box = body.get("box")
        return browser(here).pick(_number(body, "x"), _number(body, "y"),
                                  box if isinstance(box, list) and len(box) == 4 else None)

    @route("POST", "unpick")
    def unpick(here, body):
        browser(here).unpick(_text(body, "id"))
        return {}

    @route("POST", "dialog")
    def dialog(here, body):
        text = body.get("text")
        return {"done": browser(here).answer_dialog(bool(body.get("accept")), text if isinstance(text, str) else None)}

    @route("POST", "copy")
    def copy(here, body):
        return browser(here).copy(bool(body.get("cut")))

    @route("POST", "choose")
    def choose(here, body):
        index, value = body.get("index"), body.get("value")
        browser(here).choose(int(body.get("n") or 0), None if index is None else int(index),
                             None if value is None else str(value))
        return {}

    @route("POST", "find")
    def find(here, body):
        return browser(here).find(_text(body, "q"), bool(body.get("back")), bool(body.get("again")))

    @route("POST", "file")
    def upload(here, body):
        return {"id": browser(here).upload(_text(body, "name"), _text(body, "data"))}

    @route("POST", "chosen")
    def chosen(here, body):
        return {"given": browser(here).chosen(int(body.get("n") or 0), _ids(body))}

    @route("POST", "drop")
    def drop(here, body):
        return {"given": browser(here).drop(_number(body, "x") or 0.0, _number(body, "y") or 0.0, _ids(body))}

    @route("POST", "reveal")
    def reveal(here, body):
        browser(here).reveal(int(body.get("i") or 0))
        return {}

    @route("POST", "tab")
    def tab(here, body):
        b, action, i = browser(here), _text(body, "action"), int(body.get("index") or 0)
        which = None if body.get("index") is None else i
        if action == "switch":
            b.switch(i)
        elif action == "close":
            b.close_tab(i)
        elif action == "new":
            b.new_tab(_text(body, "url"))
        elif action == "reopen":
            b.reopen_tab()
        elif action == "move":
            b.move_tab(i, int(body.get("to") or 0))
        elif action == "mute":
            return {"muted": b.mute(which, bool(body.get("muted")))}
        elif action == "zoom":
            return {"zoom": b.zoom(which, int(body.get("step") or 0))}
        else:
            raise core.BrowserError("switch, close, new, reopen, move, mute or zoom")
        return {}

    @route("POST", "stop")
    def stop(here, body):
        browser(here).stop()
        return {}

    @route("POST", "watch")
    def watch(here, body):
        browser(here).watch(_text(body, "page")[:64], bool(body.get("visible")))
        return {}

    @route("POST", "where")
    def where(here, body):
        return {"box": browser(here).where(int(body.get("i") or 0))}

    # every Browser's, no instance needed

    @route("POST", "scheme")
    def scheme(here, body):
        return browsers.set_scheme(_text(body, "scheme"))

    @route("GET", "logins")
    def login_sites(here, query):
        return browsers.login_sites()

    @route("POST", "logins")
    def import_logins(here, body):
        return browsers.import_logins(body.get("sites") or [])

    @route("GET", "visited")
    def suggested(here, query):
        q = str(query.get("q") or "")[:visited.LONGEST]
        return {"pages": core.in_db(lambda conn: visited.suggest(conn, q))}

    @route("POST", "visited")
    def forget(here, body):
        url = _text(body, "forget")
        core.in_db(lambda conn: visited.forget(conn, url))
        return {}

    return browsers


def _text(body: dict, key: str) -> str:
    return str(body.get(key) or "")


def _number(body: dict, key: str) -> Optional[float]:
    return None if body.get(key) is None else float(body[key])


def _ids(body: dict) -> list:
    return body["ids"] if isinstance(body.get("ids"), list) else []


def _last_message(here, channel: str) -> int:
    """The row of the agent's latest message from the user (0: none yet): where following its next one begins."""
    last = 0
    while True:
        got = here.events.read(["user_message"], after=last, channel=channel, limit=500)
        if not got:
            return last
        last = max(e["row_id"] for e in got)
        if len(got) < 500:
            return last


def frame(name: str, value: dict) -> Tuple[dict, Optional[bytes]]:
    """What a Viewer gives (core.py: ("state", state), ("frame", {data, w, h}), ("video", {t, ts, d, codec?...})), as a
    frame of the stream: its head, and the JPEG's or the chunk's bytes."""
    if name == "state":
        return {"e": "state", "s": value}, None
    if name == "frame":
        return {"e": "frame", "w": value.get("w"), "h": value.get("h")}, value.get("data") or b""
    return {"e": name, **{k: v for k, v in value.items() if k not in ("d", "seq")}}, value.get("d") or b""


class Screen:
    """A panel's stream (Response.stream): its viewer's frames as they come, until it is closed -- by the panel going
    (Galaxia then calls `close`, from another thread: the viewer left, so its wait ends) or the Browser's end."""

    def __init__(self, b: "core.Browser", viewer: "core.Viewer"):
        self.b, self.viewer = b, viewer

    def __iter__(self) -> Iterator[Tuple[dict, Optional[bytes]]]:
        try:
            while True:
                got = self.viewer.take(SCREEN_WAIT)
                if got is None:
                    return
                for name, value in got:
                    yield frame(name, value)
        finally:
            self.close()

    def close(self) -> None:
        self.b.leave(self.viewer)


# ---- what a home had before the Browser ran in a process of its own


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


if __name__ == "__main__":
    galaxia = connect()
    browsers = setup(galaxia)
    galaxia.run()
    browsers.close()                                     # its Chrome stopped with it
