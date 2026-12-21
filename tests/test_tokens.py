import tempfile
import unittest
from pathlib import Path

from agent_tool_base import tokens

SECRET = "S3cret-token_" + "x" * 30


class TokenTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conf = Path(tmp.name) / "private-config-dir"
        self.conf.mkdir()

    def put(self, name, text=SECRET):
        (self.conf / name).write_text(text + "\n")

    def test_every_token_file_is_a_client(self):
        self.put("token-merlin")
        self.put("token-anton-2", "B" * 32)
        self.put("config.toml", "x")
        (self.conf / "token-dir").mkdir()
        self.assertEqual(tokens.files(self.conf), {"anton-2": self.conf / "token-anton-2", "merlin": self.conf / "token-merlin"})
        self.assertEqual(tokens.load_all(self.conf), {"anton-2": "B" * 32, "merlin": SECRET})

    def test_no_client_is_an_error_that_does_not_show_the_path(self):
        with self.assertRaises(tokens.TokenError) as e:
            tokens.load_all(self.conf)
        self.assertEqual(str(e.exception), "no token file (token-<client>) in private-config-dir")
        self.assertEqual(tokens.files(self.conf), {})

    def test_odd_client_names_are_refused(self):
        for name in ("token-Merlin", "token-", "token-a b", "token-a.b", "token-" + "a" * 41, "token--x"):
            (self.conf / name).write_text(SECRET)
            with self.subTest(name), self.assertRaisesRegex(tokens.TokenError, "lowercase letters, digits and dashes"):
                tokens.files(self.conf)
            (self.conf / name).unlink()

    def test_what_is_not_a_token_is_refused_without_showing_it(self):
        bad = {"short": "a" * 31, "space": "a" * 20 + " " + "b" * 20, "umlaut": "ä" * 40, "empty": "", "slash": "a/" * 20}
        for name, text in bad.items():
            self.put("token-merlin", text)
            with self.subTest(name), self.assertRaises(tokens.TokenError) as e:
                tokens.load(self.conf / "token-merlin")
            self.assertEqual(str(e.exception), "token-merlin is not a token (too short or odd characters)")
        (self.conf / "token-merlin").write_bytes(b"\xff" * 40)
        with self.assertRaisesRegex(tokens.TokenError, "^cannot read token-merlin$"):
            tokens.load(self.conf / "token-merlin")
        with self.assertRaisesRegex(tokens.TokenError, "^cannot read token-none$"):
            tokens.load(self.conf / "token-none")

    def test_two_clients_never_share_a_token(self):
        self.put("token-merlin")
        self.put("token-anton")
        with self.assertRaises(tokens.TokenError) as e:
            tokens.load_all(self.conf)
        self.assertEqual(str(e.exception), "two clients have the same token: every client needs its own")
        self.assertEqual(sorted(tokens.files(self.conf)), ["anton", "merlin"])  # the report still lists both

    def test_a_token_error_is_a_value_error(self):
        self.assertTrue(issubclass(tokens.TokenError, ValueError))


if __name__ == "__main__":
    unittest.main()
