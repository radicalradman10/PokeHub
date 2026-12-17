"""The PokeHub helper: a real server on 127.0.0.1, a free port, in a thread."""

import http.client
import json
import os
import shutil
import tempfile
import threading
import time
import unittest

from _load import load, ROOT, FIX

hub = load("pokehub", "pokehub")
FX = os.path.join(FIX, "card-resale")
CFG_PATH = os.path.join(ROOT, "card-budget", "config.example.json")


class Serve(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = os.path.join(self.tmp, "cards")
        os.makedirs(self.d)
        for f in ("collection.csv", "prices.csv", "drops.json", "ledger.csv"):
            shutil.copy(os.path.join(FX, f), os.path.join(self.d, f))
        shutil.copy(CFG_PATH, os.path.join(self.d, "config.json"))
        self.out = os.path.join(self.tmp, "pokehub.html")
        self.httpd, self.token = hub.make_server(self.d, self.out)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        shutil.rmtree(self.tmp)

    def req(self, method, path, body=None, token=True, host=None, origin=None, headers=None):
        h = {"Host": host or "127.0.0.1:%d" % self.port}
        if token:
            h["X-PokeHub-Token"] = self.token if token is True else token
        if origin:
            h["Origin"] = origin
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.request(method, path, body=body, headers=h)
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def base(self):
        return hub.settings_current(self.d)["base"]

    def test_get_page_has_the_token(self):
        status, body = self.req("GET", "/", token=False)
        self.assertEqual(status, 200)
        self.assertIn(('"edit":{"token":"%s"' % self.token).encode(), body)
        with open(self.out, encoding="utf-8") as fh:
            self.assertNotIn(self.token, fh.read())          # the file on disk never holds the token

    def test_post_without_token_is_403(self):
        self.assertEqual(self.req("POST", "/api/ping", b"", token=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/ping", b"", token="wrong")[0], 403)

    def test_wrong_host_is_403(self):
        self.assertEqual(self.req("GET", "/", token=False, host="evil.example:%d" % self.port)[0], 403)
        self.assertEqual(self.req("POST", "/api/ping", b"", host="localhost:%d" % self.port)[0], 403)

    def test_wrong_host_does_not_keep_the_helper_alive(self):
        self.httpd.hub["last"] = 0
        self.req("GET", "/", token=False, host="evil.example:%d" % self.port)
        self.assertEqual(self.httpd.hub["last"], 0)

    def test_unexpected_save_error_is_a_500(self):
        real = hub.settings_save
        hub.settings_save = lambda *a: 1 / 0
        try:
            status, body = self.req("POST", "/api/settings", {"base": "x", "config": {}})
        finally:
            hub.settings_save = real
        self.assertEqual(status, 500)
        self.assertIn(b"could not save", body)

    def test_foreign_origin_is_403(self):
        self.assertEqual(self.req("POST", "/api/ping", b"", origin="https://evil.example")[0], 403)
        self.assertEqual(self.req("POST", "/api/ping", b"", origin="http://127.0.0.1:%d" % self.port)[0], 204)

    def test_big_body_is_413(self):
        try:
            self.assertEqual(self.req("POST", "/api/settings", b"x" * 70000)[0], 413)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass   # Windows may cut the upload once the helper refuses it unread: still refused

    def test_good_save_writes_and_rebuilds(self):
        status, body = self.req("POST", "/api/settings",
                                {"config": {"budget.max_price_by_type.etb": 55}, "base": self.base()})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["settings"]["config"]["budget.max_price_by_type.etb"], 55)
        with open(os.path.join(self.d, "config.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["budget"]["max_price_by_type"]["etb"], 55)
        with open(self.out, encoding="utf-8") as fh:
            self.assertIn('"budget.max_price_by_type.etb":55', fh.read())

    def test_stale_base_is_409(self):
        status, body = self.req("POST", "/api/settings", {"config": {"budget.reserve": 5}, "base": "0" * 64})
        self.assertEqual(status, 409)
        self.assertTrue(json.loads(body)["conflict"])

    def test_bad_value_is_400_with_errors(self):
        status, body = self.req("POST", "/api/settings", {"config": {"budget.reserve": -1}, "base": self.base()})
        self.assertEqual(status, 400)
        self.assertIn("budget.reserve", json.loads(body)["errors"]["config"])
        self.assertEqual(self.req("POST", "/api/settings", b"{not json")[0], 400)

    def test_unknown_paths_are_404(self):
        self.assertEqual(self.req("GET", "/../config.json", token=False)[0], 404)
        self.assertEqual(self.req("POST", "/api/other", b"{}")[0], 404)


class Idle(unittest.TestCase):
    def test_idle_exit(self):
        tmp = tempfile.mkdtemp()
        try:
            httpd, _ = hub.make_server(tmp, os.path.join(tmp, "p.html"), idle=0.3)
            t0 = time.monotonic()
            self.assertEqual(hub.run_until_idle(httpd, tick=0.05), "idle")
            self.assertLess(time.monotonic() - t0, 3)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()


class Open(unittest.TestCase):
    """`open` hands the window to the helper, and falls back to the file when the helper can't start."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.d = os.path.join(self.tmp, "cards")
        os.makedirs(self.d)
        for f in ("collection.csv", "prices.csv", "drops.json", "ledger.csv"):
            shutil.copy(os.path.join(FX, f), os.path.join(self.d, f))
        self.opened, self.spawned = [], []
        self._ow, self._ss = hub.open_window, hub.spawn_serve
        hub.open_window = lambda page: self.opened.append(page) or "test browser"

    def tearDown(self):
        hub.open_window, hub.spawn_serve = self._ow, self._ss
        shutil.rmtree(self.tmp)

    def log(self):
        with open(os.path.join(self.d, "state", "pokehub-app.log"), encoding="utf-8") as fh:
            return fh.read()

    def test_open_starts_the_helper(self):
        hub.spawn_serve = lambda d, out=None: self.spawned.append(d) or True
        self.assertEqual(hub.cmd_open(self.d), 0)
        self.assertEqual((len(self.spawned), self.opened), (1, []))
        self.assertIn("opened with the helper", self.log())

    def test_open_falls_back_to_the_file(self):
        hub.spawn_serve = lambda d, out=None: False
        self.assertEqual(hub.cmd_open(self.d), 0)
        self.assertEqual(len(self.opened), 1)
        self.assertTrue(self.opened[0].endswith("pokehub.html"))
        self.assertIn("opened with test browser", self.log())

    def test_the_log_keeps_the_last_lines(self):
        for i in range(5):
            hub._log(self.d, "line %d" % i, keep=3)
        self.assertEqual([x.split("  ", 1)[1] for x in self.log().splitlines()], ["line 2", "line 3", "line 4"])
