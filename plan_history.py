"""Copia local de los entrenamientos del entrenador.

TrainingPeaks borra de Garmin cada sesión cuando la completás: queda la
actividad (con `workoutId` y el título de la sesión en el nombre) pero ya no se
pueden leer los pasos planificados. Por eso, cada vez que leemos el plan,
guardamos acá el detalle de cada sesión por `workoutId`, y la evaluación
semanal lo usa para comparar lo hecho contra lo pedido.

Archivo: plan_history.json en la carpeta del proyecto (datos personales: está
en .gitignore).
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

FILE = Path(__file__).resolve().parent / "plan_history.json"
_lock = threading.Lock()


def _load() -> dict[str, Any]:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(entries: list[dict[str, Any]]) -> None:
    """Guarda/actualiza sesiones; cada una necesita 'workout_id'."""
    entries = [e for e in entries if e.get("workout_id") is not None]
    if not entries:
        return
    with _lock:
        data = _load()
        changed = False
        for e in entries:
            key = str(e["workout_id"])
            if data.get(key) != e:
                data[key] = e
                changed = True
        if not changed:
            return
        fd, tmp = tempfile.mkstemp(dir=FILE.parent, prefix=".plan_history.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, FILE)
        finally:
            Path(tmp).unlink(missing_ok=True)


def get(workout_id: Any) -> Optional[dict[str, Any]]:
    if workout_id is None:
        return None
    with _lock:
        return _load().get(str(workout_id))
