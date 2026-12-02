"""Persistent web accounts, login sessions and saved fridge snapshots."""

from contextlib import closing, contextmanager
from hashlib import scrypt, sha256
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
from threading import BoundedSemaphore
from time import time

from agent.tools.recipe_search import validate_pantry

SESSION_SECONDS = 7 * 24 * 60 * 60


class AccountError(ValueError):
    def __init__(self, status, message, *, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


class AccountStore:
    def __init__(self, path=None, *, database_url=None):
        self.database_url = database_url
        if database_url is None:
            self.path = Path(path).expanduser().resolve()
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._password_checks = BoundedSemaphore(2)
        identity = "BIGINT GENERATED ALWAYS AS IDENTITY" if database_url else "INTEGER"
        binary = "BYTEA" if database_url else "BLOB"
        with self._connect() as db:
            if not database_url:
                db.execute("BEGIN IMMEDIATE")
            db.execute(f"""
                CREATE TABLE IF NOT EXISTS users (
                    id {identity} PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    salt {binary} NOT NULL,
                    digest {binary} NOT NULL,
                    pantry TEXT,
                    pantry_revision BIGINT NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0,
                    failed_at BIGINT NOT NULL DEFAULT 0
                )
            """)
            db.execute(f"""
                CREATE TABLE IF NOT EXISTS sessions (
                    digest {binary} PRIMARY KEY,
                    user_id BIGINT NOT NULL REFERENCES users(id),
                    expires_at BIGINT NOT NULL
                )
            """)
            if database_url:
                db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS pantry_revision BIGINT NOT NULL DEFAULT 0")
            elif "pantry_revision" not in {column["name"] for column in db.execute("PRAGMA table_info(users)")}:
                db.execute("ALTER TABLE users ADD COLUMN pantry_revision BIGINT NOT NULL DEFAULT 0")

    @contextmanager
    def _connect(self):
        if self.database_url:
            import psycopg
            from psycopg.rows import dict_row

            try:
                with psycopg.connect(self.database_url, connect_timeout=10, row_factory=dict_row,
                                     prepare_threshold=None) as db:
                    yield db
            except psycopg.Error as exc:
                raise AccountError(503, "The account database is unavailable. Please try again.") from exc
        else:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                yield db

    def _execute(self, db, statement, parameters):
        if self.database_url:
            statement = statement.replace("?", "%s")
        return db.execute(statement, parameters)

    def _password_digest(self, password, salt):
        if not self._password_checks.acquire(blocking=False):
            raise AccountError(429, "Too many sign-in requests. Try again shortly.")
        try:
            return scrypt(password.encode("utf-8"), salt=salt, n=2**16, r=8, p=1, maxmem=128 * 1024**2)
        finally:
            self._password_checks.release()

    def sign_in(self, username, password, *, create=False):
        if not isinstance(username, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{3,32}", username.strip()):
            raise AccountError(400, "Use a 3–32 character username with letters, numbers, dots, hyphens or underscores.")
        if not isinstance(password, str) or not password or len(password) > 128 or (create and len(password) < 12):
            raise AccountError(400, "Enter a password of 12–128 characters." if create else "Enter your password.")
        username = username.strip().lower()
        now = int(time())
        with self._connect() as db:
            if create:
                salt = secrets.token_bytes(16)
                digest = self._password_digest(password, salt)
                user = self._execute(db, """INSERT INTO users (username, salt, digest)
                                            VALUES (?, ?, ?) ON CONFLICT (username) DO NOTHING
                                            RETURNING id""", (username, salt, digest)).fetchone()
                if user is None:
                    raise AccountError(409, "That username is already in use.")
                user_id = user["id"]
            else:
                user = self._execute(db, "SELECT * FROM users WHERE username = ?", (username,)).fetchone()
                recent = user is not None and user["failed_at"] > now - 300
                if recent and user["failures"] >= 5:
                    raise AccountError(429, "Too many sign-in attempts. Try again in a few minutes.")
                digest = self._password_digest(password, user["salt"] if user else bytes(16))
                if user is None or not hmac.compare_digest(digest, user["digest"]):
                    if user is not None:
                        self._execute(db, """UPDATE users SET failures = CASE WHEN failed_at > ? THEN failures + 1 ELSE 1 END,
                                      failed_at = ? WHERE id = ?""", (now - 300, now, user["id"]))
                        db.commit()
                    raise AccountError(401, "Incorrect username or password.")
                user_id = user["id"]
                self._execute(db, "UPDATE users SET failures = 0, failed_at = 0 WHERE id = ?", (user_id,))
            token = secrets.token_urlsafe(32)
            self._execute(db, "DELETE FROM sessions WHERE expires_at <= ?", (now,))
            self._execute(db, "INSERT INTO sessions (digest, user_id, expires_at) VALUES (?, ?, ?)",
                       (session_digest(token), user_id, now + SESSION_SECONDS))
        return token

    def user(self, token):
        if not token:
            return None
        with self._connect() as db:
            return self._user(db, token)

    def _user(self, db, token):
        return self._execute(db, """SELECT users.id, users.username, users.pantry, users.pantry_revision
                             FROM sessions JOIN users ON users.id = sessions.user_id
                             WHERE sessions.digest = ? AND sessions.expires_at > ?""",
                          (session_digest(token), int(time()))).fetchone()

    def sign_out(self, token):
        if token:
            with self._connect() as db:
                self._execute(db, "DELETE FROM sessions WHERE digest = ?", (session_digest(token),))

    def save_pantry(self, token, pantry, *, expected_revision):
        if not token:
            raise AccountError(401, "Log in to save your account's fridge.")
        if type(expected_revision) is not int or not 0 <= expected_revision <= 2**53 - 1:
            raise AccountError(428, "Load the latest fridge before saving.", code="fridge_conflict")
        issue = validate_pantry(pantry)
        if issue:
            raise AccountError(400, issue["message"])
        saved = json.dumps(pantry, allow_nan=False)
        with self._connect() as db:
            # A single guarded write, so only one device can save against a given revision.
            row = self._execute(db, """UPDATE users
                                       SET pantry = ?, pantry_revision = pantry_revision + 1
                                       WHERE pantry_revision = ? AND id = (
                                           SELECT user_id FROM sessions WHERE digest = ? AND expires_at > ?
                                       ) RETURNING pantry_revision""",
                                (saved, expected_revision, session_digest(token), int(time()))).fetchone()
            if row:
                return row["pantry_revision"]
            if self._user(db, token) is None:
                raise AccountError(401, "Your login has expired. Log in again to save your fridge.")
            raise AccountError(409, "Your fridge was updated elsewhere. Load the latest fridge before saving.",
                               code="fridge_conflict")


def session_digest(token):
    return sha256(token.encode("ascii")).digest()
