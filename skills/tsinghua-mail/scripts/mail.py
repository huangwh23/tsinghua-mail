#!/usr/bin/env python3
"""Read Tsinghua mail via EXAMINE and BODY.PEEK. Never send or change a mailbox."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import imaplib
import json
import os
from pathlib import Path
import re
import ssl
import sys
import unicodedata

import thu_account
from thu_imap import BEIJING, MailError, connect
from thu_mime import attachment_bytes, parse_mail


def number(low, high):
    def parse(value):
        try:
            n = int(value)
            if low <= n <= high:
                return n
        except ValueError:
            pass
        raise argparse.ArgumentTypeError(f"请输入 {low} 至 {high} 之间的整数")
    return parse


def timestamp(value):
    try:
        d = datetime.fromisoformat(value)
        d = d.astimezone(BEIJING) if d.tzinfo else d.replace(tzinfo=BEIJING)
        if 1900 <= d.year <= 9998:
            return d
    except (ValueError, OverflowError):
        pass
    raise argparse.ArgumentTypeError("日期格式示例 2026-12-01 或 2026-12-01T10:30+08:00")


def parser():
    p = argparse.ArgumentParser(description="清华师生邮箱 · 只读 IMAP，按北京时间检索")
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="仅在本人 Mac 终端交互配置，使用系统钥匙串")
    commands.add_parser("status", help="查看本地配置状态，不联网、不读取密码")
    commands.add_parser("check", help="检查登录和只读打开收件箱，不取邮件")
    commands.add_parser("folders", help="列出可访问的文件夹")
    uid = number(1, 4294967295)
    folder = argparse.ArgumentParser(add_help=False)
    folder.add_argument("--folder", default="INBOX", help="folders 返回的名称，默认 INBOX")
    folder.add_argument("--validity", type=uid, help="上次返回的 uidvalidity，防止文件夹重建后取错邮件")
    ls = commands.add_parser("list", parents=[folder], help="列出、搜索邮件头，按 UID 倒序")
    start = ls.add_mutually_exclusive_group()
    start.add_argument("--today", action="store_true", help="北京时间今天零点至现在")
    start.add_argument("--hours", type=number(1, 87600), help="最近 N 小时")
    start.add_argument("--since", type=timestamp, help="收件起始时间，含边界")
    ls.add_argument("--before", type=timestamp, help="收件结束时间，不含边界")
    ls.add_argument("--unread", action="store_true", help="只看未读")
    ls.add_argument("--unanswered", action="store_true", help="只看没有已回复标记的邮件")
    ls.add_argument("--from", dest="sender", help="发件人包含")
    ls.add_argument("--to", help="收件人或抄送包含")
    ls.add_argument("--subject", help="主题包含")
    ls.add_argument("--query", help="主题、发件人、收件人、抄送任一字段包含")
    ls.add_argument("--related", help="匹配 Message-ID、In-Reply-To 或 References 中的邮件 ID")
    ls.add_argument("--body", help="另查正文，需逐封下载，每页最多检查 30 封")
    ls.add_argument("--before-uid", type=uid, help="仅查询比此 UID 小的邮件，用于翻页")
    ls.add_argument("--limit", type=number(1, 100), default=20, help="每页最多返回的结果数，默认 20")
    ls.add_argument("--scan", type=number(1, 2000), default=300, help="最多扫描的邮件头数，默认 300")
    message = argparse.ArgumentParser(add_help=False, parents=[folder])
    message.add_argument("uid", type=uid, help="该文件夹内的数字 UID")
    read = commands.add_parser("read", parents=[message], help="读取正文及附件清单")
    read.add_argument("--start", type=number(0, 100000000), default=0, help="正文起始字符位置")
    read.add_argument("--chars", type=number(1, 100000), default=12000, help="本次最多返回字符数")
    save = commands.add_parser("save", parents=[message], help="按编号保存单个附件到已有目录")
    save.add_argument("index", type=number(1, 100000), help="read 返回的附件编号，从 1 开始")
    save.add_argument("--directory", type=Path, required=True, help="目标目录，不覆盖已有文件")
    return p


def normalize(s):
    return unicodedata.normalize("NFKC", s).casefold()


def matches(row, args):
    if args.since or args.before:
        if not row["received"]:
            raise MailError("服务器未返回有效的收件时间。")
        received = datetime.fromisoformat(row["received"])
        if (args.since and received < args.since) or (args.before and received >= args.before):
            return False
    if args.related and args.related not in (row["message_id"], row["in_reply_to"], *row["references"]):
        return False
    for needle, keys in [(args.sender, ("sender",)), (args.subject, ("subject",)),
                         (args.to, ("to", "cc")), (args.query, ("subject", "sender", "to", "cc"))]:
        if needle and not any(normalize(needle) in normalize(row[k]) for k in keys):
            return False
    return True


def list_mail(box, args):
    # Server-side date and flag filtering. Search decoded headers locally for
    # consistent Chinese matching across Coremail versions and legacy charsets.
    uids = box.search(unread=args.unread, unanswered=args.unanswered,
                      since=args.since, before=args.before)
    if args.before_uid:
        uids = [n for n in uids if n < args.before_uid]
    page = uids[:min(30, args.scan) if args.body else args.scan]
    items, skipped = [], []
    scanned = 0
    for start in range(0, len(page), 40):
        batch = page[start:start + 40]
        rows = box.headers(batch)
        for uid in batch:
            scanned += 1
            if uid not in rows:
                skipped.append({"uid": uid, "reason": "未收到邮件头，邮件可能已移动。"})
                continue
            row = rows[uid]
            try:
                if not matches(row, args):
                    continue
                if args.body:
                    body = parse_mail(box.raw(uid))["body"]
                    if normalize(args.body) not in normalize(body):
                        continue
            except MailError as exc:
                skipped.append({"uid": uid, "reason": str(exc)})
                continue
            # Return compact headers by default. Full recipient lists come with read.
            items.append({k: row[k] for k in ("uid", "received", "date", "unread",
                                              "answered", "sender", "subject", "size")})
            if len(items) >= args.limit:
                break
        if len(items) >= args.limit:
            break
    return {
        "since": args.since.isoformat() if args.since else None,
        "before": args.before.isoformat() if args.before else None,
        "scanned": scanned, "skipped": skipped,
        "next_before_uid": page[scanned - 1] if 0 < scanned < len(uids) else None,
        "items": items,
    }


def save_attachment(directory, uid, index, filename, data):
    # Mail controls only the last component. Prefixes keep dotfiles and flags inert.
    name = unicodedata.normalize("NFKC", filename).replace("\\", "/").split("/")[-1]
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C")
    name = re.sub(r'[:*?"<>|]', "_", name).strip(". ") or "attachment"
    name = name.encode("utf-8")[:180].decode("utf-8", "ignore")
    directory = directory.expanduser().resolve(strict=True)
    if not directory.is_dir():
        raise MailError("附件保存位置必须是已有目录。")
    target = directory / f"{uid}-{index}-{name}"
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise MailError("目标附件已存在，未覆盖。请使用其他目录。") from None
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    return {"saved": str(target), "size": len(data)}


def run(args):
    if args.command == "status":
        if not thu_account.configured():
            return {"configured": False, "next": "请在本机终端运行 setup。"}
        account = thu_account.load_account()
        return {"configured": True, "kind": account.kind, "host": account.host, "connection": "not_checked"}
    if args.command == "list":
        if args.today:
            if args.before:
                raise MailError("--today 已包含结束时间，指定日期范围请用 --since 和 --before。")
            now = datetime.now(BEIJING)
            args.since = now.replace(hour=0, minute=0, second=0, microsecond=0)
            args.before = now
        if args.hours:
            args.before = args.before or datetime.now(BEIJING)
            args.since = args.before - timedelta(hours=args.hours)
        if args.since and args.before and args.before <= args.since:
            raise MailError("收件结束时间必须晚于起始时间。")
    account = thu_account.load_account()
    with connect(account, thu_account.get_password(account)) as box:
        if args.command == "folders":
            return {"folders": box.folders()}
        folder = getattr(args, "folder", "INBOX")
        box.select(folder, getattr(args, "validity", None))
        base = {"folder": folder, "uidvalidity": box.validity}
        if args.command == "check":
            return {**base, "ok": True, "host": account.host, "mode": "EXAMINE"}
        if args.command == "list":
            return {**base, **list_mail(box, args)}
        raw = box.raw(args.uid)
        if args.command == "read":
            result = parse_mail(raw)
            body = result["body"]
            end = args.start + args.chars
            result.update(body=body[args.start:end], body_chars=len(body),
                          next_start=end if end < len(body) else None)
            return {**base, "uid": args.uid, **result}
        if args.command == "save":
            try:
                name, data = attachment_bytes(raw, args.index)
            except ValueError:
                raise MailError("附件编号无效，请先查看该邮件的附件清单。") from None
            return {**base, "uid": args.uid, "index": args.index,
                    **save_attachment(args.directory, args.uid, args.index, name, data)}
    raise MailError("未知操作。")


def main():
    args = parser().parse_args()
    try:
        if args.command == "setup":
            thu_account.setup()
            print("配置已保存到本机，尚未验证连接。")
            return 0
        print(json.dumps(run(args), ensure_ascii=False, indent=2))
        return 0
    except (MailError, thu_account.AccountError) as exc:
        error = str(exc)
    except ssl.SSLError:
        error = "TLS 连接或证书验证失败。请检查系统时间与网络，勿关闭证书校验。"
    except imaplib.IMAP4.error:
        error = "IMAP 会话失败，请检查账号的客户端访问权限和文件夹名称。"
    except (OSError, EOFError):
        error = "网络或本地文件访问失败，请检查连接、路径和读写权限。"
    except (UnicodeError, ValueError, RecursionError):
        error = "邮件或配置格式异常，无法安全解析。"
    except KeyboardInterrupt:
        error = "操作已取消。"
    print(json.dumps({"error": error}, ensure_ascii=False), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
