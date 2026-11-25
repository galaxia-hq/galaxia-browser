"""The Browser as an app, its backend a process of its own (backend.py, on galaxia_app): driven as Galaxia drives it --
by the fake Galaxia, in the test's process: its manifest, its instances, what the user does told its agents in their
channels, their next message seen, its panel's requests and its stream's messages (their bytes raw), what a home had
before taken over once -- and served by a real dashboard on a test home (application_layer.testing), the app in its
own process: its panel's routes on the app's own origin, its stream through the dashboard, an older Browser's actor
adopted with its tabs.

Run in the app's folder: python -m unittest discover -s tests."""
import base64
import http.client
import json
import os
import sqlite3
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # the app's folder: its modules, its app.toml
sys.path.insert(0, APP)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backend  # noqa: E402
import core  # noqa: E402
import visited  # noqa: E402
from application_layer.testing import Dashboard, HomeBase  # noqa: E402
from galaxia_app.manifest import load  # noqa: E402
from galaxia_app.testing import FakeGalaxia  # noqa: E402

KEY = "0123456789abcdef"


def messages(raw: bytes) -> list:
    """The stream's body (backend.py's SCREEN) as (head, bytes) pairs, each whole one."""
    out, at = [], 0
    while len(raw) >= at + 8:
        (hn,) = struct.unpack(">I", raw[at:at + 4])
        if len(raw) < at + 8 + hn:
            break
        (dn,) = struct.unpack(">I", raw[at + 4 + hn:at + 8 + hn])
        if len(raw) < at + 8 + hn + dn:
            break
        out.append((json.loads(raw[at + 4:at + 4 + hn]), raw[at + 8 + hn:at + 8 + hn + dn]))
        at += 8 + hn + dn
    return out


