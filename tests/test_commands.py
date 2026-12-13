"""CLI behavior with synthetic headers, MIME data and IMAP responses."""
import contextlib
from email.message import EmailMessage
from email import policy
import imaplib
import io
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tsinghua-mail/scripts"))
import mail
import thu_imap
from thu_account import Account
from thu_imap import Mailbox, MailError


def header(uid):
    return dict(uid=uid, subject="【科研】项目申报 Ａ" if uid % 2 else "报告会",
                sender="院办 <demo@example.org>", to="someone", cc="研究组",
                received="2026-12-14T00:00:00+08:00", date="2026-12-13T11:00:00+08:00",
                size=50, unread=True, answered=False, message_id=f"<{uid}@example.org>",
                in_reply_to="", references=["<root@example.org>"])


class Commands(unittest.TestCase):
    def setUp(self):
        self.account = Account("staff", "test")
        self.box = Mock(validity=739)
        self.box.search.return_value = [5, 4, 3, 2, 1]
        self.box.headers.side_effect = lambda ids: {n: header(n) for n in ids}
        self.enterContext(patch.object(mail.thu_account, "load_account", return_value=self.account))
        self.secret = self.enterContext(patch.object(mail.thu_account, "get_password", return_value="dummy"))
        self.conn = self.enterContext(patch.object(mail, "connect", side_effect=lambda *_: contextlib.nullcontext(self.box)))

    def execute(self, *args):
        return mail.run(mail.parser().parse_args(args))

    def test_status_and_check_do_not_read_mail(self):
        with patch.object(mail.thu_account, "configured", return_value=True):
            self.assertTrue(self.execute("status")["configured"])
        self.secret.assert_not_called()
        self.conn.assert_not_called()
        self.assertEqual(self.execute("check")["mode"], "EXAMINE")
        self.box.select.assert_called_once_with("INBOX", None)
        self.box.search.assert_not_called()
        self.box.raw.assert_not_called()

    def test_subject_filters_normalization_and_pagination(self):
        query = ["list", "--query", "科研", "--subject", "a", "--from", "DEMO", "--to", "研究组",
                 "--unread", "--unanswered", "--limit", "2"]
        first = self.execute(*query)
        self.assertEqual([x["uid"] for x in first["items"]], [5, 3])
        self.assertEqual(first["scanned"], 3)
        self.assertEqual(first["next_before_uid"], 3)
        self.box.search.assert_called_once_with(unread=True, unanswered=True, since=None, before=None)
        second = self.execute(*query, "--before-uid", "3", "--validity", "739")
        self.assertEqual([x["uid"] for x in second["items"]], [1])
        self.assertIsNone(second["next_before_uid"])
        self.box.raw.assert_not_called()

    def test_search_may_have_more_even_when_page_empty(self):
        page = self.execute("list", "--scan", "2", "--subject", "不存在")
        self.assertEqual(page["items"], [])
        self.assertEqual(page["next_before_uid"], 4)
        self.box.search.return_value = []
        self.assertIsNone(self.execute("list")["next_before_uid"])

    def test_beijing_inclusive_start_exclusive_end(self):
        rows = {i: header(i) for i in (1, 2, 3, 4)}
        rows[2]["received"] = "2026-12-15T00:00:00+08:00"
        rows[3]["received"] = "2026-12-13T23:59:59+08:00"
        rows[4]["received"] = ""
        self.box.headers.side_effect = lambda _: rows
        page = self.execute("list", "--since", "2026-12-13T16:00:00Z", "--before", "2026-12-15")
        self.assertEqual(page["since"], "2026-12-14T00:00:00+08:00")
        self.assertEqual([x["uid"] for x in page["items"]], [1])
        self.assertEqual([x["uid"] for x in page["skipped"]], [5, 4])

    def test_date_order_before_auth(self):
        with self.assertRaises(MailError):
            self.execute("list", "--since", "2026-12-13", "--before", "2026-12-13")
        self.secret.assert_not_called()

    def test_beijing_today_and_rolling_window(self):
        now = mail.timestamp("2026-12-13T16:15:00Z")
        with patch.object(mail, "datetime", wraps=mail.datetime) as clock:
            clock.now.return_value = now
            today = self.execute("list", "--today")
            rolling = self.execute("list", "--hours", "24")
        self.assertEqual(today["since"], "2026-12-14T00:00:00+08:00")
        self.assertEqual(rolling["since"], "2026-12-13T00:15:00+08:00")
        self.assertEqual(today["before"], rolling["before"])

    def test_search_body_only_when_requested(self):
        self.box.raw.side_effect = [MailError("超出大小上限"), "\r\n报名截止".encode(), b"\r\nhi"]
        page = self.execute("list", "--subject", "科研", "--body", "报名", "--related", "<root@example.org>")
        self.assertEqual([x["uid"] for x in page["items"]], [3])
        self.assertEqual(self.box.raw.call_count, 3)
        self.assertEqual(len(page["skipped"]), 1)
        self.assertNotIn("body", page["items"][0])

    def test_read_long_body_then_save_named_attachment(self):
        msg = EmailMessage()
        msg["Subject"] = "申报"
        msg.set_content("申请" * 7000 + "周三截止")
        msg.add_attachment(b"test data", maintype="application", subtype="pdf", filename="../../申报.pdf")
        self.box.raw.return_value = msg.as_bytes(policy=policy.SMTP)
        a = self.execute("read", "3", "--folder", "科研", "--validity", "739")
        self.box.select.assert_called_once_with("科研", 739)
        self.assertEqual(a["next_start"], 12000)
        b = self.execute("read", "3", "--start", str(a["next_start"]))
        self.assertTrue(b["body"].endswith("周三截止"))
        self.assertIsNone(b["next_start"])
        with tempfile.TemporaryDirectory() as tmp:
            saved = self.execute("save", "3", "1", "--directory", tmp)
            target = Path(saved["saved"])
            self.assertEqual(target, Path(tmp).resolve() / "3-1-申报.pdf")
            self.assertEqual(target.read_bytes(), b"test data")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            with self.assertRaises(MailError):
                self.execute("save", "3", "1", "--directory", tmp)
            with self.assertRaises(MailError):
                self.execute("save", "3", "2", "--directory", tmp)

    def test_no_follow_or_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            original = d / "existing"
            original.write_bytes(b"old")
            (d / "1-1-abc").symlink_to(original)
            with self.assertRaises(MailError):
                mail.save_attachment(d, 1, 1, "..\\abc", b"new")
            self.assertEqual(original.read_bytes(), b"old")

    def test_server_messages_never_echoed_on_login_failure(self):
        remote = Mock(capabilities=())
        remote.login.side_effect = imaplib.IMAP4.error("secret from server")
        with patch.object(imaplib, "IMAP4_SSL", return_value=remote):
            with self.assertRaises(MailError) as caught:
                with thu_imap.connect(self.account, "dummy"):
                    self.fail()
        self.assertNotIn("secret", str(caught.exception))
        remote.logout.assert_called_once()
        remote.login.assert_called_once()

    def test_failed_session_output_is_sanitized_json(self):
        self.conn.side_effect = imaplib.IMAP4.abort("sensitive server info")
        with patch.object(sys, "argv", ["mail.py", "check"]), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(mail.main(), 1)
        self.assertNotIn("sensitive", json.loads(err.getvalue())["error"])


