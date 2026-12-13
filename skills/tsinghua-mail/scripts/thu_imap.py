"""The entire network interface for the skill. Only read-only IMAP operations."""
from __future__ import annotations

import base64
import binascii
import imaplib
import re
import ssl
from contextlib import contextmanager, suppress
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime

from thu_mime import parse_mail

BEIJING = timezone(timedelta(hours=8))
MAX_BYTES = 32 * 1024 * 1024
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
HEADERS = ("(UID FLAGS INTERNALDATE RFC822.SIZE BODY.PEEK[HEADER.FIELDS "
           "(DATE FROM TO CC REPLY-TO SUBJECT MESSAGE-ID IN-REPLY-TO REFERENCES)])")


class MailError(Exception):
    """Only messages safe to display to the user."""


def _quote(value):
    if not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise MailError("邮箱登录名或文件夹名含有无效字符。")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _encode_folder(name):
    """IMAP4rev1 modified UTF-7. Quote the result separately."""
    def encode(match):
        chunk = base64.b64encode(match[0].encode("utf-16-be")).decode("ascii")
        return "&" + chunk.rstrip("=").replace("/", ",") + "-"
    return re.sub(r"[^\x20-\x7e]+", encode, name.replace("&", "&-"))


def _decode_folder(name):
    def decode(match):
        chunk = match[1].replace(",", "/")
        if not chunk:
            return "&"
        return base64.b64decode(chunk + "=" * (-len(chunk) % 4), validate=True).decode("utf-16-be")
    return re.sub(r"&([A-Za-z0-9+,]*)-", decode, name)


def _ok(result, operation):
    status, data = result
    if status != "OK":
        raise MailError(f"{operation}失败，请检查文件夹名称或稍后再试。")
    return data


def _number(meta, key):
    found = re.search(rb"\b" + key + rb" +([0-9]+)\b", meta, re.I)
    return int(found[1]) if found else None


def _records(response):
    """imaplib may put the UID after the literal, on the closing line."""
    pending = None
    for part in response:
        if isinstance(part, tuple):
            if pending:
                yield pending
            pending = part
        elif isinstance(part, bytes) and pending:
            yield pending[0] + b" " + part, pending[1]
            pending = None
    if pending:
        yield pending


def _uid(value):
    if type(value) is not int or not 1 <= value <= 4294967295:
        raise MailError("需要有效的数字 UID。")
    return str(value)


def _day(d):
    return f"{d.day:02d}-{MONTHS[d.month-1]}-{d.year:04d}"