class Faked(unittest.TestCase):
    """The backend run by the fake Galaxia (galaxia_app.testing), its folder in a home of the test's own (`data`); a
    folder to work in; no Chrome started (`available` said yes)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(os.path.realpath(self.tmp.name), "home")
        self.data = os.path.join(self.home, "apps", "browser", "data")
        self.root = os.path.join(os.path.realpath(self.tmp.name), "site")
        os.makedirs(self.root)
        saved = core.DATA, core.CONFIG
        self.addCleanup(lambda: setattr(core, "DATA", saved[0]) or setattr(core, "CONFIG", saved[1]))
        avail = mock.patch.object(core, "available", lambda: True)
        avail.start()
        self.addCleanup(avail.stop)

    def fake(self) -> FakeGalaxia:
        f = FakeGalaxia(backend.BrowserApp, folder=APP, data=self.data)
        self.addCleanup(f.close)
        return f


class AppTest(Faked):
    def test_its_manifest_an_agent_of_its_own_its_tools_and_a_native_page(self):
        m = load(APP)
        self.assertEqual((m.instances, m.access, m.agent.offered, m.capabilities.native_view, m.capabilities.reads),
                         ("many", "task", True, True, ("user_message",)))
        self.assertEqual(list(m.backend.command), ["python", "-m", "galaxia_app.run", "backend:BrowserApp"])
        self.assertEqual([t.name for t in m.tools], [t["name"] for t in core.TOOLS])   # tools.json: core's (make.py)
        self.assertTrue(all(t.handled_by == "backend" for t in m.tools))
        self.assertEqual(m.instructions.strip(), core.instructions().strip())            # instructions.md: core's

    def test_an_instance_is_a_browser_on_its_folder_its_things_in_the_app_s_folder(self):
        fake = self.fake()
        i = fake.open(folder=self.root)
        self.assertEqual(i.title, "site")
        self.assertEqual(fake.app.bs.config(i.id), {"key": i.id, "root": self.root, "gatherer": "group"})
        self.assertEqual((core.DATA, core.CONFIG), (self.data, os.path.join(self.home, "config.toml")))
        self.assertEqual(os.path.dirname(core.profile_dir()), self.data)            # its Chrome's profile, downloads
        self.assertEqual(os.path.dirname(core.downloads_dir()), self.data)
        with mock.patch.object(core, "available", lambda: False):
            with self.assertRaisesRegex(Exception, "no Chrome here"):
                fake.open(folder=self.root)
        with self.assertRaisesRegex(Exception, "no directory"):
            fake.open(folder=os.path.join(self.root, "gone"))

    def test_what_the_user_does_is_told_its_agents_in_their_channels(self):
        fake = self.fake()
        i = fake.open(folder=self.root)
        fake.attach(i, "c1")
        b = fake.app.bs.get(i.id)
        with mock.patch.object(core, "TELL_AFTER", 30):
            b.note('clicked button "Pay"')
        b._tell()
        rows = [r for r in fake.rows if r["type"] == "context_stream"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["properties"]["channel"], "c1")               # its agent's own, in its channel
        self.assertEqual((rows[0]["payload"]["stream"], rows[0]["payload"]["author"]), ("Browser", "the user"))
        self.assertIn('the user: clicked button "Pay"', rows[0]["payload"]["text"])

    def test_its_agents_next_message_puts_the_picks_away_and_lifts_a_stop(self):
        fake = self.fake()
        i = fake.open(folder=self.root)
        fake.attach(i, "c1")
        app, here = fake.app, fake.galaxia.at(i)
        b = app.bs.get(i.id)
        app._seen(here)                                       # where the agent's messages are now
        b.picks = [{"kind": "area", "id": "p1", "label": "an area", "box": [0, 0, 5, 5]}]
        b.halt.set()
        app._seen(here)
        self.assertTrue(b.halt.is_set())                       # no message since: as it was
        with fake.dashboard.changed:                           # the user's message to it, stored
            fake.dashboard.rows.append({"row_id": len(fake.rows) + 1, "type": "user_message", "at": 0, "text": None,
                                        "payload": {"text": "now this", "role": "user"}, "properties": {"channel": "c1"}})
        app._seen(here)
        self.assertEqual((b.picks, b.halt.is_set()), ([], False))
        self.assertIn(("events.read", {"types": ["user_message"], "after": 0, "channel": "c1", "limit": 500,
                                       "instance": i.id}), fake.calls)   # (read as its capability `reads` lets it)

    def test_a_home_s_browsers_from_before_are_taken_over_once(self):
        """The dashboard kept its Browsers before the Browser kept them itself: their tabs in dashboard.db, its
        Chrome's profile (the logins made in it) and the desktop app's mark in <home>/dashboard/ -- taken over once,
        the first time the app starts; an instance adopted with the key it had finds its tabs."""
        os.makedirs(os.path.join(self.home, "dashboard", "browser", "Default"))
        with open(os.path.join(self.home, "dashboard", "browser", "Default", "Cookies"), "w") as fh:
            fh.write("logins")
        os.symlink("otherhost-12345", os.path.join(self.home, "dashboard", "browser", "SingletonLock"))   # its Chrome's
        open(os.path.join(self.home, "dashboard", "desktop-browsers"), "w").close()
        old = os.path.join(self.home, "dashboard.db")
        conn = sqlite3.connect(old)
        conn.execute(core.SCHEMA)
        conn.execute("INSERT INTO browser (key, gatherer, root, session_id, created_at, tabs, active) VALUES "
                     "(?, 'g', ?, 'c1', 0, ?, 0)", (KEY, self.root, json.dumps([{"url": "https://example.com/", "title": "Ex"}])))
        conn.commit()
        conn.close()
        fake = self.fake()
        with open(os.path.join(core.profile_dir(), "Default", "Cookies")) as fh:
            self.assertEqual(fh.read(), "logins")                              # copied into the app's folder
        self.assertTrue(os.path.exists(os.path.join(self.home, "dashboard", "browser", "Default", "Cookies")))  # kept
        self.assertFalse(os.path.lexists(os.path.join(core.profile_dir(), "SingletonLock")))   # not the other's lock
        self.assertFalse(os.path.lexists(core.profile_dir() + ".copying"))
        self.assertEqual(core.app_marker(), os.path.join(self.data, "desktop-browsers"))
        self.assertTrue(os.path.exists(core.app_marker()))
        i = fake.dashboard.open(self.root, {"adopted": True}, gatherer="g", instance_id=KEY)
        self.assertEqual(i.id, KEY)
        self.assertEqual(fake.app.bs.get(KEY).saved, [{"url": "https://example.com/", "title": "Ex"}])
        fake.close()
        conn = sqlite3.connect(old)                            # changed there since: not copied again
        conn.execute("UPDATE browser SET tabs = '[]'")
        conn.commit()
        conn.close()
        core.in_db(lambda c: c.execute("DELETE FROM browser"))
        self.fake()
        self.assertEqual(core.in_db(lambda c: c.execute("SELECT COUNT(*) FROM browser").fetchone()[0]), 0)


class RequestTest(Faked):
    """Its panel's requests, as Galaxia hands them to the backend."""

    def setUp(self):
        super().setUp()
        self.f = self.fake()
        self.inst = self.f.open(folder=self.root)
        self.b = self.f.app.bs.get(self.inst.id)

    def post(self, path: str, body: dict):
        r = self.f.request(self.inst, "POST", path, body=json.dumps(body).encode())
        return r.status, json.loads(r.body or b"null")

    def test_what_the_panel_shows_is_answered_and_a_file_kept_for_it(self):
        self.assertEqual(self.post("choose", {"n": 7, "index": 0})[0], 409)             # a list gone
        status, got = self.post("file", {"name": "a.txt", "data": base64.b64encode(b"hi").decode()})
        self.assertEqual(status, 200)
        self.assertEqual(os.path.dirname(os.path.dirname(self.b.uploads[got["id"]])), core.uploads_dir())
        with open(self.b.uploads[got["id"]]) as fh:
            self.assertEqual(fh.read(), "hi")
        self.assertEqual(self.post("file", {"name": "a.txt", "data": "not base64!"})[0], 400)
        self.assertEqual(self.post("reveal", {"i": 3})[0], 404)
        self.post("stop", {})                                                           # the user's Esc
        self.assertTrue(self.b.state()["halted"])
        viewer = self.b.join(page="pg1", visible=True)
        self.addCleanup(self.b.leave, viewer)
        self.assertTrue(self.b.watching())
        self.post("watch", {"page": "pg1", "visible": False})                           # its panel out of sight
        self.assertFalse(self.b.watching())
        self.assertEqual(self.post("nosuch", {})[0], 404)
        self.assertEqual(self.f.request(None, "POST", "nav", body=b"{}").status, 404)  # which Browser?

    def test_a_link_its_panel_is_given_is_opened_through_its_route_and_only_a_page_on_the_web(self):
        with mock.patch.object(type(self.b), "open_link", lambda me, url: url):
            self.assertEqual(self.post("open", {"url": "https://example.com/a"}), (200, {"done": "https://example.com/a"}))
        status, got = self.post("open", {"url": "file:///etc/hosts"})
        self.assertEqual(status, 400)
        self.assertIn("not a link a Browser opens", got["error"])

    def test_its_stream_is_its_messages_each_its_head_then_its_bytes_raw(self):
        r = self.f.request(self.inst, "GET", "stream", {"page": "pg1", "native": "1"})
        self.assertEqual((r.status, r.headers.get("Content-Type")), (200, "application/octet-stream"))
        items = iter(r.stream)
        head, data = messages(next(items))[0]
        self.assertEqual((head["e"], data), ("state", b""))
        self.assertEqual(head["s"]["tabs"], [])
        jpeg = b"\xff\xd8\xff\xe0 a frame \x00\x01"
        chunk = {"t": "key", "ts": 7, "d": b"\x00\x00\x00\x01\x67", "codec": "avc1.640033", "w": 2, "h": 2, "seq": 1}
        viewer = self.b.viewers[0]
        viewer.give(frame={"data": jpeg, "w": 2, "h": 1, "seq": 1})
        got = messages(next(items))
        self.assertEqual(got, [({"e": "frame", "w": 2, "h": 1}, jpeg)])                  # its bytes as they are
        viewer.video = True
        viewer.give(chunk=chunk)
        self.assertEqual(messages(next(items)),
                         [({"e": "video", "t": "key", "ts": 7, "codec": "avc1.640033", "w": 2, "h": 2}, chunk["d"])])

    def test_its_stream_cancelled_its_page_leaves_the_browser(self):
        """The panel gone, Galaxia cancels its stream: the page no longer counts as watching the Browser (else its
        screencast would run on, and its Chrome never stop for want of use)."""
        stream = self.f.dashboard.ask("request", {"instance": self.inst.to_dict(), "method": "GET", "path": "stream",
                                                  "query": {"_here": "1", "page": "pg1"}, "body": b""})
        self.assertEqual(next(stream)["status"], 200)
        self.assertTrue(messages(next(stream)))
        self.assertEqual(len(self.b.viewers), 1)
        stream.close()
        end = time.time() + 5
        while time.time() < end and self.b.viewers:
            time.sleep(0.02)
        self.assertEqual(self.b.viewers, [])