class Protocol(unittest.TestCase):
    def test_folder_roundtrip_and_epoch(self):
        name = '学术 & "报告"'
        encoded = thu_imap._encode_folder(name).encode()
        server = Mock()
        server.list.return_value = ("OK", [b'() "/" INBOX', b'(\\Noselect) "/" "Root"',
                                            (b'(\\Sent) "/" {15}', encoded), b''])
        server.select.return_value = ("OK", [b"0"])
        server.response.return_value = ("UIDVALIDITY", [b"99"])
        box = Mailbox(server)
        self.assertEqual(box.folders(), ["INBOX", name])
        with self.assertRaises(MailError):
            box.select(name, 98)
        self.assertTrue(server.select.call_args.kwargs["readonly"])
        self.assertTrue(server.select.call_args.args[0].isascii())
        with self.assertRaises(MailError):
            box.select("INBOX\r\nCLOSE")
        server.select.assert_called_once()

    def test_size_gate_and_invalid_uid(self):
        server = Mock()
        box = Mailbox(server)
        with self.assertRaises(MailError):
            box.raw("1:*")
        server.uid.assert_not_called()
        server.uid.return_value = ("OK", [b"1 (RFC822.SIZE 99999999 UID 50)"])
        with self.assertRaisesRegex(MailError, "32 MiB"):
            box.raw(50)
        server.uid.assert_called_once()

    def test_batch_uid_and_seen_flags(self):
        server = Mock()
        server.uid.return_value = ("OK", [
            (b"1 (UID 42 FLAGS (\\Answered \\Seen) BODY[HEADER] {2}", b"\r\n"),
            b")", (b"2 (FLAGS () BODY[HEADER] {2}", b"\r\n"), b" UID 43)"])
        rows = Mailbox(server).headers([42, 43])
        self.assertEqual(set(rows), {42, 43})
        self.assertTrue(rows[42]["answered"])
        self.assertFalse(rows[42]["unread"])
        self.assertTrue(rows[43]["unread"])


if __name__ == "__main__":
    unittest.main()