class Mailbox:
    def __init__(self, client):
        self._client = client
        self.validity = None

    def folders(self):
        rows = _ok(self._client.list('""', '"*"'), "查看文件夹")
        folders = []
        for row in rows:
            if not row:
                continue
            head, literal = row if isinstance(row, tuple) else (row, None)
            match = re.match(rb'^\(([^)]*)\)\s+(?:NIL|"(?:\\.|[^"])*")\s+(.+)$', head, re.I)
            if not match or b"\\noselect" in match[1].lower().split():
                continue
            value = match[2] if literal is None else literal
            if literal is None and value.startswith(b'"') and value.endswith(b'"'):
                value = re.sub(rb'\\(["\\])', rb'\1', value[1:-1])
            try:
                folders.append(_decode_folder(value.decode("ascii")))
            except (UnicodeError, binascii.Error):
                folders.append(value.decode("utf-8", errors="replace"))
        return folders

    def select(self, folder, validity=None):
        # readonly=True issues EXAMINE. Never issue SELECT, CLOSE or EXPUNGE.
        _quote(folder)
        _ok(self._client.select(_quote(_encode_folder(folder)), readonly=True), "只读打开文件夹")
        info = self._client.response("UIDVALIDITY")[1]
        self.validity = int(info[0]) if info and info[0] and info[0].isdigit() else None
        if validity is not None and validity != self.validity:
            raise MailError("邮箱 UIDVALIDITY 已变化或不可用，请重新列出邮件再选择。")

    def search(self, *, unread=False, unanswered=False, since=None, before=None):
        args = []
        if unread:
            args.append("UNSEEN")
        if unanswered:
            args.append("UNANSWERED")
        # IMAP SINCE/BEFORE ignores the timezone. Include the neighboring days
        # here, then use the exact offset of INTERNALDATE in the caller.
        if since:
            args.extend(["SINCE", _day(since.date() - timedelta(days=2))])
        if before:
            args.extend(["BEFORE", _day(before.date() + timedelta(days=2))])
        rows = _ok(self._client.uid("SEARCH", None, *(args or ["ALL"])), "查询邮件")
        return sorted({int(token) for row in rows if row for token in row.split()
                       if token.isdigit()}, reverse=True)

    def headers(self, uids):
        if not uids:
            return {}
        sequence = ",".join(_uid(i) for i in uids)
        rows = _ok(self._client.uid("FETCH", sequence, HEADERS), "读取邮件头")
        result = {}
        for meta, raw in _records(rows):
            uid = _number(meta, b"UID")
            if uid not in uids:
                continue
            flags = {flag.lower() for flag in imaplib.ParseFlags(meta)}
            stamp = re.search(rb'INTERNALDATE "([^"]+)"', meta, re.I)
            received = ""
            if stamp:
                try:
                    dt = parsedate_to_datetime(stamp[1].decode("ascii"))
                    if dt.tzinfo:
                        received = dt.astimezone(BEIJING).isoformat()
                except (ValueError, OverflowError, TypeError):
                    pass
            result[uid] = {
                **parse_mail(raw, include_body=False), "uid": uid, "received": received,
                "unread": b"\\seen" not in flags, "answered": b"\\answered" in flags,
                "size": _number(meta, rb"RFC822\.SIZE"),
            }
        return result

    def raw(self, uid):
        value = _uid(uid)
        rows = _ok(self._client.uid("FETCH", value, "(UID RFC822.SIZE)"), "查询邮件大小")
        size = next((_number(row, rb"RFC822\.SIZE") for row in rows
                     if isinstance(row, bytes) and _number(row, b"UID") == uid
                     and _number(row, rb"RFC822\.SIZE") is not None), None)
        if size is None:
            raise MailError("找不到邮件或服务器未返回大小，请重新列出邮件。")
        if size > MAX_BYTES:
            raise MailError("整封邮件超过 32 MiB，请通过清华网页版查看。")
        rows = _ok(self._client.uid("FETCH", value, "(UID BODY.PEEK[])"), "下载邮件")
        for meta, literal in _records(rows):
            if _number(meta, b"UID") == uid:
                if len(literal) != size:
                    raise MailError("邮件下载长度与服务器声明不符，已停止解析。")
                return literal
        raise MailError("未收到邮件正文，请重新查询 UID。")


@contextmanager
def connect(account, password):
    if account.host not in {"mails.tsinghua.edu.cn", "mail.tsinghua.edu.cn"}:
        raise MailError("仅支持清华大学师生邮箱服务器。")
    if not password or not password.isascii() or any(c in password for c in "\r\n\x00"):
        raise MailError("客户端专用密码格式有误，请重新配置。")
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    client = imaplib.IMAP4_SSL(account.host, 993, ssl_context=ctx, timeout=25)
    try:
        if "ID" in client.capabilities:
            # Some Coremail deployments require a client identifier.
            with suppress(imaplib.IMAP4.error):
                client.xatom("ID", '("name" "tsinghua-mail" "version" "1.0")')
        try:
            _ok(client.login(_quote(account.username), password), "认证")
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            raise MailError("认证失败。请核对账号类型、登录名和客户端专用密码，避免连续重试。") from None
        yield Mailbox(client)
    finally:
        with suppress(imaplib.IMAP4.error, OSError):
            client.logout()
