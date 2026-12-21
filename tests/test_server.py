import contextlib
import io
import json
import unittest
from unittest import mock

from agent_tool_base import mcp, server

from agent_tool_base.testing import TOKEN, FakeConnection, request

PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
SECRET = "SECRET-IN-A-REQUEST"


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.seen, self.logged = [], []

        def handle(msg, who):
            self.seen.append((msg, who))
            if isinstance(msg, dict) and msg.get("method") == "boom":
                raise RuntimeError(f"boom {SECRET}")
            if isinstance(msg, dict) and "id" not in msg:
                return None
            return {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None, "result": {"who": who}}

        self.handle = handle
        self.handler = server.make_handler(handle, {"merlin": TOKEN, "anton": "A" * 40}, self.logged.append)

    def ask(self, **kw):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status, headers, body, conn = request(self.handler, **kw)
        self.assertEqual(err.getvalue(), "")  # nothing of a request ever reaches stderr
        return status, headers, body, conn

    def test_a_request_is_answered_for_the_client_of_its_token(self):
        status, headers, body, _ = self.ask()
        self.assertEqual((status, json.loads(body)["result"]), (200, {"who": "merlin"}))
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(headers["server"], "agent-tool")  # no trailing space, no Python version
        self.assertEqual(json.loads(self.ask(token="A" * 40)[2])["result"], {"who": "anton"})
        self.assertEqual(self.ask(path="/mcp?x=1")[0], 200)
        self.assertEqual(self.ask(headers={"Host": "localhost:8769"})[0], 200)
        self.assertEqual(self.ask(headers={"Host": "[127.0.0.1]:8769"})[0], 200)

    def test_who_may_not_ask_is_refused_before_the_body_is_read(self):
        cases = [(dict(token="x" * 40), 401), (dict(token=None), 401), (dict(token=TOKEN + "x"), 401),
                 (dict(token=TOKEN[:-1]), 401), (dict(token="é" * 40), 401),
                 (dict(headers={"Authorization": TOKEN}), 401), (dict(headers={"Authorization": f"bearer {TOKEN}"}), 401),
                 (dict(headers={"Host": "evil.example"}), 403), (dict(headers={"Host": "127.0.0.1.evil.example"}), 403),
                 (dict(headers={"Host": None}), 403), (dict(headers={"Origin": "https://evil.example"}), 403),
                 (dict(headers={"Origin": "null"}), 403), (dict(headers={"Origin": ""}), 403),
                 (dict(path="/other"), 404), (dict(path="/mcp/x"), 404)]
        for kw, status in cases:
            got, headers, _, _ = self.ask(**kw)
            self.assertEqual(got, status, kw)
            self.assertEqual(headers.get("connection"), "close", kw)
        self.assertEqual(self.seen, [])

    def test_a_refused_request_ends_the_connection_so_its_body_is_never_the_next_request(self):
        smuggled = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "boom"}).encode()
        inner = (b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer " + TOKEN.encode()
                 + b"\r\nContent-Length: " + str(len(smuggled)).encode() + b"\r\n\r\n" + smuggled)
        for kw in (dict(token="x" * 40), dict(path="/other"), dict(method="GET"), dict(headers={"Host": "evil.example"})):
            status, _, rest, _ = self.ask(raw_body=inner, **kw)
            self.assertIn(status, (401, 403, 404, 405), kw)
            self.assertNotIn(b"HTTP/1.1", rest, kw)  # one answer only
        self.assertEqual(self.seen, [])
        # after a request that was read to its end the connection goes on: both are answered
        status, _, rest, _ = self.ask(raw_body=b"{" + inner, headers={"Content-Length": "1"})
        self.assertEqual(status, 400)
        self.assertIn(b"HTTP/1.1 500", rest)

    def test_ambiguous_requests_are_refused(self):
        cases = [{"Transfer-Encoding": "chunked"}, {"Transfer-Encoding": ""}]
        for headers in cases:
            status, got, _, _ = self.ask(headers=headers)
            self.assertEqual((status, got.get("connection")), (400, "close"), headers)
        ping = json.dumps(PING).encode()
        for extra in (b"Host: evil.example\r\n", b"Host: 127.0.0.1\r\n", b"Content-Length: 0\r\n",
                      b"Content-Length: " + str(len(ping)).encode() + b"\r\n"):
            raw = (b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\n" + extra + b"Authorization: Bearer " + TOKEN.encode()
                   + b"\r\nContent-Length: " + str(len(ping)).encode() + b"\r\n\r\n" + ping)
            conn = FakeConnection(raw)
            self.handler(conn, ("127.0.0.1", 50000), None)
            self.assertTrue(conn.sent.getvalue().startswith(b"HTTP/1.1 400 "), extra)
        self.assertEqual(self.seen, [])

    def test_a_broken_request_line_gets_a_fixed_text(self):
        for first in (b"FOO-SECRET /mcp HTTP/1.1", b"GARBAGE-SECRET", b"POST /mcp HTTP/9.9-SECRET", b"POST /" + b"x" * 70_000 + b" HTTP/1.1"):
            conn = FakeConnection(first + b"\r\nHost: 127.0.0.1\r\n\r\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.handler(conn, ("127.0.0.1", 50000), None)
            sent = conn.sent.getvalue()
            if sent != b'{"error":"bad request"}':  # a line without a usable version is answered without a head
                self.assertRegex(sent[:12], rb"HTTP/1\.[01] [45]\d\d", first[:20])
            self.assertTrue(sent.endswith(b'{"error":"bad request"}'), first[:20])
            self.assertNotIn(b"SECRET", sent)
            self.assertEqual(err.getvalue(), "")

    def test_only_post(self):
        for method in ("GET", "DELETE", "PUT", "PATCH", "HEAD", "OPTIONS"):
            status, headers, _, _ = self.ask(method=method)
            self.assertEqual((status, headers.get("allow"), headers.get("connection")), (405, "POST", "close"), method)
        self.assertEqual(self.seen, [])

    def test_lengths(self):
        big = self.ask(body={"pad": "x" * 200_000})
        self.assertEqual((big[0], big[1].get("connection")), (413, "close"))
        for length in ("-1", "abc", "", "1e3", "٣", "9" * 10, "+5", "5 5", "5_0", None):
            status, headers, _, _ = self.ask(headers={"Content-Length": length})
            self.assertEqual((status, headers.get("connection")), (400, "close"), length)
        short = self.ask(raw_body=b'{"jsonrpc"', headers={"Content-Length": "50"})  # body cut short
        self.assertEqual((short[0], short[1].get("connection")), (400, "close"))
        self.assertEqual(self.seen, [])
        small = server.make_handler(self.handle, {"merlin": TOKEN}, max_body=10)
        self.assertEqual(request(small)[0], 413)

    def test_bodies_that_are_not_json(self):
        for raw in (b"{", b"\xff\xfe", b"[" * 50_000, b'{"jsonrpc": "2.0", "id": NaN, "method": "ping"}',
                    b'{"jsonrpc": "2.0", "id": -Infinity, "method": "ping"}'):
            status, _, body, _ = self.ask(raw_body=raw)
            self.assertEqual((status, json.loads(body)["error"]["code"]), (400, -32700), raw[:5])
        self.assertEqual(self.seen, [])
        self.assertEqual(self.ask(raw_body=b"")[0], 200)  # an empty body is JSON null: the endpoint says invalid request
        self.assertEqual(self.seen, [(None, "merlin")])

    def test_batches(self):
        status, _, body, _ = self.ask(body=[PING, PING])
        self.assertEqual((status, len(json.loads(body))), (200, 2))
        self.assertEqual(self.ask(body=[PING] * 11)[0], 400)
        self.assertEqual(self.ask(body=[])[0], 400)
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        self.assertEqual(self.ask(body=note)[0:3:2], (202, b""))
        self.assertEqual(self.ask(body=[note, note])[0], 202)
        self.assertEqual(len(json.loads(self.ask(body=[note, PING])[2])), 1)

    def test_a_failure_in_the_service_is_a_500_without_details(self):
        status, _, body, _ = self.ask(body={"jsonrpc": "2.0", "id": 1, "method": "boom"})
        self.assertEqual((status, body), (500, b'{"error":"internal error"}'))
        self.assertEqual(self.logged, ["request failed: RuntimeError"])
        quiet = server.make_handler(self.handle, {"merlin": TOKEN})  # no log: still no traceback
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(request(quiet, body={"jsonrpc": "2.0", "id": 1, "method": "boom"})[0], 500)
        self.assertEqual(err.getvalue(), "")

    def test_an_answer_that_cannot_be_sent_is_a_500_and_never_a_traceback(self):
        answers = {"surrogate id": {"jsonrpc": "2.0", "id": "\ud800", "result": {}},
                   "surrogate text": {"jsonrpc": "2.0", "id": 1, "result": {"text": "Rechnung \udcff Nr. 5"}}}
        for name, answer in answers.items():  # text recognition and pasted posts do contain these
            handler = server.make_handler(lambda m, who: answer, {"merlin": TOKEN}, self.logged.append)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                status, _, body, _ = request(handler)
            self.assertEqual((status, err.getvalue()), (200, ""), name)
            json.loads(body.decode("utf-8"))  # valid UTF-8 and valid JSON
        self.assertIn(b"Rechnung ? Nr. 5", body)
        for name, answer in {"a set": {"jsonrpc": "2.0", "id": 1, "result": {1, 2}},
                             "nan": {"jsonrpc": "2.0", "id": 1, "result": float("nan")}}.items():
            handler = server.make_handler(lambda m, who: answer, {"merlin": TOKEN}, self.logged.append)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                status, _, body, _ = request(handler)
            self.assertEqual((status, body, err.getvalue()), (500, b'{"error":"internal error"}', ""), name)
        self.assertEqual(self.logged, ["request failed: TypeError", "request failed: ValueError"])

    def test_umlauts_travel_as_utf8(self):
        handler = server.make_handler(lambda m, who: {"jsonrpc": "2.0", "id": 1, "result": "Kündigung"}, {"merlin": TOKEN})
        body = request(handler)[2]
        self.assertIn("Kündigung".encode(), body)

    def test_a_slow_client_is_dropped(self):
        self.assertEqual(self.ask()[3].timeout, server.TIMEOUT)
        quick = server.make_handler(self.handle, {"merlin": TOKEN}, timeout=5)
        self.assertEqual(request(quick)[3].timeout, 5)

        class Stalled(FakeConnection):  # sends the head, then nothing more
            def makefile(self, mode, *args, **kwargs):
                stream = super().makefile(mode, *args, **kwargs)
                if "r" in mode:
                    read = stream.readline
                    stream.readline = lambda *a: read(*a) or (_ for _ in ()).throw(TimeoutError("timed out"))
                return stream

        self.seen.clear()
        for raw in (b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\n", b"POST /mc"):
            conn, err = Stalled(raw), io.StringIO()
            with contextlib.redirect_stderr(err):
                self.handler(conn, ("127.0.0.1", 50000), None)  # returns: the connection is given up
            self.assertEqual(err.getvalue(), "")
        self.assertEqual(self.seen, [])

    def test_it_needs_clients_with_tokens_of_their_own(self):
        for tokens in ({}, {"a": ""}, {"a": "   "}, {"a": None}, {"a": TOKEN, "b": TOKEN}):
            with self.subTest(tokens), self.assertRaises(ValueError):
                server.make_handler(self.handle, tokens)

    def test_a_connection_that_breaks_is_one_line_without_details(self):
        made = server.Server.__new__(server.Server)
        made.log = self.logged.append
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for error in (BrokenPipeError("peer went away"), ConnectionResetError(), RuntimeError(f"x {SECRET}")):
                try:
                    raise error
                except Exception:
                    made.handle_error(None, ("127.0.0.1", 50000))
        self.assertEqual((err.getvalue(), self.logged), ("", ["connection failed: RuntimeError"]))

    def test_with_an_endpoint(self):
        endpoint = mcp.Endpoint("svc", "1.0.0", lambda who: [], lambda name, args, who: mcp.text(f"{name} for {who}"))
        handler = server.make_handler(endpoint.handle, {"merlin": TOKEN})
        call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "x", "arguments": {}}}
        self.assertEqual(json.loads(request(handler, body=call)[2])["result"], mcp.text("x for merlin"))

    def test_serve_binds_loopback_only(self):
        with mock.patch.object(server, "Server") as made, mock.patch.object(server.threading, "Thread") as thread:
            got = server.serve(self.handle, {"merlin": TOKEN}, 8769, self.logged.append, max_body=5)
        self.assertEqual(made.call_args.args[0], ("127.0.0.1", 8769))
        self.assertIs(got, made.return_value)
        self.assertTrue(server.Server.daemon_threads)
        self.assertTrue(thread.call_args.kwargs["daemon"])
        thread.return_value.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
