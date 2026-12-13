"""No real Keychain, user configuration, or login is touched here."""

import ctypes as c
import json
import stat
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tsinghua-mail/scripts"))
import thu_account as account


class AccountTests(unittest.TestCase):
    def setUp(self):
        private = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(private) / "tsinghua-mail/account.json"
        self.enterContext(patch.object(account, "_CONFIG", self.path))
        self.sec, self.cf = Mock(), Mock()
        self.frameworks = self.enterContext(
            patch.object(account, "_frameworks", return_value=(self.sec, self.cf)))
        self.enterContext(patch.object(sys, "platform", "darwin"))
        for stream in ("stdin", "stderr", "stdout"):
            self.enterContext(patch.object(sys, stream, Mock(isatty=lambda: True)))
        self.password = self.enterContext(
            patch("getpass.getpass", return_value="sample $ecret!"))
        self.prompt = self.enterContext(patch("builtins.input", side_effect=["1", "test"]))
        self.find = self.sec.SecKeychainFindGenericPassword
        self.find.return_value = account._NOT_FOUND
        self.sec.SecKeychainAddGenericPassword.return_value = 0

    def test_hosts_and_login_names(self):
        for kind, login, host in (
                ("staff", "test", "mail.tsinghua.edu.cn"),
                ("student", "test", "mails.tsinghua.edu.cn"),
                ("staff", "test@tsinghua.edu.cn", "mail.tsinghua.edu.cn"),
                ("staff", "test@mail.tsinghua.edu.cn", "mail.tsinghua.edu.cn"),
                ("student", "test@mails.tsinghua.edu.cn", "mails.tsinghua.edu.cn")):
            a = account.Account(kind, login)
            self.assertEqual((a.host, a.username), (host, login))
        for login in ("", "a@other.edu.cn", "a\r\nb", "a@mails.tsinghua.edu.cn",
                      "a@tsinghua.edu.cn.invalid", "a@", None):
            with self.assertRaises(account.AccountError):
                account.Account("staff", login)

    def test_invalid_or_unsafe_config(self):
        self.assertFalse(account.configured())
        with self.assertRaises(account.AccountError):
            account.load_account()
        self.path.parent.mkdir(mode=0o700)
        self.path.touch(mode=0o600)
        for data in ("{", "[]", '{"kind":"student","username":"a","host":"evil"}',
                     '{"kind":"staff","username":"a","password":"private"}',
                     '{"kind":[],"username":"a"}', '{"kind":"staff","username":[]}'):
            self.path.write_text(data)
            with self.assertRaises(account.AccountError):
                account.load_account()
        self.path.write_text('{"kind":"student","username":"a"}')
        self.path.chmod(0o644)
        with self.assertRaises(account.AccountError):
            account.load_account()
        alt = self.path.rename(self.path.with_suffix(".other"))
        alt.chmod(0o600)
        self.path.symlink_to(alt)
        with self.assertRaises(account.AccountError):
            account.load_account()
        self.frameworks.assert_not_called()

    def test_new_setup_uses_private_metadata_only(self):
        account.setup()
        self.assertTrue(account.configured())
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.path.read_text()), {"kind": "staff", "username": "test"})
        self.assertEqual(account.load_account(), account.Account("staff", "test"))
        args = self.sec.SecKeychainAddGenericPassword.call_args.args
        self.assertEqual((args[2], args[4], args[6]), (b"tsinghua-mail", b"staff:test", b"sample $ecret!"))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_no_piped_secrets_or_fallback_echo(self):
        with patch.object(sys, "stdin", Mock(isatty=lambda: False)):
            with self.assertRaises(account.AccountError):
                account.setup()
        self.prompt.assert_not_called()
        self.password.assert_not_called()
        self.password.side_effect = lambda *_: warnings.warn("echo", account.getpass.GetPassWarning)
        with self.assertRaises(account.AccountError):
            account.setup()
        self.assertFalse(self.path.parent.exists())
        self.frameworks.assert_not_called()

    def test_confirmation_and_failed_update_preserve_existing_login(self):
        account.setup()
        original = self.path.read_bytes()

        def existing(*args):
            c.cast(args[-1], c.POINTER(c.c_void_p))[0] = 100
            return 0

        self.find.side_effect = existing
        modify = self.sec.SecKeychainItemModifyAttributesAndData
        for answer in ("n", "y"):
            self.prompt.side_effect = ["2", "new-login", answer]
            modify.return_value = -128
            with self.assertRaises(account.AccountError):
                account.setup()
            self.assertEqual(self.path.read_bytes(), original)
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
            self.assertEqual(modify.call_count, int(answer == "y"))
        self.assertEqual(self.cf.CFRelease.call_count, 2)

    def test_keychain_read_and_free(self):
        a = account.Account("student", "test")
        with self.assertRaises(account.AccountError):
            account.get_password(a)
        buf = c.create_string_buffer(b"password")

        def lookup(*args):
            self.assertEqual(args[4], b"student:test")
            c.cast(args[-3], c.POINTER(c.c_uint32))[0] = len(buf.value)
            c.cast(args[-2], c.POINTER(c.c_void_p))[0] = c.addressof(buf)
            return 0

        self.find.side_effect = lookup
        self.assertEqual(account.get_password(a), "password")
        buf.value = b"invalid\xff"
        with self.assertRaises(account.AccountError):
            account.get_password(a)
        self.assertEqual(self.sec.SecKeychainItemFreeContent.call_count, 2)
