"""Historial privado del atleta configurado en esta instalación."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


@contextmanager
def database():
    path = Path(os.getenv("TRAINING_DB", Path(__file__).parent / "data" / "training.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS history (
            kind TEXT NOT NULL, id TEXT NOT NULL, day TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY (kind, id))""")
        db.execute("CREATE INDEX IF NOT EXISTS by_day ON history(kind, day)")
        yield db


def write(db, kind, entries):
    db.executemany(
        """INSERT INTO history VALUES (?, ?, ?, ?)
           ON CONFLICT(kind, id) DO UPDATE SET day=excluded.day, payload=excluded.payload""",
        ((kind, str(key), day, json.dumps(item, ensure_ascii=False))
         for key, day, item in entries if key is not None and day),
    )


def archive(kind, entries):
    """Una falla de disco no debe impedir una consulta normal de Garmin."""
    try:
        with database() as db:
            write(db, kind, entries)
    except (sqlite3.Error, OSError, TypeError, ValueError):
        logging.getLogger(__name__).warning("No pude guardar %s", kind, exc_info=True)


def read(db, kind, start, end):
    rows = db.execute(
        "SELECT id, payload FROM history WHERE kind=? AND day BETWEEN ? AND ? ORDER BY day, id",
        (kind, str(start), str(end)),
    )
    return {key: json.loads(payload) for key, payload in rows}