@unittest.skipUnless(core.available(), "no Chrome here")
class ServedTest(HomeBase):
    """A dashboard on the test's home with the Browser installed, its backend a process of its own: its panel's routes
    on the app's own origin, as its panel asks them."""

    def setUp(self):
        super().setUp()
        self.root = os.path.join(os.path.realpath(self.tmp.name), "site")
        os.makedirs(self.root)
        self.d = Dashboard(apps=[APP]).within(self)
        self.inst = self.d.open("browser", "g", self.root)
        self.base = f"/api/w/g/{self.inst.id}"

    def test_its_process_is_its_own_on_its_own_folder(self):
        self.assertEqual(self.inst.title, "site")
        self.assertEqual(self.d.app_get("browser", self.inst, "config"),
                         {"key": self.inst.id, "root": self.root, "gatherer": "g"})
        pid = self.d.host.backend("browser").process.pid
        self.assertNotEqual(pid, os.getpid())                                  # not the dashboard's own

    def test_only_its_own_panel_may_post_and_an_unknown_browser_is_not_found(self):
        ask = self.d.app_ask
        self.assertEqual(ask("browser", self.inst, "POST", "nav", {"url": "x"}, origin="http://evil.example")[0], 403)
        self.assertEqual(ask("browser", self.inst, "POST", "nav", {"url": "x"}, origin="")[0], 403)
        unknown = type(self.inst)(id="0" * 16, app="browser", gatherer="g")
        self.assertEqual(ask("browser", unknown, "POST", "nav", {"url": "x"})[0], 404)
        self.assertEqual(ask("browser", self.inst, "POST", "nosuch", {})[0], 404)
        self.assertEqual(ask("browser", self.inst, "POST", "file", b"x" * 40_000_001)[0], 413)   # too large a body

    def test_the_address_bar_s_suggestions_for_every_browser(self):
        data = self.d.host.data_folder("browser")
        conn = sqlite3.connect(os.path.join(data, "browser.db"))       # the app's own database, where it keeps them
        conn.executescript(visited.SCHEMA)
        visited.visit(conn, "https://example.com/a", "A page")
        conn.commit()
        conn.close()
        ask = self.d.app_ask
        self.assertEqual(ask("browser", None, "GET", "visited?q=exam")[:2],
                         (200, {"pages": [{"url": "https://example.com/a", "title": "A page"}]}))
        self.assertEqual(ask("browser", None, "POST", "visited", {"forget": "https://example.com/a"})[0], 200)
        self.assertEqual(ask("browser", None, "GET", "visited?q=exam")[1], {"pages": []})
        self.assertEqual(ask("browser", None, "POST", "visited", {"forget": "x"}, origin="http://evil.example")[0], 403)

    def test_its_stream_comes_through_the_dashboard_its_messages_whole(self):
        port = int(self.d.origin("browser").rsplit(":", 1)[1])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        conn.request("GET", f"{self.base}/stream?page=pg1&native=1", headers={"Host": f"127.0.0.1:{port}"})
        r = conn.getresponse()
        self.assertEqual((r.status, r.getheader("content-type").split(";")[0]), (200, "application/octet-stream"))
        (hn,) = struct.unpack(">I", r.read(4))
        head = json.loads(r.read(hn))
        (dn,) = struct.unpack(">I", r.read(4))
        self.assertEqual((head["e"], dn), ("state", 0))
        self.assertEqual(head["s"]["chrome"], "own")
        conn.close()

    def test_an_older_browser_s_actor_is_adopted_and_its_tabs_copied_once(self):
        old = os.path.join(self.home, "dashboard.db")
        conn = sqlite3.connect(old)
        conn.execute(core.SCHEMA)
        conn.execute("INSERT INTO browser (key, gatherer, root, session_id, created_at, tabs, active) VALUES "
                     "(?, 'g', ?, 'c1', 0, ?, 0)", (KEY, self.root, json.dumps([{"url": "https://example.com/", "title": "Ex"}])))
        conn.commit()
        conn.close()
        self.d.close()
        data = self.d.host.data_folder("browser")
        os.remove(os.path.join(data, "browser.db"))           # the app's own: none yet, as in a home that had no app
        again = Dashboard(apps=[APP]).within(self)
        i = again.host.adopt("browser", "g", KEY, self.root, "c1")
        self.assertEqual((i.id, again.host.agents_of(i)), (KEY, ["c1"]))
        self.assertEqual(again.app_get("browser", i, "config"), {"key": KEY, "root": self.root, "gatherer": "g"})
        conn = sqlite3.connect(os.path.join(data, "browser.db"))
        self.assertEqual(json.loads(conn.execute("SELECT tabs FROM browser WHERE key = ?", (KEY,)).fetchone()[0]),
                         [{"url": "https://example.com/", "title": "Ex"}])
        conn.close()


if __name__ == "__main__":
    unittest.main()
