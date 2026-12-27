"""Private annotation drafts and submissions. A submitted ballot is not a gold label."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3

from .contracts import Candidate, fingerprint


class Denied(Exception):
    """Unknown credential or a different question set."""


class Conflict(Exception):
    """Another editor saved this ballot or submission has locked it."""


class Invalid(Exception):
    """The payload cannot be saved or is incomplete for submission."""


def _digest(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise Denied
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _state(row):
    return dict(revision=row["revision"], answers=json.loads(row["answers"]),
                receipt=row["receipt"], submitted_at=row["submitted_at"])


class Store:
    """Use a new SQLite connection per operation, including across server workers."""

    def __init__(self, path: Path, candidates: list[Candidate]):
        self._path = path
        self._hashes = {item.case_id: fingerprint(item.model_dump()) for item in candidates}
        if not self._hashes or len(self._hashes) != len(candidates):
            raise Invalid
        self.batch = fingerprint(self._hashes)
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS ballots (
                    credential_hash TEXT PRIMARY KEY,
                    batch TEXT NOT NULL,
                    annotator TEXT UNIQUE NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0,
                    answers TEXT NOT NULL DEFAULT '{}',
                    receipt TEXT UNIQUE,
                    submitted_at TEXT
                )
            """)

    def _connect(self):
        db = sqlite3.connect(self._path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def issue(self) -> str:
        token = secrets.token_urlsafe(32)
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO ballots (credential_hash, batch, annotator) VALUES (?, ?, ?)",
                       (_digest(token), self.batch, secrets.token_hex(12)))
        return token

    def _read(self, db, digest):
        row = db.execute("""
            SELECT revision, answers, receipt, submitted_at FROM ballots
            WHERE credential_hash = ? AND batch = ?
        """, (digest, self.batch)).fetchone()
        if row is None:
            raise Denied
        return _state(row)

    def read(self, token) -> dict:
        with closing(self._connect()) as db:
            return self._read(db, _digest(token))

    def _validate(self, answers, submit):
        if not isinstance(answers, dict) or not answers.keys() <= self._hashes.keys():
            raise Invalid
        if submit and answers.keys() != self._hashes.keys():
            raise Invalid
        result = {}
        for key, entry in answers.items():
            if not isinstance(entry, dict) or entry.keys() - {"verdict", "reason"}:
                raise Invalid
            verdict = entry.get("verdict")
            reason = entry.get("reason", "")
            if verdict not in ("PASS", "FAIL", "UNSURE", None):
                raise Invalid
            if not isinstance(reason, str) or len(reason) > 300 or re.search(r"[\x00\ud800-\udfff]", reason):
                raise Invalid
            if submit and (verdict is None or not reason.strip()):
                raise Invalid
            result[key] = dict(verdict=verdict, reason=reason)
        return result

    def save(self, token, revision, answers, *, submit=False) -> dict:
        digest = _digest(token)
        if type(revision) is not int or revision < 0 or type(submit) is not bool:
            raise Invalid
        with closing(self._connect()) as db, db:
            # Readers see only committed versions. Serialize check + update across tabs.
            db.execute("BEGIN IMMEDIATE")
            state = self._read(db, digest)
            if state["receipt"]:
                if submit and state["answers"] == answers:
                    return state  # Retry after a lost response, never issue a second receipt.
                raise Conflict
            if state["revision"] != revision:
                raise Conflict
            validated = self._validate(answers, submit)
            db.execute("""
                UPDATE ballots SET revision = revision + 1, answers = ?, receipt = ?, submitted_at = ?
                WHERE credential_hash = ? AND batch = ?
            """, (json.dumps(validated), secrets.token_hex(12) if submit else None,
                  datetime.now(timezone.utc).isoformat() if submit else None, digest, self.batch))
            return self._read(db, digest)

    def submissions(self) -> list[dict]:
        """Local review export only. No credentials, incomplete drafts or other batches."""
        with closing(self._connect()) as db:
            return [dict(annotator=row["annotator"], input_hashes=self._hashes.copy(), **_state(row))
                    for row in db.execute("""
                        SELECT annotator, revision, answers, receipt, submitted_at FROM ballots
                        WHERE batch = ? AND receipt IS NOT NULL ORDER BY submitted_at, receipt
                    """, (self.batch,))]
