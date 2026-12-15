"""Registro local de ejecución. Consultar desde la terminal con python -m agent_metrics."""

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3
import time

DB = Path(__file__).resolve().parent / "data" / "agent_metrics.sqlite3"


def _database():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=3)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS requests (
        started_utc TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
        elapsed_ms INTEGER NOT NULL, first_text_ms INTEGER,
        input_chars INTEGER NOT NULL, output_chars INTEGER, images INTEGER,
        tools TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
        cache_read INTEGER, cache_write INTEGER
    )""")
    return db


@dataclass
class Request:
    mode: str
    input_chars: int
    started: float = field(default_factory=time.monotonic)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    status: str = "ok"
    first_text_ms: int | None = None
    tools: Counter = field(default_factory=Counter)
    tokens: Counter = field(default_factory=Counter)
    missing_usage: bool = False

    def elapsed(self):
        return round(1000 * (time.monotonic() - self.started))

    def first_text(self):
        if self.first_text_ms is None:
            self.first_text_ms = self.elapsed()

    def usage(self, usage):
        """Claude informa el total del turno. LiteLLM informa cada ronda por separado."""
        if not hasattr(usage, "get"):
            self.missing_usage = True
            return
        incoming = usage.get("input_tokens", usage.get("prompt_tokens"))
        outgoing = usage.get("output_tokens", usage.get("completion_tokens"))
        if not isinstance(incoming, int) or not isinstance(outgoing, int):
            self.missing_usage = True
            return
        self.tokens["input"] += incoming
        self.tokens["output"] += outgoing
        for key in ("cache_read_input_tokens", "cache_creation_input_tokens"):
            if isinstance(usage.get(key), int):
                self.tokens[key] += usage.get(key)

    def save(self, elapsed, output_chars, images):
        tokens = {} if self.missing_usage else self.tokens
        try:
            with closing(_database()) as db, db:
                db.execute("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    self.timestamp, self.mode, self.status, elapsed, self.first_text_ms,
                    self.input_chars, output_chars, images, json.dumps(self.tools),
                    tokens.get("input"), tokens.get("output"),
                    tokens.get("cache_read_input_tokens"), tokens.get("cache_creation_input_tokens"),
                ))
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).warning("No se pudieron guardar las métricas locales", exc_info=True)


def summary(days=7):
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with closing(_database()) as db:
        rows = db.execute("SELECT * FROM requests WHERE started_utc >= ? ORDER BY started_utc", (since,)).fetchall()
    if not rows:
        return "Todavía no hay consultas registradas en ese período."
    lines = [f"Últimos {days} días · {len(rows)} consultas"]
    for mode in sorted({r["mode"] for r in rows}):
        group = [r for r in rows if r["mode"] == mode]
        ok = [r for r in group if r["status"] == "ok"]
        tools = Counter()
        for row in group:
            tools.update(json.loads(row["tools"]))
        lines.append(f"\n{mode} · {len(ok)} completas de {len(group)} · {sum(tools.values())} llamadas")
        if ok:
            for field_name, label in [("first_text_ms", "Primer texto (ms)"), ("elapsed_ms", "Respuesta (ms)"),
                                      ("input_chars", "Caracteres de entrada"), ("output_chars", "Caracteres de salida")]:
                values = [r[field_name] for r in ok if r[field_name] is not None]
                if values:
                    lines.append(f"{label} · promedio {sum(values) / len(values):.1f}")
        measured = [r for r in group if r["input_tokens"] is not None]
        if measured:
            total = sum(r["input_tokens"] + r["output_tokens"] for r in measured)
            lines.append(f"Entrada y salida · {total} tokens ({total / len(measured):.1f} por consulta). "
                         f"Cobertura {len(measured)}/{len(group)}.")
            for key, label in [("input_tokens", "Entrada"), ("output_tokens", "Salida"),
                               ("cache_read", "Lectura de caché"), ("cache_write", "Escritura de caché")]:
                values = [r[key] for r in measured if r[key] is not None]
                if values:
                    lines.append(f"{label} · {sum(values)} tokens")
        elif mode != "local":
            lines.append("Consumo de tokens sin informar.")
        lines.extend(f"  {name} · {count}" for name, count in tools.most_common())
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Desempeño del agente en esta instalación")
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    if args.days < 1:
        parser.error("El período debe ser positivo.")
    print(summary(args.days))
