"""Atomic deployment configuration changes and durable rollback records."""
import json

from control import store


def _table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS deployment_activations (
        deployment TEXT PRIMARY KEY,
        previous_row TEXT NOT NULL,
        candidate_row TEXT NOT NULL,
        previous_configuration INTEGER,
        created_utc TEXT NOT NULL
    )""")


def pending(path, name=None):
    with store.connect(path) as db:
        _table(db)
        rows = db.execute("SELECT * FROM deployment_activations" +
                          (" WHERE deployment=?" if name else ""), (name,) if name else ()).fetchall()
        return [dict(row, previous_row=json.loads(row["previous_row"]),
                     candidate_row=json.loads(row["candidate_row"])) for row in rows]


def stage(path, name, before, after, configuration_id):
    """Commit the route, configuration binding and recovery record together."""
    with store.LOCK, store.connect(path) as db:
        _table(db)
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM deployment_activations WHERE deployment=?", (name,)).fetchone():
            raise RuntimeError("Deployment has an unfinished activation")
        current = json.loads(db.execute("SELECT document FROM route_state WHERE id=1").fetchone()[0])
        if current != before:
            raise RuntimeError("Routes changed during activation; retry with current settings")
        prior = db.execute("SELECT configuration_id FROM deployment_configurations WHERE deployment=?", (name,)).fetchone()
        db.execute("INSERT INTO deployment_activations VALUES (?, ?, ?, ?, ?)",
                   (name, json.dumps(before["deployments"][name]), json.dumps(after["deployments"][name]),
                    prior[0] if prior else None, store.utcnow()))
        db.execute("UPDATE route_state SET document=?, updated_utc=? WHERE id=1", (json.dumps(after), store.utcnow()))
        db.execute("INSERT OR REPLACE INTO deployment_configurations VALUES (?, ?)", (name, configuration_id))


def finish(path, name):
    with store.LOCK, store.connect(path) as db:
        _table(db)
        db.execute("BEGIN IMMEDIATE")
        record = db.execute("SELECT candidate_row FROM deployment_activations WHERE deployment=?", (name,)).fetchone()
        if not record:
            raise RuntimeError("Activation recovery record is missing")
        current = json.loads(db.execute("SELECT document FROM route_state WHERE id=1").fetchone()[0])
        if current["deployments"].get(name) != json.loads(record[0]):
            raise RuntimeError("Deployment changed before activation completed")
        db.execute("DELETE FROM deployment_activations WHERE deployment=?", (name,))


def rollback(path, name, validate):
    """Restore only this deployment; preserve unrelated alias/route edits."""
    with store.LOCK, store.connect(path) as db:
        _table(db)
        db.execute("BEGIN IMMEDIATE")
        record = db.execute("SELECT * FROM deployment_activations WHERE deployment=?", (name,)).fetchone()
        if not record:
            return
        current = json.loads(db.execute("SELECT document FROM route_state WHERE id=1").fetchone()[0])
        if current["deployments"].get(name) != json.loads(record["candidate_row"]):
            raise RuntimeError("Deployment changed during activation; manual recovery required")
        current["deployments"][name] = json.loads(record["previous_row"])
        validate(current)
        db.execute("UPDATE route_state SET document=?, updated_utc=? WHERE id=1", (json.dumps(current), store.utcnow()))
        if record["previous_configuration"] is None:
            db.execute("DELETE FROM deployment_configurations WHERE deployment=?", (name,))
        else:
            db.execute("INSERT OR REPLACE INTO deployment_configurations VALUES (?, ?)",
                       (name, record["previous_configuration"]))
        db.execute("DELETE FROM deployment_activations WHERE deployment=?", (name,))
