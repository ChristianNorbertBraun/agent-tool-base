import tempfile
import unittest
from pathlib import Path

from agent_tool_base import imap
from agent_tool_base.testing import FakeImap

MAIL = b"From: a@example.org\r\nSubject: Hallo\r\nMessage-ID: <1@example.org>\r\n\r\nText der Mail\r\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pw = Path(tmp.name) / "mail-privat.password"
        self.pw.write_text("PASSWORD\n")
        self.account = imap.Account("privat", "imap.example.org", "me@example.org", self.pw, "me@example.org",
                                    folders=("INBOX", "Archiv"))
        self.fake = FakeImap({"INBOX": {3: MAIL, 5: MAIL.replace(b"Hallo", b"Zweite"), 9: MAIL}, "Archiv": {}, "Entwürfe": {},
                              "Papierkorb": {}, "Weg": {}}, flags={"Entwürfe": "\\Drafts", "Weg": "\\Trash"}, seen={("INBOX", 5)})
        self.box = imap.Mailbox(self.account, self.fake.connect)

    def sent(self, kind):
        return [c for c in self.fake.commands if c[0] == kind]


class FolderNameTests(unittest.TestCase):
    def test_modified_utf7(self):
        for name, wire in (("INBOX", "INBOX"), ("Entwürfe", "Entw&APw-rfe"), ("A&B", "A&-B"), ("Gelöschte Elemente", "Gel&APY-schte Elemente"),
                           ("日本語", "&ZeVnLIqe-"), ("[Gmail]/Entwürfe", "[Gmail]/Entw&APw-rfe")):
            with self.subTest(name=name):
                self.assertEqual(imap.encode_folder(name), wire)
                self.assertEqual(imap.decode_folder(wire), name)

    def test_trash_names(self):
        for name in ("Trash", "Papierkorb", "INBOX.Trash", "[Gmail]/Papierkorb", "Deleted Items", "INBOX/Gelöschte Elemente", " trash "):
            self.assertTrue(imap.is_trash(name), name)
        for name in ("Spam", "INBOX.Junk", "Trash/alt", "Papierkorb/2025", "Junk-E-Mail", "Unerwünscht", "Éléments supprimés"):
            self.assertTrue(imap.is_trash(name), name)
        for name in ("INBOX", "Archiv", "Trashcan-Projekt", "Rechnungen/2026"):
            self.assertFalse(imap.is_trash(name), name)


