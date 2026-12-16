import hashlib
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager

from .config import LEGACY_EMBEDDING_PROFILE


MAX_DOCUMENTS = 50
MAX_INDEX_CHUNKS = 10_000
MAX_DOCUMENT_BYTES = 96 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload BLOB NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'indexing', 'ready', 'failed')),
    error TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    section TEXT NOT NULL,
    page INTEGER,
    content TEXT NOT NULL,
    embedding BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_document ON chunks(document_id);
CREATE TABLE IF NOT EXISTS index_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at INTEGER NOT NULL,
    question_limit INTEGER NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    revoked_at INTEGER,
    created_at INTEGER NOT NULL
);
"""


class LimitError(Exception):
    pass


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self, embedding_profile=None):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            if embedding_profile is not None:
                previous = db.execute("SELECT value FROM index_settings WHERE key = 'embeddings'").fetchone()
                if embedding_profile != (previous["value"] if previous else LEGACY_EMBEDDING_PROFILE):
                    db.execute("DELETE FROM chunks")
                    db.execute("UPDATE documents SET status = 'queued', error = NULL")
                db.execute(
                    """INSERT INTO index_settings VALUES ('embeddings', ?)
                       ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                    (embedding_profile,),
                )
            db.execute("UPDATE documents SET status = 'queued' WHERE status = 'indexing'")

    def add_documents(self, uploads, *, skip_existing=False):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if skip_existing:
                uploads = [
                    upload for upload in uploads if not db.execute(
                        "SELECT 1 FROM documents WHERE name = ? AND kind = ? AND payload = ? LIMIT 1",
                        upload,
                    ).fetchone()
                ]
            count, total = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(length(payload)), 0) FROM documents"
            ).fetchone()
            if count + len(uploads) > MAX_DOCUMENTS:
                raise LimitError(f"This pilot can hold up to {MAX_DOCUMENTS} documents.")
            if total + sum(len(payload) for _, _, payload in uploads) > MAX_DOCUMENT_BYTES:
                raise LimitError("This pilot can hold up to 96 MiB of uploaded documents.")
            now = int(time.time())
            db.executemany(
                """INSERT INTO documents (id, name, kind, payload, status, created_at)
                   VALUES (?, ?, ?, ?, 'queued', ?)""",
                [(uuid.uuid4().hex, name, kind, payload, now) for name, kind, payload in uploads],
            )
            return len(uploads)

    def documents(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT id, name, kind, length(payload) AS size, status, error
                   FROM documents ORDER BY created_at DESC, rowid DESC"""
            )]

    def claim_document(self):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM documents WHERE status = 'queued' ORDER BY rowid LIMIT 1"
            ).fetchone()
            if row:
                db.execute("UPDATE documents SET status = 'indexing' WHERE id = ?", (row["id"],))
            return row

    def finish_document(self, document_id, pieces, embeddings):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM documents WHERE id = ?", (document_id,)).fetchone()
            if not row or row["status"] != "indexing":
                return
            if db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] + len(pieces) > MAX_INDEX_CHUNKS:
                raise LimitError("The search index is full. Remove a document and retry.")
            previous_size = db.execute("SELECT length(embedding) FROM chunks LIMIT 1").fetchone()
            if previous_size and any(len(vector) != previous_size[0] for vector in embeddings):
                raise LimitError(
                    "The embedding size no longer matches the index. "
                    "Change EMBEDDING_INDEX_REVISION to rebuild it."
                )
            db.executemany(
                """INSERT INTO chunks (id, document_id, section, page, content, embedding)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (uuid.uuid4().hex, document_id, piece.section, piece.page, piece.text, vector)
                    for piece, vector in zip(pieces, embeddings, strict=True)
                ],
            )
            db.execute("UPDATE documents SET status = 'ready', error = NULL WHERE id = ?", (document_id,))

    def fail_document(self, document_id, message):
        with self.connection() as db:
            db.execute(
                "UPDATE documents SET status = 'failed', error = ? WHERE id = ? AND status = 'indexing'",
                (message, document_id),
            )

    def retry_document(self, document_id):
        with self.connection() as db:
            return bool(db.execute(
                "UPDATE documents SET status = 'queued', error = NULL WHERE id = ? AND status = 'failed'",
                (document_id,),
            ).rowcount)

    def delete_document(self, document_id):
        with self.connection() as db:
            return bool(db.execute("DELETE FROM documents WHERE id = ?", (document_id,)).rowcount)

    def has_indexed_chunks(self):
        with self.connection() as db:
            return bool(db.execute(
                "SELECT EXISTS(SELECT 1 FROM chunks c JOIN documents d ON c.document_id = d.id WHERE d.status = 'ready')"
            ).fetchone()[0])

    @contextmanager
    def chunk_texts(self):
        with self.connection() as db:
            yield db.execute(
                """SELECT c.id, c.content FROM chunks c JOIN documents d ON c.document_id = d.id
                   WHERE d.status = 'ready'"""
            )

    @contextmanager
    def search_rows(self):
        with self.connection() as db:
            yield db.execute(
                """SELECT c.id, c.embedding FROM chunks c JOIN documents d ON c.document_id = d.id
                   WHERE d.status = 'ready' ORDER BY c.rowid"""
            )

    def sources(self, ids):
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        with self.connection() as db:
            return {row["id"]: dict(row) for row in db.execute(
                f"""SELECT c.id, c.section, c.page, c.content, d.name, d.kind
                    FROM chunks c JOIN documents d ON c.document_id = d.id
                    WHERE c.id IN ({marks}) AND d.status = 'ready'""",
                ids,
            )}

    def page_source(self, chunk_id):
        with self.connection() as db:
            return db.execute(
                """SELECT c.page, d.payload FROM chunks c JOIN documents d ON c.document_id = d.id
                   WHERE c.id = ? AND d.kind = 'pdf' AND d.status = 'ready'""",
                (chunk_id,),
            ).fetchone()

    def add_invite(self, lifetime_hours, question_limit):
        invite_id = uuid.uuid4().hex
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.connection() as db:
            db.execute(
                "INSERT INTO invites VALUES (?, ?, ?, ?, 0, NULL, ?)",
                (invite_id, digest(token), now + lifetime_hours * 3600, question_limit, now),
            )
        return invite_id, token

    def invites(self):
        with self.connection() as db:
            return db.execute(
                """SELECT id, expires_at, question_limit, used, revoked_at
                   FROM invites ORDER BY rowid DESC LIMIT 50"""
            ).fetchall()

    def invite(self, token):
        if not token or len(token) != 43:
            return None
        with self.connection() as db:
            return db.execute(
                "SELECT * FROM invites WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?",
                (digest(token), int(time.time())),
            ).fetchone()

    def reserve_question(self, invite_id):
        with self.connection() as db:
            return db.execute(
                """UPDATE invites SET used = used + 1
                   WHERE id = ? AND revoked_at IS NULL AND expires_at > ? AND used < question_limit
                   RETURNING question_limit - used""",
                (invite_id, int(time.time())),
            ).fetchone()

    def refund_question(self, invite_id):
        with self.connection() as db:
            db.execute("UPDATE invites SET used = used - 1 WHERE id = ? AND used > 0", (invite_id,))

    def revoke_invite(self, invite_id):
        with self.connection() as db:
            return bool(db.execute(
                "UPDATE invites SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (int(time.time()), invite_id),
            ).rowcount)
