import unittest

from agent_tool_base import mcp

TOOLS = [{"name": "a_read", "description": "Reads.", "inputSchema": {"type": "object"}}]


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def call(name, args, who):
            self.calls.append((name, args, who))
            if name != "a_read":
                raise mcp.unknown_tool()
            return mcp.text("done")

        self.endpoint = mcp.Endpoint("svc", "1.2.3", lambda who: TOOLS if who == "merlin" else [], call)

    def ask(self, method, params=None, who="merlin", msg_id=1):
        msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            msg["params"] = params
        return self.endpoint.handle(msg, who)

    def test_initialize_names_the_service_and_agrees_on_a_version(self):
        out = self.ask("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual(out["serverInfo"], {"name": "svc", "version": "1.2.3"})
        self.assertEqual(out["protocolVersion"], "2025-06-18")
        self.assertEqual(out["capabilities"], {"tools": {}})
        for odd in ({"protocolVersion": "1999-01-01"}, {"protocolVersion": ["2025-06-18"]}, {}, None, [], "x", 3):
            self.assertEqual(self.ask("initialize", odd)["result"]["protocolVersion"], mcp.PROTOCOL, odd)

    def test_ping_and_the_tool_list_of_the_client(self):
        self.assertEqual(self.ask("ping"), {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(self.ask("tools/list")["result"], {"tools": TOOLS})
        self.assertEqual(self.ask("tools/list", who="anton")["result"], {"tools": []})

    def test_a_tool_call_reaches_the_service_with_the_client_of_the_token(self):
        out = self.ask("tools/call", {"name": "a_read", "arguments": {"x": 1, "who": "root"}}, who="anton", msg_id="abc")
        self.assertEqual(out, {"jsonrpc": "2.0", "id": "abc", "result": mcp.text("done")})
        self.assertEqual(self.calls, [("a_read", {"x": 1, "who": "root"}, "anton")])
        self.assertEqual(self.ask("tools/call", {"name": "a_read"})["result"], mcp.text("done"))  # no arguments
        for nothing in (None, [], "", 0, False):  # what clients send when a tool takes no arguments
            self.assertEqual(self.ask("tools/call", {"name": "a_read", "arguments": nothing})["result"], mcp.text("done"))
        self.assertEqual(self.calls[-1], ("a_read", {}, "merlin"))

    def test_what_is_not_a_tool_call_never_reaches_the_service(self):
        for params in ({"name": ["a_read"], "arguments": {}}, {"name": None}, {"arguments": {}}, {"name": 5}):
            self.assertEqual(self.ask("tools/call", params)["error"], {"code": -32602, "message": "unknown tool"}, params)
        for params in ([], "x", 3, True, {"name": "a_read", "arguments": [1]}, {"name": "a_read", "arguments": "x"},
                       {"name": "a_read", "arguments": 7}):
            self.assertEqual(self.ask("tools/call", params)["error"], {"code": -32602, "message": "invalid params"}, params)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.ask("tools/call", {"name": "other", "arguments": {}})["error"],
                         {"code": -32602, "message": "unknown tool"})

    def test_unknown_methods_and_broken_messages(self):
        self.assertEqual(self.ask("resources/list")["error"]["code"], -32601)
        self.assertEqual(self.ask(None)["error"]["code"], -32601)
        self.assertEqual(self.ask(["ping"])["error"]["code"], -32601)
        for msg in (None, 3, "ping", [], {"id": 1, "method": "ping"}, {"jsonrpc": "1.0", "id": 1, "method": "ping"}):
            self.assertEqual(self.endpoint.handle(msg, "merlin"),
                             {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}, msg)
        for bad_id in ({"a": 1}, [1], True):
            out = self.endpoint.handle({"jsonrpc": "2.0", "id": bad_id, "method": "ping"}, "merlin")
            self.assertEqual((out["id"], out["error"]["code"]), (None, -32600), bad_id)
        self.assertEqual(self.ask("ping", msg_id=None), {"jsonrpc": "2.0", "id": None, "result": {}})

    def test_a_notification_gets_no_answer_and_runs_nothing(self):
        self.assertIsNone(self.endpoint.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, "merlin"))
        self.assertIsNone(self.endpoint.handle(
            {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "a_read", "arguments": {}}}, "merlin"))
        self.assertEqual(self.calls, [])

    def test_text(self):
        self.assertEqual(mcp.text("ä"), {"content": [{"type": "text", "text": "ä"}], "isError": False})
        self.assertTrue(mcp.text("no", error=True)["isError"])


if __name__ == "__main__":
    unittest.main()