class MailboxTests(Base):
    def test_list_is_newest_first_and_marks_nothing(self):
        found = self.box.list("INBOX", 2)
        self.assertEqual([h.id for h in found], ["7-9", "7-5"])
        self.assertEqual([h.seen for h in found], [False, True])
        self.assertIn(b"Subject: Zweite", found[1].raw)
        self.assertNotIn(b"Text der Mail", found[1].raw)
        self.assertEqual(self.sent("select"), [("select", "INBOX", True)])
        self.assertIn("BODY.PEEK[", self.sent("uid")[1][3])
        self.assertFalse(self.fake.open)

    def test_list_reads_uid_and_flags_after_the_data_too(self):
        self.fake.meta_last = True
        found = self.box.list("INBOX", 2)
        self.assertEqual([(h.id, h.seen) for h in found], [("7-9", False), ("7-5", True)])
        self.assertEqual(self.box.fetch("INBOX", "7-3"), MAIL)

    def test_list_limit_is_capped(self):
        self.fake.folders["INBOX"] = {i: MAIL for i in range(1, 60)}
        self.assertEqual(len(self.box.list("INBOX", 500)), imap.MAX_LIST)

    def test_an_empty_folder(self):
        self.assertEqual(self.box.list("Archiv"), [])

    def test_fetch_peeks_and_is_capped(self):
        self.assertEqual(self.box.fetch("INBOX", "7-5"), MAIL.replace(b"Hallo", b"Zweite"))
        self.assertEqual(self.sent("uid")[0][1:], ("FETCH", "5", f"(BODY.PEEK[]<0.{imap.MAX_FETCH}>)"))
        self.assertEqual(self.sent("select"), [("select", "INBOX", True)])
        self.fake.folders["INBOX"][5] = b"Subject: x\r\n\r\n" + b"a" * (imap.MAX_FETCH + 500)
        self.assertEqual(len(self.box.fetch("INBOX", "7-5")), imap.MAX_FETCH)

    def test_a_bad_or_stale_id_is_refused_before_any_command(self):
        for ident in ("5", "7-5 OR ALL", "7-5\r\nA1 DELETE INBOX", "", "x-y", "7-" + "9" * 11):
            with self.subTest(ident=ident), self.assertRaises(imap.MailError):
                self.box.fetch("INBOX", ident)
        self.assertEqual(self.sent("uid"), [])
        with self.assertRaisesRegex(imap.MailError, "out of date"):
            self.box.fetch("INBOX", "6-5")
        with self.assertRaisesRegex(imap.MailError, "no mail with this id"):
            self.box.fetch("INBOX", "7-4")

    def test_move(self):
        self.box.move("INBOX", "7-5", "Archiv")
        self.assertEqual(sorted(self.fake.folders["INBOX"]), [3, 9])
        self.assertEqual(len(self.fake.folders["Archiv"]), 1)
        self.assertEqual(self.sent("uid")[-1][1:], ("MOVE", "5", '"Archiv"'))

    def test_move_never_goes_to_trash(self):
        for target in ("Papierkorb", "Weg"):   # by name, and by the server's mark
            with self.subTest(target=target), self.assertRaisesRegex(imap.MailError, "trash"):
                self.box.move("INBOX", "7-5", target)
        self.assertEqual(sorted(self.fake.folders["INBOX"]), [3, 5, 9])
        self.assertFalse([c for c in self.sent("uid") if c[1] == "MOVE"])

    def test_move_never_goes_to_a_folder_the_server_marks_as_junk(self):
        self.fake.folders["Aussortiert"] = {}
        self.fake.flags["Aussortiert"] = "\\HasNoChildren \\Junk"
        with self.assertRaisesRegex(imap.MailError, "trash"):
            self.box.move("INBOX", "7-5", "Aussortiert")
        self.assertEqual(sorted(self.fake.folders["INBOX"]), [3, 5, 9])

    def test_a_password_the_sign_in_cannot_send(self):
        self.pw.write_text("gehüim")
        self.fake.password = "gehüim"
        with self.assertRaises(imap.MailError) as caught:
            self.box.list("INBOX")
        self.assertEqual(str(caught.exception), "the password of this mailbox has characters the sign-in cannot send")
        self.assertFalse(self.fake.open)

    def test_move_needs_the_servers_move(self):
        self.fake.move = False
        with self.assertRaisesRegex(imap.MailError, "cannot move"):
            self.box.move("INBOX", "7-5", "Archiv")
        self.assertEqual(sorted(self.fake.folders["INBOX"]), [3, 5, 9])

    def test_move_to_a_missing_folder_or_of_a_missing_mail(self):
        with self.assertRaisesRegex(imap.MailError, "does not exist"):
            self.box.move("INBOX", "7-5", "Gibtsnicht")
        with self.assertRaisesRegex(imap.MailError, "no mail with this id"):
            self.box.move("INBOX", "7-4", "Archiv")

    def test_draft_goes_to_the_marked_folder(self):
        self.assertEqual(self.box.append_draft(b"Subject: x\r\n\r\nhi"), "Entwürfe")
        self.assertEqual(self.fake.appended, [("Entwürfe", "(\\Draft \\Seen)", b"Subject: x\r\n\r\nhi")])

    def test_draft_folder_from_the_config_wins_and_is_never_trash(self):
        box = imap.Mailbox(imap.Account("p", "h", "u", self.pw, "me@example.org", drafts="Archiv"), self.fake.connect)
        self.assertEqual(box.append_draft(b"x"), "Archiv")
        box = imap.Mailbox(imap.Account("p", "h", "u", self.pw, "me@example.org", drafts="Papierkorb"), self.fake.connect)
        with self.assertRaises(imap.MailError):
            box.append_draft(b"x")
        self.fake.flags = {}
        with self.assertRaisesRegex(imap.MailError, "no drafts folder"):
            self.box.append_draft(b"x")
        with self.assertRaisesRegex(imap.MailError, "too long"):
            self.box.append_draft(b"x" * (imap.MAX_DRAFT + 1))

    def test_errors_are_fixed_texts_without_secrets(self):
        self.pw.write_text("WRONG-SECRET")
        with self.assertRaises(imap.MailError) as caught:
            self.box.list("INBOX")
        self.assertEqual(str(caught.exception), "the mail server refused the sign-in")
        self.assertFalse(self.fake.open)
        self.pw.unlink()
        with self.assertRaisesRegex(imap.MailError, "password file"):
            self.box.list("INBOX")
        self.pw.write_text("PASSWORD")
        self.fake.fail = "uid"
        with self.assertRaises(imap.MailError) as caught:
            self.box.list("INBOX")
        self.assertEqual(str(caught.exception), "the mail server answered in a way that was not expected")
        self.assertFalse(self.fake.open)

        def refuse(account):
            raise OSError("connection to imap.example.org refused")
        with self.assertRaises(imap.MailError) as caught:
            imap.Mailbox(self.account, refuse).list("INBOX")
        self.assertEqual(str(caught.exception), "the mail server cannot be reached")

    def test_a_folder_name_cannot_break_out_of_its_quotes(self):
        self.assertEqual(imap._quote('a"b\\c'), '"a\\"b\\\\c"')
        wire = imap._quote("a\r\nb DELETE")
        self.assertNotIn("\r", wire)
        self.assertNotIn("\n", wire)


if __name__ == "__main__":
    unittest.main()
