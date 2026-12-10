"""Named API credentials: SQLite stores random-token hashes, never raw keys."""
from contextlib import contextmanager
import hashlib
import re
import secrets
import sqlite3
import time


@contextmanager
def _database(root):
    path = root / 'state/control.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS client_api_keys (
        name TEXT PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL,
        disabled INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL)""")
    try:
        with db:
            yield db
    finally:
        db.close()


def authenticate(root, supplied):
    if not isinstance(supplied, str) or not 16 <= len(supplied) <= 512:
        return None
    digest = hashlib.sha256(supplied.encode()).hexdigest()
    with _database(root) as db:
        row = db.execute('SELECT name FROM client_api_keys WHERE sha256=? AND disabled=0', (digest,)).fetchone()
        return row['name'] if row else None


def listing(root):
    with _database(root) as db:
        return [dict(row) for row in db.execute('SELECT name,disabled,created_at FROM client_api_keys ORDER BY name')]


def issue(root, name):
    if not isinstance(name, str) or not re.fullmatch(r'[a-z][a-z0-9-]{1,63}', name):
        raise ValueError('Client name must be 2-64 lowercase letters, digits or hyphens')
    if name == 'gateway-internal':
        raise ValueError('Reserved client name')
    with _database(root) as db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute('SELECT disabled FROM client_api_keys WHERE name=?', (name,)).fetchone()
        if old and not old['disabled']:
            raise ValueError('Client already has a key; revoke it before issuing a replacement')
        token = secrets.token_urlsafe(32)
        created = int(time.time())
        db.execute('INSERT OR REPLACE INTO client_api_keys VALUES (?,?,0,?)',
                   (name, hashlib.sha256(token.encode()).hexdigest(), created))
        return {'name': name, 'key': token, 'created_at': created}


def revoke(root, name):
    with _database(root) as db:
        if db.execute('UPDATE client_api_keys SET disabled=1 WHERE name=?', (name,)).rowcount != 1:
            raise ValueError('Unknown client')
    return {'name': name, 'revoked': True}
