"""Authenticated per-page staging. Pending rows are invisible to every corpus reader."""
from datetime import datetime
import hmac
import json
import os
from time import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import sync_ledger

TTL = 600


class Checkpoint:
    """One SQLite commit per validated page, without holding locks over the network."""

    def __init__(self, db, path, token, window, limit):
        self.db = db
        with db:
            db.execute("BEGIN IMMEDIATE")
            sync_ledger.prepare(db)
            salt = db.execute("SELECT salt FROM jin10_identity").fetchone()[0]
            now = time()
            db.execute("DELETE FROM jin10_pending WHERE scope IN (SELECT scope FROM jin10_pending "
                       "GROUP BY scope HAVING max(touched)<=? OR max(touched)>?)", (now - TTL, now))
        # The credential is high entropy. Separate the stable account tag from the
        # encryption key. Even a database copy at a new path must not reuse cursors.
        root = hmac.digest(salt, token.encode(), "sha256")
        self.account = hmac.digest(root, b"account-v1", "sha256").hex()
        self.heads = dict(db.execute("SELECT feed,scanned_to FROM jin10_heads WHERE account=?", (self.account,)))
        context = json.dumps([os.path.normcase(str(path.resolve())), window, limit,
                              sorted(self.heads.items()) if window[0] == "auto" else []]).encode()
        self.scope = hmac.digest(root, b"scope-v1" + context, "sha256").hex()
        self._cipher = AESGCM(hmac.digest(root, b"pages-v1" + context, "sha256"))

    def discard(self, feed):
        with self.db:
            self.db.execute("DELETE FROM jin10_pending WHERE scope=? AND feed=?", (self.scope, feed))

    def interrupted(self):
        # Refresh on interruption, not when the potentially long scan started.
        with self.db:
            self.db.execute("UPDATE jin10_pending SET touched=? WHERE scope=?", (time(), self.scope))

    def save(self, feed, number, rows, previous, cursor, cutoff, stop):
        raw = json.dumps([rows, previous, cursor, cutoff, stop], ensure_ascii=False).encode()
        nonce = os.urandom(12)
        blob = nonce + self._cipher.encrypt(nonce, raw, f"{feed}:{number}".encode())
        with self.db:
            self.db.execute("INSERT INTO jin10_pending VALUES(?,?,?,?,?)",
                            (self.scope, feed, number, time(), blob))

    def load(self, feed):
        rows, seen, state = {}, set(), None
        try:
            records = self.db.execute("SELECT page,payload FROM jin10_pending "
                                      "WHERE scope=? AND feed=? ORDER BY page", (self.scope, feed))
            for expected, (n, blob) in enumerate(records, 1):
                if n != expected:
                    raise ValueError
                raw = self._cipher.decrypt(blob[:12], blob[12:], f"{feed}:{n}".encode())
                batch, stamp, cursor, cutoff, stop = json.loads(raw)
                rows.update((r["id"], r) for r in batch)
                if cursor:
                    seen.add(cursor)
                previous = datetime.fromisoformat(stamp) if stamp else None
                state = (rows, seen, cursor, previous, n + 1, datetime.fromisoformat(cutoff), stop)
        except (InvalidTag, ValueError, TypeError, KeyError, IndexError):
            self.discard(feed)
            return None
        return state

    def finish(self):
        # Called inside the same transaction as article, interval and watermark writes.
        self.db.execute("DELETE FROM jin10_pending WHERE scope=?", (self.scope,))
