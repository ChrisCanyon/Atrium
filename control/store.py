"""SQLite state for operator configuration and chat-model experiments."""

import hashlib
import json
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

LOCK = threading.RLock()


class ConfigurationInUseError(Exception):
    """A tested or published configuration must keep its original settings."""


def utcnow():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=30000")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS route_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            document TEXT NOT NULL,
            updated_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS models (
            sha256 TEXT PRIMARY KEY,
            size_bytes INTEGER NOT NULL,
            metadata TEXT NOT NULL,
            created_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS model_locations (
            sha256 TEXT NOT NULL REFERENCES models(sha256),
            node TEXT NOT NULL,
            path TEXT NOT NULL,
            PRIMARY KEY (node, path)
        );
        CREATE TABLE IF NOT EXISTS configurations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fingerprint TEXT NOT NULL UNIQUE,
            model_sha256 TEXT REFERENCES models(sha256),
            node TEXT NOT NULL,
            settings TEXT NOT NULL,
            created_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS benchmark_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            configuration_id INTEGER NOT NULL REFERENCES configurations(id),
            kind TEXT NOT NULL,
            state TEXT NOT NULL,
            options TEXT NOT NULL,
            result TEXT NOT NULL DEFAULT '{}',
            error TEXT,
            created_utc TEXT NOT NULL,
            updated_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS image_benchmark_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            state TEXT NOT NULL,
            specification TEXT NOT NULL,
            result TEXT NOT NULL DEFAULT '{}',
            error TEXT,
            created_utc TEXT NOT NULL,
            updated_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS deployment_configurations (
            deployment TEXT PRIMARY KEY,
            configuration_id INTEGER NOT NULL REFERENCES configurations(id)
        );
        CREATE TABLE IF NOT EXISTS saved_profiles (
            name TEXT PRIMARY KEY,
            configuration_id INTEGER NOT NULL REFERENCES configurations(id)
        );
        CREATE TABLE IF NOT EXISTS deployment_load_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deployment TEXT NOT NULL,
            signature TEXT NOT NULL,
            seconds REAL NOT NULL CHECK (seconds >= 0),
            created_utc TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS deployment_load_lookup
            ON deployment_load_samples(deployment, signature, id DESC);
    """)
    try:
        with db:
            yield db
    finally:
        db.close()


def init(path, legacy_routes, root):
    """Import once. Later JSON edits cannot silently supersede the database."""
    with LOCK, connect(path) as db:
        if db.execute("SELECT 1 FROM route_state WHERE id=1").fetchone():
            _import_profiles(db, Path(root))
            return
        source = Path(legacy_routes)
        raw = source.read_text(encoding="utf-8-sig")
        data = json.loads(raw)
        backup = Path(path).parent / "migration-backup" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup.mkdir(parents=True, exist_ok=False)
        shutil.copy2(source, backup / source.name)
        for name, row in data.get("deployments", {}).items():
            profile = row.get("profile")
            if not profile:
                continue
            candidate = (Path(root) / profile).resolve()
            if candidate.is_file() and candidate.is_relative_to(Path(root).resolve()):
                target = backup / profile
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(candidate, target)
                try:
                    settings = json.loads(candidate.read_text(encoding="utf-8-sig"))
                    config_id = add_configuration(db, settings, row["node"], None)
                    db.execute("INSERT OR REPLACE INTO deployment_configurations VALUES (?, ?)", (name, config_id))
                except (ValueError, KeyError):
                    pass
        db.execute("INSERT INTO route_state VALUES (1, ?, ?)", (json.dumps(data), utcnow()))
        _import_profiles(db, Path(root))


def _profile_node(db, root, source, settings):
    saved = db.execute("SELECT document FROM route_state WHERE id=1").fetchone()
    if saved:
        rows = json.loads(saved[0]).get("deployments", {}).values()
        roles = {row["node"] for row in rows
                 if row.get("profile") == source.relative_to(root).as_posix()}
        if len(roles) == 1:
            return roles.pop()
    from gateway import nodes
    return nodes.role_for_id(settings["node_id"], root)


def _import_profiles(db, root):
    """Backfill named presets once; never re-import edits after DB ownership begins."""
    if db.execute("SELECT 1 FROM saved_profiles LIMIT 1").fetchone():
        return
    for source in sorted((root / "profiles/custom").glob("*.json")):
        try:
            settings = json.loads(source.read_text(encoding="utf-8-sig"))
            node = _profile_node(db, root, source, settings)
            config_id = add_configuration(db, settings, node, None)
            db.execute("INSERT OR IGNORE INTO saved_profiles VALUES (?, ?)", (source.stem, config_id))
        except (OSError, ValueError, KeyError):
            continue


def routes(path):
    with connect(path) as db:
        row = db.execute("SELECT document FROM route_state WHERE id=1").fetchone()
        if row is None:
            raise RuntimeError("Control database has no route registry")
        return json.loads(row["document"])


def save_routes(path, data):
    with LOCK, connect(path) as db:
        db.execute("UPDATE route_state SET document=?, updated_utc=? WHERE id=1",
                   (json.dumps(data), utcnow()))


def add_model(path, digest, size, metadata, node, location):
    with LOCK, connect(path) as db:
        db.execute("INSERT OR IGNORE INTO models VALUES (?, ?, ?, ?)",
                   (digest, size, json.dumps(metadata), utcnow()))
        db.execute("INSERT OR REPLACE INTO model_locations VALUES (?, ?, ?)",
                   (digest, node, location))
    return digest


def list_models(path):
    with connect(path) as db:
        rows = db.execute("""
            SELECT m.sha256, m.size_bytes, m.metadata, l.node, l.path
            FROM models m JOIN model_locations l USING (sha256)
            ORDER BY l.node, l.path
        """).fetchall()
        return [dict(row, metadata=json.loads(row["metadata"])) for row in rows]


def add_configuration(db, settings, node, model_sha256):
    encoded = json.dumps(settings, sort_keys=True, separators=(",", ":"))
    identity = node + "\n" + encoded
    if model_sha256:
        identity = node + "\n" + model_sha256 + "\n" + encoded
    fingerprint = hashlib.sha256(identity.encode()).hexdigest()
    db.execute("INSERT OR IGNORE INTO configurations (fingerprint, model_sha256, node, settings, created_utc) VALUES (?, ?, ?, ?, ?)",
               (fingerprint, model_sha256, node, encoded, utcnow()))
    return db.execute("SELECT id FROM configurations WHERE fingerprint=?", (fingerprint,)).fetchone()["id"]


def save_configuration(path, settings, node, model_sha256=None):
    with LOCK, connect(path) as db:
        return add_configuration(db, settings, node, model_sha256)


def configuration(path, config_id):
    with connect(path) as db:
        row = db.execute("SELECT * FROM configurations WHERE id=?", (config_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown configuration")
        return dict(row, settings=json.loads(row["settings"]))


def delete_configuration(path, config_id):
    with LOCK, connect(path) as db:
        if db.execute("SELECT 1 FROM configurations WHERE id=?", (config_id,)).fetchone() is None:
            raise KeyError("Unknown configuration")
        references = (("benchmark_runs", "benchmark results"),
                      ("deployment_configurations", "published deployments"),
                      ("saved_profiles", "saved profiles"))
        for table, label in references:
            if db.execute(f"SELECT 1 FROM {table} WHERE configuration_id=? LIMIT 1",
                          (config_id,)).fetchone():
                raise ConfigurationInUseError("Configuration is used by " + label)
        db.execute("DELETE FROM configurations WHERE id=?", (config_id,))
    return {"deleted": True, "configuration_id": config_id}


def configurations(path, model_sha256=None):
    with connect(path) as db:
        if model_sha256:
            rows = db.execute("SELECT * FROM configurations WHERE model_sha256=? ORDER BY id DESC",
                              (model_sha256,)).fetchall()
        else:
            rows = db.execute("SELECT * FROM configurations ORDER BY id DESC").fetchall()
        result = [dict(row, settings=json.loads(row["settings"])) for row in rows]
        return [row for row in result if
                isinstance(row["settings"].get("context_size"), int) and
                str(row["settings"].get("model_path", "")).lower().endswith(".gguf")]


def set_deployment_configuration(path, deployment, config_id):
    with LOCK, connect(path) as db:
        db.execute("INSERT OR REPLACE INTO deployment_configurations VALUES (?, ?)",
                   (deployment, config_id))


def deployment_configuration(path, deployment):
    with connect(path) as db:
        row = db.execute("SELECT configuration_id FROM deployment_configurations WHERE deployment=?",
                         (deployment,)).fetchone()
        return configuration(path, row["configuration_id"]) if row else None


def record_deployment_load(path, deployment, signature, seconds):
    """Keep a bounded history of successful cold starts for one configuration."""
    if not deployment or not signature or not isinstance(seconds, (int, float)) or seconds < 0:
        raise ValueError("Invalid deployment load sample")
    with LOCK, connect(path) as db:
        db.execute("INSERT INTO deployment_load_samples (deployment, signature, seconds, created_utc) "
                   "VALUES (?, ?, ?, ?)", (deployment, signature, seconds, utcnow()))
        db.execute("DELETE FROM deployment_load_samples WHERE deployment=? AND signature=? AND id NOT IN "
                   "(SELECT id FROM deployment_load_samples WHERE deployment=? AND signature=? "
                   "ORDER BY id DESC LIMIT 8)",
                   (deployment, signature, deployment, signature))
        db.execute("DELETE FROM deployment_load_samples WHERE deployment=? AND id NOT IN "
                   "(SELECT id FROM deployment_load_samples WHERE deployment=? "
                   "ORDER BY id DESC LIMIT 64)", (deployment, deployment))


def deployment_load_samples(path, signatures):
    """Return current-configuration samples only, newest first."""
    with connect(path) as db:
        rows = db.execute("SELECT deployment, signature, seconds, created_utc "
                          "FROM deployment_load_samples ORDER BY id DESC").fetchall()
    return {name: [dict(row) for row in rows
                   if row["deployment"] == name and row["signature"] == signature][:8]
            for name, signature in signatures.items()}


def save_named_profile(path, name, settings, node):
    with LOCK, connect(path) as db:
        existing = db.execute("SELECT 1 FROM saved_profiles WHERE name=?", (name,)).fetchone()
        if existing:
            raise FileExistsError("Profile already exists")
        config_id = add_configuration(db, settings, node, None)
        db.execute("INSERT INTO saved_profiles VALUES (?, ?)", (name, config_id))
        return config_id


def named_profile(path, name):
    with connect(path) as db:
        row = db.execute("SELECT configuration_id FROM saved_profiles WHERE name=?", (name,)).fetchone()
        if row is None:
            raise KeyError("Unknown saved profile")
        return configuration(path, row["configuration_id"])


def materialize_profile(path, name, root):
    try:
        settings = named_profile(path, name)["settings"]
    except KeyError:
        legacy = Path(root) / "profiles/custom" / (name + ".json")
        if not legacy.is_file():
            raise
        settings = json.loads(legacy.read_text(encoding="utf-8-sig"))
        from gateway import nodes
        node = nodes.role_for_id(settings["node_id"], root)
        save_named_profile(path, name, settings, node)
    target = Path(root) / "profiles/custom" / (name + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".db.tmp")
    temporary.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    temporary.replace(target)
    return target


def create_run(path, config_id, kind, options):
    with LOCK, connect(path) as db:
        cursor = db.execute("""
            INSERT INTO benchmark_runs (configuration_id, kind, state, options, created_utc, updated_utc)
            VALUES (?, ?, 'queued', ?, ?, ?)
        """, (config_id, kind, json.dumps(options), utcnow(), utcnow()))
        return cursor.lastrowid


def update_run(path, run_id, *, state=None, result=None, error=None):
    with LOCK, connect(path) as db:
        prior = db.execute("SELECT * FROM benchmark_runs WHERE id=?", (run_id,)).fetchone()
        if prior is None:
            raise KeyError("Unknown benchmark")
        db.execute("""
            UPDATE benchmark_runs SET state=?, result=?, error=?, updated_utc=? WHERE id=?
        """, (state or prior["state"], json.dumps(result) if result is not None else prior["result"],
              error, utcnow(), run_id))


def run(path, run_id):
    with connect(path) as db:
        row = db.execute("SELECT * FROM benchmark_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown benchmark")
        return dict(row, options=json.loads(row["options"]), result=json.loads(row["result"]))


def runs(path, config_id=None):
    with connect(path) as db:
        rows = (db.execute("SELECT * FROM benchmark_runs WHERE configuration_id=? ORDER BY id DESC", (config_id,))
                if config_id else db.execute("SELECT * FROM benchmark_runs ORDER BY id DESC LIMIT 100")).fetchall()
        return [dict(row, options=json.loads(row["options"]), result=json.loads(row["result"])) for row in rows]


def create_image_run(path, specification):
    with LOCK, connect(path) as db:
        now = utcnow()
        cursor = db.execute("""
            INSERT INTO image_benchmark_runs (state, specification, created_utc, updated_utc)
            VALUES ('queued', ?, ?, ?)
        """, (json.dumps(specification), now, now))
        return cursor.lastrowid


def update_image_run(path, run_id, *, state=None, result=None, error=None):
    with LOCK, connect(path) as db:
        prior = db.execute("SELECT * FROM image_benchmark_runs WHERE id=?", (run_id,)).fetchone()
        if prior is None:
            raise KeyError("Unknown image benchmark")
        db.execute("""
            UPDATE image_benchmark_runs SET state=?, result=?, error=?, updated_utc=? WHERE id=?
        """, (state or prior["state"], json.dumps(result) if result is not None else prior["result"],
              error, utcnow(), run_id))


def image_run(path, run_id):
    with connect(path) as db:
        row = db.execute("SELECT * FROM image_benchmark_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown image benchmark")
        return dict(row, specification=json.loads(row["specification"]),
                    result=json.loads(row["result"]))


def image_runs(path):
    with connect(path) as db:
        rows = db.execute("SELECT * FROM image_benchmark_runs ORDER BY id DESC LIMIT 100").fetchall()
        return [dict(row, specification=json.loads(row["specification"]),
                     result=json.loads(row["result"])) for row in rows]


def interrupt_image_runs(path):
    with LOCK, connect(path) as db:
        db.execute("""
            UPDATE image_benchmark_runs SET state='failed', error=?, updated_utc=?
            WHERE state IN ('queued', 'warming', 'running', 'cancelling')
        """, ("Operator service restarted during the image benchmark", utcnow()))
