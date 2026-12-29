import json
import tempfile
import unittest
from pathlib import Path

from agent_tool_base import mailcheck

SECRET = "CHECK-TOKEN-SECRET-0123456789"
URL = "http://127.0.0.1:8768/mcp"


def answer(text, error=False, status=200):
    return status, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}], "isError": error}}).encode()


class CheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conf = Path(tmp.name)
        (self.conf / mailcheck.TOKEN_FILE).write_text(SECRET + "\n")
        self.calls, self.reply = [], answer("ok")

    def post(self, url, headers, body, timeout):
        self.calls.append((url, headers, json.loads(body), timeout))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def check(self, **table):
        return mailcheck.load({"url": URL, **table}, self.conf, post=self.post)

    def test_one_tool_call_with_the_token(self):
        self.assertEqual(self.check(timeout_seconds=9)("Betreff: x\n\nText"), "ok")
        (url, headers, body, timeout), = self.calls
        self.assertEqual((url, timeout, headers["Authorization"]), (URL, 9, f"Bearer {SECRET}"))
        self.assertEqual(body["params"], {"name": "gregory_check", "arguments": {"text": "Betreff: x\n\nText"}})
        self.reply = answer("suspicious")
        self.assertEqual(self.check()("x"), "suspicious")

    def test_anything_else_is_no_verdict(self):
        replies = [answer("ok", error=True), answer("OK"), answer("ok "), answer("rejected: the limit is used up", error=True),
                   answer("ok", status=401), answer("ok", status=500), (200, b"not json"), (200, b"{}"), (200, b'{"result": {"content": []}}'),
                   (200, b'{"error": {"code": -32602, "message": "unknown tool"}}'), (200, b"x" * (mailcheck.MAX_ANSWER + 1)),
                   (200, json.dumps({"result": {"content": [{"text": "ok"}], "isError": "no"}}).encode()),
                   OSError("connection refused"), TimeoutError()]
        for reply in replies:
            with self.subTest(reply=str(reply)[:50]):
                self.reply = reply
                with self.assertRaises(mailcheck.CheckError) as caught:
                    self.check()("TEXT-OF-THE-MAIL")
                for gone in (SECRET, "TEXT-OF-THE-MAIL", "8768", "limit"):
                    self.assertNotIn(gone, str(caught.exception))

    def test_without_a_token_nothing_is_sent(self):
        for content in (None, "", "two words", "line\nbreak"):
            path = self.conf / mailcheck.TOKEN_FILE
            path.unlink(missing_ok=True)
            if content is not None:
                path.write_text(content)
            with self.subTest(content=content), self.assertRaisesRegex(mailcheck.CheckError, "token for the check is missing"):
                self.check()("x")
        self.assertEqual(self.calls, [])

    def test_config(self):
        self.assertIsNone(mailcheck.load(None, self.conf))
        for table in ("x", {"url": "https://example.org/mcp"}, {"url": "http://localhost:8768/mcp"}, {"url": "http://127.0.0.1:8768/other"},
                      {"url": "http://127.0.0.1.evil.example:8768/mcp"}, {"url": URL, "timeout_seconds": 1}, {"url": URL, "timeout_seconds": True},
                      {"url": URL, "token": "x"}, {}, {"url": 5}):
            with self.subTest(table=table), self.assertRaises(ValueError):
                mailcheck.load(table, self.conf)

    def test_the_real_request_uses_no_proxy_and_follows_no_redirect(self):
        from unittest import mock
        import urllib.request
        built = []

        class Stop(Exception):
            pass

        def build(*handlers):
            built.extend(handlers)
            raise Stop()
        with mock.patch.object(urllib.request, "build_opener", build), self.assertRaises(Stop):
            mailcheck._post(URL, {}, b"{}", 5)
        self.assertEqual([type(h) for h in built], [urllib.request.ProxyHandler, mailcheck._NoRedirect])
        self.assertEqual(built[0].proxies, {})
        self.assertIsNone(built[1].redirect_request(None, None, 302, "Found", {}, "http://evil.example/"))

    def test_a_broken_answer_of_the_http_layer_is_no_verdict(self):
        import http.client
        self.reply = http.client.IncompleteRead(b"")
        with self.assertRaises(mailcheck.CheckError):
            self.check()("x")

    def test_credential(self):
        cred = mailcheck.credential(self.conf)
        self.assertEqual((cred.name, cred.kind, cred.files), ("mailcheck", "bearer", (self.conf / "mailcheck.token",)))


if __name__ == "__main__":
    unittest.main()
