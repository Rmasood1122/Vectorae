"""A stand-in for `imaplib.IMAP4_SSL` serving the synthetic .eml files beside it.

Every command is appended to `FakeImap.log`. There is deliberately no STORE,
COPY, APPEND, EXPUNGE or DELETE: a poller that tried to write would raise.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from email import message_from_bytes
from pathlib import Path

from tests.conftest import NOW

HERE = Path(__file__).parent


def eml(name: str, **fields) -> bytes:
    raw = (HERE / f"{name}.eml").read_bytes()
    fields = {"EXTRA": "", "ACTION": "failed", "ORIGINAL": "", "BODY": "sounds great",
              "MAILBOX": "one@mail.example.com", "RID": uuid.uuid4().hex, **fields}
    for key, value in fields.items():
        raw = raw.replace(b"{%s}" % key.encode(),
                          value if isinstance(value, bytes) else str(value).encode())
    return raw


class FakeImap:
    boxes: dict = {}
    log: list = []
    max_literal = 0          # set by the poller before each fetch (see _Guard)
    timed_out = False

    def __init__(self, host, port, ssl_context=None, timeout=None):
        self.log.append(("CONNECT", host, port))

    def login(self, user, password):
        self.log.append(("LOGIN", user))
        self.box = self.boxes[user]
        if self.box.get("fail"):
            raise self.box["fail"]
        return "OK", [b""]

    def select(self, mailbox="INBOX", readonly=False):
        self.log.append(("SELECT", mailbox, readonly))
        return "OK", [b"%d" % len(self.box["msgs"])]

    def response(self, code):
        value = {"UIDVALIDITY": self.box["validity"],
                 "UIDNEXT": max(self.box["msgs"], default=0) + 1}[code]
        return code, [b"%d" % value]

    def uid(self, command, *args):
        self.log.append((command, *[a for a in args if a]))
        msgs = self.box["msgs"]
        if command == "SEARCH":
            if args[1] == "SINCE":
                day = datetime.strptime(args[2], "%d-%b-%Y").date()
                hits = [u for u, (_, at) in msgs.items() if at.date() >= day]
            else:   # UID n:* -- "*" always matches the newest message (RFC 3501)
                low = int(args[2].split(":")[0])
                hits = [u for u in msgs if u >= low] or ([max(msgs)] if msgs else [])
            return "OK", [" ".join(map(str, sorted(hits))).encode()]
        out = []
        for u in (int(x) for x in args[0].split(",")):
            if u not in msgs:       # left INBOX since the search: no untagged FETCH at all
                continue
            raw, at = msgs[u]
            if "HEADER.FIELDS" in args[1]:
                wanted = re.search(r"FIELDS \(([^)]*)\)", args[1]).group(1).lower().split()
                head = message_from_bytes(raw.split(b"\n\n", 1)[0])
                data = "".join(f"{k}: {v}\n" for k, v in head.items()
                               if k.lower() in wanted).encode() + b"\n"
                meta = b'%d (UID %d RFC822.SIZE %d INTERNALDATE "%s" BODY[HEADER.FIELDS] {%d}' % (
                    u, u, len(raw), at.strftime("%d-%b-%Y %H:%M:%S +0000").encode(), len(data))
            else:
                data = raw[:int(re.search(r"<0\.(\d+)>", args[1]).group(1))]
                meta = b"%d (UID %d BODY[]<0> {%d}" % (u, u, len(data))
            out += [(meta, data), b")"]
        return "OK", out or [None]      # what real imaplib returns for an unknown UID

    def logout(self):
        self.log.append(("LOGOUT",))

    def shutdown(self):
        self.log.append(("SHUTDOWN",))

    @classmethod
    def fetches(cls, kind: str) -> list:
        return [c for c in cls.log if c[0] == "FETCH" and kind in c[2]]


def add_mailbox(db, user_id, name="one", **kwargs):
    from app.core.crypto import encrypt
    from app.db import models as m

    address = f"{name}@mail.example.com"
    account = m.CustomSmtpAccount(
        user_id=user_id, email_address=address, smtp_host="smtp.example.com", smtp_port=587,
        smtp_username=address, smtp_password_ciphertext=encrypt("not-a-real-password"),
        daily_limit=25, is_active=True, **kwargs)
    db.add(account)
    db.commit()
    FakeImap.boxes[address] = {"validity": 7, "msgs": {}}
    return account


def deliver(account, raw: bytes, at=NOW + timedelta(minutes=30)) -> int:
    msgs = FakeImap.boxes[account.smtp_username]["msgs"]
    uid = max(msgs, default=100) + 1
    msgs[uid] = (raw, at)
    return uid
