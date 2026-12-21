import datetime as dt
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from agent_tool_base import access

NOW = dt.datetime(2026, 12, 14, 9, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))
SECRET = "CLIENT-TOKEN-SECRET" * 3


class FakeBridge:
    def access(self, who):
        tools = [{"name": "a_read", "group": "a", "class": "own-read"}]
        return tools + ([{"name": "a_post", "group": "a", "class": "outward-write"}] if who == "merlin" else [])


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"
        self.out.mkdir()

    def put(self, name, day=None):
        path = self.root / name
        path.write_text(SECRET)
        if day:
            when = dt.datetime.fromisoformat(day + "T12:00:00+00:00").timestamp()
            os.utime(path, (when, when))
        return path


class ReportTests(Base):
    def report(self, **kw):
        files = {"merlin": self.put("token-merlin", "2026-11-02"), "anton": self.put("token-anton", "2026-12-01")}
        creds = [access.Credential("google", "oauth", (self.put("g1", "2026-10-01"), self.put("g2", "2026-10-05")),
                                   ("calendar.readonly",)),
                 access.Credential("gone", "api-key", (self.root / "missing",)),
                 access.Credential("half", "cookie", (self.put("c1"), self.root / "missing")),
                 access.Credential("nothing", "bearer", ())]
        return access.report("svc", "9.9.9", FakeBridge(), files, creds, NOW, **kw)

    def test_the_whole_report(self):
        self.assertEqual(self.report(), {
            "schema": 1, "service": "svc", "version": "9.9.9", "written": "2026-12-14T08:00:00Z",
            "clients": [
                {"name": "anton", "token_changed": "2026-12-01",
                 "tools": [{"name": "a_read", "group": "a", "class": "own-read"}]},
                {"name": "merlin", "token_changed": "2026-11-02",
                 "tools": [{"name": "a_read", "group": "a", "class": "own-read"},
                           {"name": "a_post", "group": "a", "class": "outward-write"}]}],
            "credentials": [
                {"name": "google", "kind": "oauth", "present": True, "changed": "2026-10-05", "scopes": ["calendar.readonly"]},
                {"name": "gone", "kind": "api-key", "present": False, "changed": None, "scopes": []},
                {"name": "half", "kind": "cookie", "present": False, "changed": None, "scopes": []},
                {"name": "nothing", "kind": "bearer", "present": False, "changed": None, "scopes": []}]})

    def test_no_secret_and_no_path(self):
        text = json.dumps(self.report())
        self.assertNotIn(SECRET, text)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn("token-merlin", text)

    def test_extra_is_checked_and_left_out_when_empty(self):
        for extra in (None, lambda name: {}, lambda name: None):
            self.assertNotIn("extra", self.report(extra=extra)["clients"][0])
        got = self.report(extra=lambda name: {"asks_per_day": 30, "mode": "x-1.b"})
        self.assertEqual(got["clients"][1]["extra"], {"asks_per_day": 30, "mode": "x-1.b"})
        bad = [{"Key": 1}, {"a b": 1}, {"n": -1}, {"n": 10 ** 10}, {"n": True}, {"n": 1.5}, {"t": "two words"},
               {"t": "/home/x"}, {"t": ""}, {"t": "x" * 65}, {"n": None}, {"n": [1]}, ["n"], "n",
               {f"k{i}": i for i in range(9)}, {1: 1}]
        for extra in bad:
            with self.subTest(extra), self.assertRaises(ValueError):
                self.report(extra=lambda name: extra)

    def test_the_classes(self):
        self.assertEqual(access.CLASSES, ("own-read", "foreign-read", "internal-write", "outward-write"))
        self.assertEqual(access.SCHEMA, 1)


class WriteTests(Base):
    def test_the_file_is_replaced_in_one_step_and_readable_by_everyone(self):
        (self.out / "svc.json").write_text("old")
        target = access.write({"schema": 1, "service": "svc", "note": "Grüße"}, self.out, "svc")
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"schema": 1, "service": "svc", "note": "Grüße"})
        self.assertIn("Grüße", target.read_text(encoding="utf-8"))
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual([p.name for p in self.out.iterdir()], ["svc.json"])  # no temporary file is left

    def test_a_failure_leaves_no_temporary_file_and_the_old_report(self):
        (self.out / "svc.json").write_text("old")
        with self.assertRaises(TypeError):
            access.write({"bad": object()}, self.out, "svc")
        self.assertEqual([p.name for p in self.out.iterdir()], ["svc.json"])
        self.assertEqual((self.out / "svc.json").read_text(), "old")

    def test_a_directory_that_does_not_exist_is_an_os_error(self):
        with self.assertRaises(OSError):
            access.write({}, self.root / "none", "svc")


if __name__ == "__main__":
    unittest.main()
