"""Two independent ratings followed by adjudication and an immutable export."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sqlite3
from unicodedata import normalize

from .ballots import Conflict, Denied, Invalid, _digest, _state
from .contracts import Candidate, fingerprint
from .rubric import VERSION, validate_answer


def _now():
    return datetime.now(timezone.utc).isoformat()


def _material(text):
    # Ignore width, whitespace, numbering of evidence rows and case IDs. This
    # cannot detect paraphrases, other excerpts from an event or another DB.
    return fingerprint("".join(normalize("NFKC", text).casefold().split()))


def _unresolved(answers):
    return any(item["verdict"] == "UNSURE" for item in answers.values())


def _materials(tasks):
    return {_material(text) for t in tasks for text in (t.question, *(e.text for e in t.evidence))}


class Panel:
    """A batch binds a set of inputs, partition and rubric, independent of file order."""

    def __init__(self, path: Path, candidates: list[Candidate], *, split="dev"):
        self._path = path
        self._tasks = {task.case_id: task.model_copy(deep=True) for task in candidates}
        if (not candidates or len(self._tasks) != len(candidates)
                or split not in ("dev", "selection", "blind")):
            raise Invalid
        hashes = {key: fingerprint(task.model_dump()) for key, task in self._tasks.items()}
        self._meta = dict(split=split, rubric_version=VERSION, input_hashes=hashes)
        self.batch = fingerprint(self._meta)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS panel_v2_partition (
                    material TEXT PRIMARY KEY, split TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS panel_v2_batch (
                    batch TEXT PRIMARY KEY, case_order TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS panel_v2_member (
                    batch TEXT NOT NULL, role TEXT NOT NULL, credential_hash TEXT UNIQUE NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0, answers TEXT NOT NULL DEFAULT '{}',
                    receipt TEXT UNIQUE, submitted_at TEXT, PRIMARY KEY (batch, role)
                );
                CREATE TABLE IF NOT EXISTS panel_v2_disputed (
                    batch TEXT NOT NULL, revision INTEGER NOT NULL, answers TEXT NOT NULL,
                    receipt TEXT NOT NULL, submitted_at TEXT NOT NULL, PRIMARY KEY (batch, revision)
                );
                CREATE TABLE IF NOT EXISTS panel_v2_snapshot (
                    batch TEXT PRIMARY KEY, frozen_at TEXT NOT NULL, digest TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
            """)

    def _connect(self):
        db = sqlite3.connect(self._path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def issue(self, *, public_examples=()) -> dict:
        """Register all three roles or none. Only the issuer receives the raw codes."""
        identities = {role: secrets.token_urlsafe(32) for role in ("a", "b", "reviewer")}
        materials = _materials(self._tasks.values())
        split = self._meta["split"]
        if split != "dev" and materials.intersection(_materials(public_examples)):
            raise Conflict("public practice or development material")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM panel_v2_batch WHERE batch=?", (self.batch,)).fetchone():
                raise Conflict("batch already assigned")
            for key in materials:
                row = db.execute("SELECT split FROM panel_v2_partition WHERE material=?", (key,)).fetchone()
                if row is not None and row["split"] != split:
                    raise Conflict("question or evidence overlaps another split")
                if row is None:
                    db.execute("INSERT INTO panel_v2_partition VALUES (?, ?)", (key, split))
            db.execute("INSERT INTO panel_v2_batch VALUES (?, ?)", (self.batch, json.dumps(list(self._tasks))))
            db.executemany(
                "INSERT INTO panel_v2_member(batch, role, credential_hash) VALUES (?, ?, ?)",
                [(self.batch, role, _digest(token)) for role, token in identities.items()])
        return identities

    def _read(self, db, digest):
        row = db.execute("""
            SELECT m.role, m.revision, m.answers, m.receipt, m.submitted_at, b.case_order,
                   s.frozen_at, s.digest
            FROM panel_v2_member m JOIN panel_v2_batch b USING (batch)
            LEFT JOIN panel_v2_snapshot s USING (batch)
            WHERE m.batch=? AND m.credential_hash=?
        """, (self.batch, digest)).fetchone()
        if row is None:
            raise Denied
        order = json.loads(row["case_order"])
        role = row["role"]
        state = dict(**_state(row), role=role, frozen=row["frozen_at"] is not None,
                     case_order=order[::-1] if role == "b" else order, can_revise=False)
        if role == "reviewer":
            submitted = db.execute("""
                SELECT role, answers FROM panel_v2_member
                WHERE batch=? AND role IN ('a','b') AND receipt IS NOT NULL
            """, (self.batch,))
            reviews = {r["role"]: json.loads(r["answers"]) for r in submitted}
            can_revise = bool(row["receipt"]) and not state["frozen"] and _unresolved(state["answers"])
            state.update(batch=self.batch, split=self._meta["split"], ready=len(reviews) == 2,
                         reviews=[reviews.get("a"), reviews.get("b")], frozen_at=row["frozen_at"],
                         digest=row["digest"], can_revise=can_revise)
        return state

    def read(self, token):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            return self._read(db, _digest(token))

    def _validate(self, answers, submit):
        if not isinstance(answers, dict) or not answers.keys() <= self._tasks.keys():
            raise Invalid
        if submit and answers.keys() != self._tasks.keys():
            raise Invalid
        try:
            return {k: validate_answer(item, self._tasks[k], draft=not submit)
                    for k, item in answers.items()}
        except ValueError:
            raise Invalid from None

    def save(self, token, revision, answers, *, submit=False):
        if type(revision) is not int or revision < 0 or type(submit) is not bool:
            raise Invalid
        digest = _digest(token)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._read(db, digest)
            if state["role"] == "reviewer" and not state["ready"]:
                raise Conflict("both independent submissions required")
            if state["receipt"] and submit and state["answers"] == self._validate(answers, True):
                return state  # A repeated submit can recover a lost receipt.
            if (state["revision"] != revision or state["frozen"]
                    or (state["receipt"] and not state["can_revise"])):
                raise Conflict
            cleaned = self._validate(answers, submit)
            if state["can_revise"]:
                db.execute("""
                    INSERT INTO panel_v2_disputed(batch, revision, answers, receipt, submitted_at)
                    SELECT batch, revision, answers, receipt, submitted_at FROM panel_v2_member
                    WHERE batch=? AND role='reviewer'
                """, (self.batch,))
            db.execute("""
                UPDATE panel_v2_member SET revision=revision+1, answers=?, receipt=?, submitted_at=?
                WHERE batch=? AND credential_hash=?
            """, (json.dumps(cleaned), secrets.token_hex(12) if submit else None,
                  _now() if submit else None, self.batch, digest))
            return self._read(db, digest)

    def freeze(self, token, revision):
        digest = _digest(token)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            state = self._read(db, digest)
            if state["role"] != "reviewer":
                raise Denied
            if type(revision) is not int or revision < 0:
                raise Invalid
            if (state["revision"] != revision or state["frozen"] or not state["ready"]
                    or not state["receipt"] or state["can_revise"]):
                raise Conflict("freeze requires complete, resolved adjudication")
            snapshot = dict(**self._meta, batch=self.batch, frozen_at=_now(),
                            gold=self._validate(state["answers"], True),
                            reviews=[self._validate(items, True) for items in state["reviews"]])
            db.execute("INSERT INTO panel_v2_snapshot VALUES (?, ?, ?, ?)",
                       (self.batch, snapshot["frozen_at"], fingerprint(snapshot), json.dumps(snapshot)))
            return self._read(db, digest)

    def snapshot(self):
        """Operator-only export. Never reconstruct gold from mutable rows."""
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM panel_v2_snapshot WHERE batch=?", (self.batch,)).fetchone()
        if row is None:
            raise Conflict("batch not frozen")
        payload = json.loads(row["payload"])
        if (fingerprint(payload) != row["digest"] or payload.get("batch") != self.batch
                or payload.get("frozen_at") != row["frozen_at"]
                or any(payload.get(k) != v for k, v in self._meta.items())):
            raise Invalid
        return dict(**payload, digest=row["digest"])
