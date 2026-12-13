"""Decode untrusted RFC 5322 messages without opening links or writing files."""

from __future__ import annotations

import base64
import quopri
import re
from datetime import timedelta, timezone
from email import policy
from email.errors import HeaderParseError
from email.header import decode_header
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser


_BEIJING = timezone(timedelta(hours=8))
# Keep LF only in message bodies. Drop terminal controls and direction overrides.
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
_TEXT_TYPES = ("text/plain", "text/html")
_File = tuple[str, str, bytes]


def _clean(text: str) -> str:
    return _CONTROL.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def _decode(data: bytes, charset: str | None = None) -> str:
    charset = (charset or "").lower().strip()
    if charset in {"gb2312", "gb_2312-80", "gbk", "cp936"}:
        # Chinese senders often label a superset of GB2312 as GB2312.
        charset = "gb18030"
    for encoding in (charset, "utf-8-sig", "gb18030"):
        if encoding:
            try:
                return data.decode(encoding).removeprefix("\ufeff")
            except (LookupError, ValueError):
                pass
    return data.decode("utf-8", "replace")


def _header(value: str) -> str:
    # decode_header expects a byte-preserving string for non-encoded fragments.
    # Using Latin-1 here avoids escaping raw Chinese next to an RFC 2047 word.
    value = re.sub(r"\r?\n[ \t]+", " ", value)
    value = value.encode("utf-8", "surrogateescape").decode("latin-1")
    try:
        parts = decode_header(value)
    except HeaderParseError:
        parts = [(value, None)]
    text = "".join(_decode(s if isinstance(s, bytes) else s.encode("latin-1"), enc)
                   for s, enc in parts)
    return " ".join(_clean(text).split())


def _date(value: str) -> str:
    try:
        dt = parsedate_to_datetime(value)
        # RFC 5322 -0000 specifies UTC without a known local time zone.
        if dt.tzinfo is None:
            if "-0000" not in value:
                return ""
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_BEIJING).isoformat()
    except (ValueError, OverflowError, TypeError, IndexError):
        return ""


class _HTMLText(HTMLParser):
    """Render visible text only, retaining quoted correspondence and table rows."""

    _skip = {"head", "script", "style", "template", "title", "noscript"}
    _blocks = {"p", "div", "br", "li", "hr", "tr", "pre", "blockquote",
               "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self) -> None:
        super().__init__()
        self.skip = ""
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        if tag == "body" and self.skip == "head":
            self.skip = ""
        if self.skip:
            return
        if tag in self._skip:
            self.skip = tag
        elif tag in self._blocks:
            self.chunks.append("\n")
        elif tag in {"th", "td"}:
            self.chunks.append(" ")

    def handle_endtag(self, tag):
        if tag == self.skip:
            self.skip = ""
        elif not self.skip and tag in self._blocks:
            self.chunks.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.chunks.append(data)

    def render(self, html: str) -> str:
        try:
            self.feed(html)
            self.close()
        except (AssertionError, ValueError):
            self.chunks.append("\n[HTML 解析不完整]")
        rows = (" ".join(line.split()) for line in "".join(self.chunks).splitlines())
        return "\n".join(filter(None, rows))


def _payload(part: EmailMessage) -> bytes:
    data = part.get_payload(decode=True)
    if data is not None:
        return data
    # The email parser represents an attached message/rfc822 as a child message.
    if part.get_content_maintype() == "message" and part.is_multipart():
        nested = part.get_payload(0).as_bytes(policy=policy.SMTP.clone(max_line_length=0))
        encoding = str(part.get("Content-Transfer-Encoding", "")).lower().strip()
        if encoding == "base64":
            return base64.b64decode(nested)
        if encoding == "quoted-printable":
            return quopri.decodestring(nested.lstrip(b"\r\n"))
        return nested
    return b""


def _split(part: EmailMessage, files: list[_File]) -> tuple[str, str]:
    """Collect files in MIME order and select one representation per alternative."""
    mime = part.get_content_type()
    if part.is_multipart() and part.get_content_maintype() == "multipart":
        children = [_split(child, files) for child in part.iter_parts()]
        visible = [(kind, body) for kind, body in children if body]
        if not visible:
            return "", ""
        if mime == "multipart/alternative":
            return next((item for item in visible if item[0] == "text/plain"), visible[0])
        return visible[0][0], "\n\n".join(body for _, body in visible)

    filename = " ".join(_clean(part.get_filename() or "").split())
    data = _payload(part)
    if filename or part.is_attachment() or mime not in _TEXT_TYPES:
        extension = "eml" if mime == "message/rfc822" else "bin"
        name = filename or f"attachment-{len(files) + 1}.{extension}"
        files.append((name, " ".join(_clean(mime).split()), data))
        return "", ""
    text = _decode(data, part.get_content_charset())
    if mime == "text/html":
        text = _HTMLText().render(text)
    return mime, _clean(text)


def parse_mail(raw: bytes, *, include_body: bool = True) -> dict:
    """Return JSON-ready message fields. Header-only mode never parses MIME parts."""
    msg = BytesParser(policy=policy.default).parsebytes(raw, headersonly=not include_body)
    headers = {}
    for name, value in msg.raw_items():
        headers.setdefault(name.lower(), value)

    def field(name: str) -> str:
        return _header(headers.get(name, ""))

    result = {
        "subject": field("subject"), "sender": field("from"), "to": field("to"),
        "reply_to": field("reply-to"),
        "cc": field("cc"), "date": _date(field("date")), "message_id": field("message-id"),
        "in_reply_to": field("in-reply-to"),
        "references": re.findall(r"<[^<>\s]+>", field("references")),
    }
    if include_body:
        files: list[_File] = []
        _, result["body"] = _split(msg, files)
        result["attachments"] = [
            {"index": i, "filename": filename, "content_type": mime, "size": len(data)}
            for i, (filename, mime, data) in enumerate(files, 1)
        ]
    return result


def attachment_bytes(raw: bytes, index: int) -> tuple[str, bytes]:
    """Return the display name (never a trusted path) and decoded attachment bytes."""
    files: list[_File] = []
    _split(BytesParser(policy=policy.default).parsebytes(raw), files)
    if not 1 <= index <= len(files):
        raise ValueError("附件编号不存在")
    filename, _, data = files[index - 1]
    return filename, data
