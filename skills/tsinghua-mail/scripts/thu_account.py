"""One local IMAP login. Only the macOS Keychain holds the client password."""

import ctypes as c
import getpass
import json
import os
import re
import stat
import sys
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path


class AccountError(Exception):
    """Safe to show to the user without including any login details."""


_CONFIG = Path.home() / ".config" / "tsinghua-mail" / "account.json"
_SERVICE = b"tsinghua-mail"
_NOT_FOUND = -25300  # errSecItemNotFound
_INVALID = "邮箱配置无效。请在本机终端重新运行 setup。"


@dataclass(frozen=True)
class Account:
    kind: str
    username: str

    def __post_init__(self):
        if self.kind not in ("staff", "student") or not isinstance(self.username, str):
            raise AccountError(_INVALID)
        name, sep, domain = self.username.partition("@")
        domains = {self.host, "tsinghua.edu.cn"} if self.kind == "staff" else {self.host}
        if (not re.fullmatch(r"[a-zA-Z0-9_.+%-]{1,128}", name)
                or (sep and domain.lower() not in domains)):
            raise AccountError("请核对清华邮箱类型和 IMAP 登录名，可使用原客户端的登录名。")

    @property
    def host(self) -> str:
        return "mails.tsinghua.edu.cn" if self.kind == "student" else "mail.tsinghua.edu.cn"


def configured() -> bool:
    """Presence check only. Use load_account to validate it."""
    return _CONFIG.is_file()


def _check_private(info, *, directory=False):
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or (not directory and info.st_nlink != 1)):
        raise AccountError("请确认配置由本人持有，目录权限为 700、文件为 600，且没有使用链接。")


def load_account() -> Account:
    try:
        _check_private(_CONFIG.parent.lstat(), directory=True)
        # Never follow account.json symlinks or block on a FIFO.
        with os.fdopen(os.open(_CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),
                       encoding="utf-8") as src:
            _check_private(os.fstat(src.fileno()))
            raw = src.read(4097)
            if len(raw) > 4096:
                raise AccountError(_INVALID)
            data = json.loads(raw)
            if not isinstance(data, dict) or set(data) != {"kind", "username"}:
                raise AccountError(_INVALID)
            return Account(data["kind"], data["username"])
    except FileNotFoundError:
        raise AccountError("清华邮箱尚未配置。请先在本机终端运行 setup。") from None
    except (OSError, ValueError, RecursionError):
        raise AccountError(_INVALID) from None


def _frameworks():
    """Use macOS APIs directly. No secret is passed to a subprocess or its argv."""
    if sys.platform != "darwin":
        raise AccountError("此版本需要 macOS 钥匙串。")
    try:
        sec = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
        cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        ptr, size = c.c_void_p, c.c_uint32
        key = [ptr, size, c.c_char_p, size, c.c_char_p]
        sec.SecKeychainFindGenericPassword.argtypes = key + [
            c.POINTER(size), c.POINTER(ptr), c.POINTER(ptr)]
        sec.SecKeychainAddGenericPassword.argtypes = key + [size, c.c_char_p, c.POINTER(ptr)]
        sec.SecKeychainItemModifyAttributesAndData.argtypes = [ptr, ptr, size, c.c_char_p]
        sec.SecKeychainItemFreeContent.argtypes = [ptr, ptr]
        cf.CFRelease.argtypes = [ptr]
        cf.CFRelease.restype = None
        return sec, cf
    except (OSError, AttributeError):
        raise AccountError("无法加载 macOS 钥匙串接口。") from None


def _key(account: Account):
    name = f"{account.kind}:{account.username}".encode()
    return None, len(_SERVICE), _SERVICE, len(name), name


def _check_status(status):
    if status == _NOT_FOUND:
        raise AccountError("钥匙串中没有此邮箱的客户端专用密码。请在本机终端运行 setup。")
    if status:
        raise AccountError(f"钥匙串访问失败（系统代码 {status}），请检查解锁状态和访问授权。")


def _validate_password(secret):
    if not secret.strip() or not secret.isascii() or any(ch in secret for ch in "\0\r\n"):
        raise AccountError("客户端专用密码为空或格式错误。请重新运行 setup。")


def get_password(account: Account) -> str:
    sec, _ = _frameworks()
    length, data = c.c_uint32(), c.c_void_p()
    _check_status(sec.SecKeychainFindGenericPassword(
        *_key(account), c.byref(length), c.byref(data), None))
    try:
        if not data.value:
            raise AccountError("钥匙串记录为空。请重新运行 setup。")
        secret = c.string_at(data, length.value).decode()
        _validate_password(secret)
        return secret
    except UnicodeError:
        raise AccountError("钥匙串记录无效。请重新运行 setup。") from None
    finally:
        if data.value:
            sec.SecKeychainItemFreeContent(None, data)


def _store(account: Account, secret: str):
    sec, cf = _frameworks()
    key, value = _key(account), secret.encode()
    item = c.c_void_p()
    status = sec.SecKeychainFindGenericPassword(*key, None, None, c.byref(item))
    if status == _NOT_FOUND:
        _check_status(sec.SecKeychainAddGenericPassword(*key, len(value), value, None))
        return
    _check_status(status)
    if not item.value:
        raise AccountError("无法定位钥匙串记录。")
    try:
        if input("该账号已有专用密码，确认更新？[y/N] ").strip().lower() != "y":
            raise AccountError("已取消更新。")
        _check_status(sec.SecKeychainItemModifyAttributesAndData(item, None, len(value), value))
    finally:
        cf.CFRelease(item)


def setup() -> None:
    """Run directly in a trusted local terminal. Never accept a piped secret."""
    if not (sys.stdin.isatty() and sys.stderr.isatty() and sys.stdout.isatty()):
        raise AccountError("请本人在 Mac 本机交互式终端运行 setup。请勿将密码发到聊天中。")
    if sys.platform != "darwin":
        raise AccountError("此版本需要 macOS 钥匙串。")
    try:
        kind = {"1": "staff", "2": "student"}.get(input("选择 1 教工邮箱 或 2 学生邮箱 > ").strip())
        if not kind:
            raise AccountError("请选择 1 或 2。")
        account = Account(kind, input("清华邮箱 IMAP 登录名 > ").strip())
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = getpass.getpass("输入网页版生成的客户端专用密码（输入时隐藏）> ")
        _validate_password(secret)
        _CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _check_private(_CONFIG.parent.lstat(), directory=True)
        if _CONFIG.is_symlink() or _CONFIG.exists():
            _check_private(_CONFIG.lstat())
        # Stage the nonsecret metadata before modifying the Keychain.
        tmp = tempfile.NamedTemporaryFile("w", dir=_CONFIG.parent, encoding="utf-8", delete=False)
        path = Path(tmp.name)
        try:
            with tmp:
                json.dump({"kind": kind, "username": account.username}, tmp)
                tmp.write("\n")
            _store(account, secret)
            path.replace(_CONFIG)
        finally:
            path.unlink(missing_ok=True)
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        raise AccountError("配置已取消，或终端无法隐藏输入。") from None
    except (OSError, UnicodeError):
        raise AccountError("无法保存配置。请检查本机终端和配置目录权限。") from None
