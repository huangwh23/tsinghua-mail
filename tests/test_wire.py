"""Offline IMAP exchange using the stdlib protocol engine and an in-memory peer."""
import imaplib
import io
from pathlib import Path
import re
import ssl
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tsinghua-mail/scripts"))
import thu_imap


HEADER = b"Subject: =?utf-8?b?5riF5Y2O?=\r\nFrom: test@example.org\r\n\r\n"
MESSAGE = HEADER + "校园通知\r\n".encode()


class Wire(imaplib.IMAP4):
    """Replace only the transport. Reject writes and any non-PEEK message read."""

    def open(self, host, port, timeout):
        self.file = io.BytesIO(b"* OK ready\r\n")
        self.commands = []

    def shutdown(self):
        self.file.close()

    def send(self, data):
        tag, cmd = data.rstrip(b"\r\n").split(b" ", 1)
        self.commands.append(cmd.split()[0])
        response = b""
        if cmd == b"CAPABILITY":
            response = b"* CAPABILITY IMAP4rev1\r\n"
        elif cmd.startswith(b"LOGIN "):
            pass
        elif cmd in (b'EXAMINE "INBOX"', b"EXAMINE INBOX"):
            response = b"* 1 EXISTS\r\n* OK [UIDVALIDITY 739] stable\r\n"
        elif cmd == b"UID SEARCH UNSEEN":
            response = b"* SEARCH 42\r\n"
        elif cmd == b"UID FETCH 42 (UID RFC822.SIZE)":
            response = b"* 1 FETCH (UID 42 RFC822.SIZE %d)\r\n" % len(MESSAGE)
        elif match := re.fullmatch(rb"UID FETCH 42 \([A-Z0-9. ]*BODY\.PEEK\[([^\]]*)\]\)", cmd):
            section = match[1]
            literal = HEADER if section.startswith(b"HEADER") else MESSAGE
            # Servers may send UID after the literal rather than in the first line.
            response = (b'* 1 FETCH (FLAGS () INTERNALDATE "13-Dec-2026 17:20:00 +0000" '
                        b'RFC822.SIZE %d BODY[%s] {%d}\r\n%s UID 42)\r\n'
                        % (len(MESSAGE), section, len(literal), literal))
        elif cmd == b"LOGOUT":
            response = b"* BYE bye\r\n"
        else:
            raise AssertionError(f"Unexpected IMAP command: {cmd!r}")
        self.file = io.BytesIO(response + tag + b" OK done\r\n")


class ReadOnlyWireTest(unittest.TestCase):
    def test_read_unseen_using_verified_tls_and_peek(self):
        account = SimpleNamespace(kind="student", host="mails.tsinghua.edu.cn",
                                  username="demo@mails.tsinghua.edu.cn")
        wire = Wire()
        with patch.object(thu_imap.imaplib, "IMAP4_SSL", return_value=wire) as tls:
            with thu_imap.connect(account, "dummy") as box:
                self.assertEqual(tls.call_args.args, (account.host, 993))
                context = tls.call_args.kwargs["ssl_context"]
                self.assertTrue(context.check_hostname)
                self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
                box.select("INBOX")
                self.assertEqual(box.validity, 739)
                self.assertEqual(box.search(unread=True), [42])
                header = box.headers([42])[42]
                self.assertTrue(header["unread"])
                self.assertEqual(header["subject"], "清华")
                self.assertEqual(header["received"], "2026-12-14T01:20:00+08:00")
                self.assertEqual(box.raw(42), MESSAGE)
        self.assertEqual(wire.commands[-1], b"LOGOUT")
        self.assertTrue(wire.file.closed)
