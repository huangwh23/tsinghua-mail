"""Offline MIME fixtures. No account, credentials, or network are used."""

import base64
from email import policy
from email.message import EmailMessage
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/tsinghua-mail/scripts"))

from thu_mime import attachment_bytes, parse_mail


def gb_word(text):
    return b"=?gb2312?B?" + base64.b64encode(text.encode("gb18030")) + b"?="


class MailDecoding(unittest.TestCase):
    def test_mixed_raw_and_encoded_header(self):
        raw = ("Subject: [通知] ".encode() + gb_word("评审") + "\r\n 申请".encode())
        self.assertEqual(parse_mail(raw)["subject"], "[通知] 评审 申请")

    def test_headers_only_and_timezone(self):
        raw = (
            b"Subject: " + gb_word("通知") + b"\r\n " + gb_word("报名") + b"\r\n"
            b"From: " + gb_word("王老师") + b" <wang@example.edu>\r\n"
            b"Reply-To: project@example.edu\r\n"
            b"To: a@example.edu\r\nCc: b@example.edu\r\n"
            b"Date: Tue, 31 Dec 2024 20:14:08 +0000\r\n"
            b"Message-ID: <three@example.edu>\r\nIn-Reply-To: <two@example.edu>\r\n"
            b"References: <one@example.edu>\r\n\t<two@example.edu>\r\n\r\nsecret"
        )
        self.assertEqual(parse_mail(raw, include_body=False), {
            "subject": "通知报名", "sender": "王老师 <wang@example.edu>",
            "reply_to": "project@example.edu",
            "to": "a@example.edu", "cc": "b@example.edu",
            "date": "2025-01-01T04:14:08+08:00", "message_id": "<three@example.edu>",
            "in_reply_to": "<two@example.edu>",
            "references": ["<one@example.edu>", "<two@example.edu>"],
        })

    def test_legacy_chinese_without_valid_labels(self):
        raw = (
            b"Subject: " + "验收通知".encode("gbk") + b"\r\nDate: garbage\r\n"
            b"Content-Type: text/plain; charset=gb2312\r\nContent-Transfer-Encoding: base64\r\n\r\n"
            + base64.b64encode("研究经费 €\n诚邀参加".encode("gb18030"))
        )
        decoded = parse_mail(raw)
        self.assertEqual(decoded["date"], "")
        self.assertEqual(decoded["subject"], "验收通知")
        self.assertEqual(decoded["body"], "研究经费 €\n诚邀参加")
        self.assertEqual(parse_mail(raw.replace(b"charset=gb2312", b"charset=bad"))["body"],
                         decoded["body"])

    def test_html_contains_quoted_deadline_but_no_scripts_or_remote_content(self):
        msg = EmailMessage()
        msg.set_content(
            "<html><head><title>无关</title></head><body><p>A &amp; B</p>"
            "<style>.example{}</style><script>alert(1)</script>"
            "<blockquote>截止日期<br>12月20日</blockquote>"
            "<img src='https://example.edu/tracker'><table><tr><td>房间</td>"
            "<td>201</td></tr></table></body></html>", subtype="html",
        )
        self.assertEqual(parse_mail(msg.as_bytes())["body"], "A & B\n截止日期\n12月20日\n房间 201")

    def test_alternative_related_and_mixed_files(self):
        msg = EmailMessage()
        msg.set_content("正文\n> 课题组之前的通知")
        msg.add_alternative("<p>重复版本</p><img src='cid:test'>", subtype="html")
        msg.get_payload(1).add_related(b"\x89PNG", maintype="image", subtype="png",
                                       cid="<test>", disposition="inline", filename="图.png")
        msg.add_attachment(b"\x00PDF\xff", maintype="application", subtype="pdf",
                           filename="材料要求.pdf")
        msg.add_attachment("不应泄漏附件内容", filename="备注.txt")
        raw = msg.as_bytes(policy=policy.SMTP)
        parsed = parse_mail(raw)
        self.assertEqual(parsed["body"], "正文\n> 课题组之前的通知")
        self.assertEqual(len(parsed["attachments"]), 3)
        self.assertEqual(parsed["attachments"][1], {
            "index": 2, "filename": "材料要求.pdf", "content_type": "application/pdf", "size": 5,
        })
        self.assertEqual(attachment_bytes(raw, 1), ("图.png", b"\x89PNG"))
        self.assertEqual(attachment_bytes(raw, 2), ("材料要求.pdf", b"\x00PDF\xff"))
        for index in (0, -1, 4):
            with self.assertRaises(ValueError):
                attachment_bytes(raw, index)

    def test_nested_message_stays_an_attachment(self):
        msg, forwarded = EmailMessage(), EmailMessage()
        msg.set_content("查收附件")
        forwarded["Subject"] = "inner"
        forwarded.set_content("This should only appear in the attached email.")
        msg.add_attachment(forwarded)
        raw = msg.as_bytes(policy=policy.SMTP)
        self.assertEqual(parse_mail(raw)["body"], "查收附件")
        filename, data = attachment_bytes(raw, 1)
        self.assertTrue(filename.endswith(".eml"))
        self.assertEqual(parse_mail(data)["subject"], "inner")
        self.assertIn("only appear", parse_mail(data)["body"])

    def test_control_characters_and_encoded_attachment_name(self):
        data = b"Subject: =?us-ascii?q?Hello=1B=5B31m?=\r\n\r\na\x1b[2J\r\n\x00ok"
        mail = parse_mail(data)
        self.assertNotIn("\x1b", mail["subject"])
        self.assertEqual(mail["body"], "a [2J\n ok")
        raw = (b'Content-Disposition: attachment; filename="' + gb_word("材料.doc") +
               b'"\r\nContent-Type: application/msword\r\n\r\nabc')
        self.assertEqual(attachment_bytes(raw, 1), ("材料.doc", b"abc"))


if __name__ == "__main__":
    unittest.main()
