#!/usr/bin/env python3
"""HTTP MCP tests: ephemeral localhost port, test token, offline tools only."""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "bin"))
from cityheaven_core import BUILD_TAG, CityHeavenClient
from cityheaven_http_mcp import MAX_BODY, make_server

TOKEN = "test-token-" + "x" * 32
GIRL = "https://www.cityheaven.net/tokyo/A1311/A131101/sample-shop/girlid-12345678/"


def no_fetch(url):
    raise AssertionError(f"unexpected live fetch in tests: {url}")


class HttpMcpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = make_server("127.0.0.1", 0, TOKEN,
                                 client=CityHeavenClient(fetch=no_fetch))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def request(self, method, path, body=None, token=None, raw=None):
        data = raw if raw is not None else (
            json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def rpc(self, method, params=None, mid=1, token=TOKEN):
        body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if mid is not None:
            body["id"] = mid
        return self.request("POST", "/mcp", body=body, token=token)

    def test_healthz(self):
        status, body = self.request("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok", "build": BUILD_TAG})
        self.assertIn("v2.9-20261223", BUILD_TAG)

    def test_auth_required(self):
        for token in (None, "wrong-" + "y" * 32):
            status, body = self.rpc("tools/list", token=token)
            self.assertEqual(status, 401)
            self.assertEqual(json.loads(body), {"error": "unauthorized"})

    def test_initialize_notification_tools(self):
        status, body = self.rpc("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"}}, mid=7)
        self.assertEqual(status, 200)
        msg = json.loads(body)
        self.assertEqual(msg["id"], 7)
        self.assertEqual(msg["result"]["protocolVersion"], "2025-06-18")
        self.assertIsInstance(msg["result"]["capabilities"]["tools"], dict)

        status, body = self.rpc("notifications/initialized", mid=None)
        self.assertEqual(status, 202)
        self.assertEqual(body, b"")

        status, body = self.rpc("tools/list", mid=8)
        tools = json.loads(body)["result"]["tools"]
        self.assertEqual(len(tools), 10)
        self.assertIn("find_available_casts", {t["name"] for t in tools})

        status, body = self.rpc("tools/call", {
            "name": "parse_girl_url", "arguments": {"url": GIRL}}, mid=9)
        result = json.loads(body)["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["girl_id"], "12345678")

        status, body = self.rpc("ping", mid=10)
        self.assertEqual(json.loads(body)["result"], {})

    def test_unsupported_protocol_negotiates(self):
        status, body = self.rpc("initialize", {"protocolVersion": "1999-01-01"})
        self.assertEqual(json.loads(body)["result"]["protocolVersion"], "2025-11-25")

    def test_malformed_and_oversized(self):
        status, body = self.request("POST", "/mcp", raw=b"{not json", token=TOKEN)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], -32700)

        status, _ = self.request("POST", "/mcp", raw=b"x" * (MAX_BODY + 1),
                                 token=TOKEN)
        self.assertEqual(status, 413)

    def test_paths_and_methods(self):
        self.assertEqual(self.request("GET", "/mcp")[0], 405)
        self.assertEqual(self.request("GET", "/nope")[0], 404)
        self.assertEqual(self.request("POST", "/nope", body={})[0], 404)

    def test_short_token_refused(self):
        with self.assertRaises(ValueError):
            make_server("127.0.0.1", 0, "short")


if __name__ == "__main__":
    unittest.main()
