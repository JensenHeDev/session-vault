from http.client import HTTPConnection
import json
from threading import Thread
import unittest

from session_vault.__main__ import Server
from session_vault.demo import examples
from session_vault.vault import Vault


class LocalService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(0, Vault([], demo=examples()))
        cls.worker = Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.worker.join()
        cls.server.server_close()

    def request(self, path, body=None, **headers):
        conn = HTTPConnection(self.server.host, timeout=3)
        try:
            conn.request("GET" if body is None else "POST", path, body,
                         {"Content-Type":"application/json","X-Session-Vault":"1",**headers})
            response = conn.getresponse()
            self.assertEqual(response.getheader("Cache-Control"),"no-store")
            return response.status, response.read()
        finally:
            conn.close()

    def test_web_bundle_only(self):
        for name in ["/", "/style.css", "/app.js", "/icons.js", "/mark.svg"]:
            status, body = self.request(name)
            self.assertEqual(status, 200)
            self.assertTrue(body)
        self.assertEqual(self.request("/vault.py")[0], 404)

    def test_origin_restrictions(self):
        self.assertEqual(self.server.server_address[0],"127.0.0.1")
        for headers in [{"Origin":"https://test.invalid"}, {"Host":"test.invalid"},
                        {"X-Session-Vault":""}, {"Sec-Fetch-Site":"cross-site"}]:
            self.assertEqual(self.request("/api/query","{}",**headers)[0],403)

    def test_queries_and_details(self):
        status, raw = self.request("/api/query", json.dumps({"q":"database"}))
        data = json.loads(raw)
        self.assertEqual(status,200)
        self.assertTrue(data["demo"])
        self.assertEqual(len(data["rows"]),4)
        key = data["rows"][0]["id"]
        status, raw = self.request("/api/detail", json.dumps({"id":key}))
        self.assertEqual(status,200)
        self.assertIn("会话事实摘录", json.loads(raw)["markdown"])
        self.assertNotIn(b"database", raw)

    def test_search_is_never_echoed_or_used_as_a_path(self):
        probe = "synthetic-contact-marker"
        status, body = self.request("/api/query", json.dumps({"q":probe}))
        self.assertEqual(status, 200)
        self.assertNotIn(probe.encode(),body)
        self.assertEqual(json.loads(body)["rows"],[])
        self.assertEqual(self.request("/api/query?q=" + probe)[0],404)
        self.assertEqual(self.request("/api/detail",json.dumps({"id":"../" + probe}))[0],404)

    def test_validation(self):
        for value in ["[]", "invalid", '{"q":42}', json.dumps({"q":"x"*201})]:
            self.assertEqual(self.request("/api/query", value)[0], 400)
        self.assertEqual(self.request("/api/query","x"*4100)[0], 413)
        self.assertEqual(self.request("/api/detail",'{"id":"missing"}')[0], 404)
