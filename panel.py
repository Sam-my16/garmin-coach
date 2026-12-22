"""Panel visual del atleta en un solo archivo HTML, sin recursos remotos.

    python panel.py             docs/index.html con datos ficticios, apto para publicar
    python panel.py --real      data/panel.html con el historial local, fuera de Git
    python panel.py --actualizar  sincroniza con Garmin y regenera data/panel.html
    python panel.py --servir    http://localhost:8770 con botón para actualizar
    python panel.py --cifrar    data/panel_cifrado.html, con el historial cifrado por una frase
"""
import argparse
import json
import logging
import random
import threading
import time
from base64 import b64encode
from datetime import date, timedelta
from getpass import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from os import replace, urandom
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DAY = timedelta(days=1)
ITERATIONS = 1_000_000
MIN_PHRASE = 20
PORT = 8770
COOLDOWN = 60  # segundos entre consultas manuales a Garmin
log = logging.getLogger(__name__)
_updating = threading.Lock()
_server = None
_last_manual = 0.0


def demo(today=date(2026, 12, 17)):
    """Atleta inventado. Nada se deriva de registros reales."""
    rng = random.Random(4)
    monday = today - today.weekday() * DAY
    sleep, acts = [], []
    for i in range(90, -1, -1):
        total = round(rng.gauss(445, 38))
        deep, rem = round(total * rng.uniform(.15, .21)), round(total * rng.uniform(.19, .25))
        score = round(80 + (total - 445) / 5 + rng.gauss(0, 4))
        sleep.append(dict(d=str(today - i * DAY), score=max(48, min(96, score)), min=total, deep=deep, rem=rem,
                          light=total - deep - rem, awake=rng.randint(6, 34),
                          rhr=round(51 - (90 - i) * .025 + rng.gauss(0, 1.2)),
                          hrv=round(63 + (90 - i) * .06 + rng.gauss(0, 5)), bb=rng.randint(42, 74)))
    # Día de semana: deporte, km y ritmo en s/km, o minutos si no hay distancia
    week = {0: ("strength_training", 0, 50), 1: ("running", 9, 330), 2: ("cycling", 26, 0), 3: ("running", 8, 365),
            4: ("pilates", 0, 45), 6: ("running", 15, 362)}
    for i in range(83, -1, -1):
        d = today - i * DAY
        if d.weekday() not in week or (i and rng.random() < .08):
            continue
        sport, km, base = week[d.weekday()]
        quality = base == 330
        if sport == "running":
            km = round(km * (1 + (83 - i) / 260) * rng.uniform(.93, 1.07), 2)
            pace = base - (83 - i) * .12 + rng.gauss(0, 5)
            secs, hr = km * pace, rng.randint(158, 166) if quality else rng.randint(143, 151)
        elif sport == "cycling":
            km = round(km * rng.uniform(.8, 1.25), 1)
            pace = 3600 / rng.uniform(26, 29)
            secs, hr = km * pace, rng.randint(124, 136)
        else:
            pace, secs, hr = None, base * 60 + rng.randint(-300, 300), rng.randint(98, 116)
        laps = []
        for n in range(int(km) if sport == "running" else 0):
            quick = quality and 2 <= n <= 6
            laps.append([1, round(pace + (-24 if quick else 14 if quality else 0) + rng.gauss(0, 4)),
                         round(hr - 9 + min(n, 5) * 2.4 + (7 if quick else 0) + rng.gauss(0, 1.5))])
        acts.append(dict(d=str(d), sport=sport, km=km, s=round(secs), pace=pace and round(pace), hr=hr,
                         load=round(secs / 60 * (1.9 if quality else 1.35 if km else .7)), rpe=7 if quality else 3,
                         feel="bien" if quality else "muy bien", gain=rng.randint(8, 70) if km else 0, laps=laps))
    titles = [("Fuerza de piernas", 50, "strength_training"), ("5 × 1 km a ritmo de 10K", 55, "running"),
              ("Bici suave", 60, "cycling"), ("Rodaje suave", 50, "running"), ("Pilates", 45, "pilates"),
              None, ("Fondo largo", 100, "running")]
    plan = [dict(d=str(monday + (7 * w + i) * DAY), title=t[0], min=t[1], sport=t[2], steps=[])
            for w in (0, 1) for i, t in enumerate(titles) if t]
    for p in plan:
        if "5 ×" in p["title"]:
            p["steps"] = ["Calentamiento · 15 min", "5 × 1 km a 4:50, pausa de 2 min", "Vuelta a la calma · 10 min"]
        if p["d"] <= str(today):
            p["act"] = next((i for i, a in enumerate(acts) if a["d"] == p["d"] and a["sport"] == p["sport"]), None)
    for a in acts[-4:]:
        a["fit"] = 96 if a["laps"] else None
    acts[-1]["note"] = "Salí cansado del trabajo, pero me fui soltando. Las piernas respondieron bien al final."
    lifts = (("Sentadilla", 60), ("Peso muerto", 75), ("Hip thrust", 80), ("Zancadas", 14))
    return dict(demo=True, today=str(today), updated=None, sleep=sleep, acts=acts, plan=plan,
                strength=[dict(name=n, kg=k) for n, k in lifts],
                state=dict(status="Sin señales sostenidas en los indicadores disponibles", sustained=[], today=[]),
                goal=dict(label="Media maratón", day="2027-03-21", time="1:50:00"))


def goal():
    """Próxima carrera guardada en la memoria del bot."""
    import memory
    import races
    if not memory.MEMORY_FILE.exists():
        return None
    found = []
    for user in json.loads(memory.MEMORY_FILE.read_text(encoding="utf-8")):
        for label, (day, time) in races._saved(int(user))[0].items():
            if day != "sin fecha" and day >= str(date.today())[:len(day)]:
                found.append(dict(label=label, day=day, time=time))
    return min(found, key=lambda g: g["day"], default=None)


def real(today=None):
    """Lee el historial guardado por el bot. No consulta Garmin."""
    import fatigue
    import training_history as history
    today = today or date.today()
    start = today - 119 * DAY
    with history.database() as db:
        nights, activities, notes, laps = (history.read(db, k, start, today)
                                           for k in ("sleep", "activity", "feedback", "laps"))
        plan = history.read(db, "plan", today - 14 * DAY, today + 21 * DAY)
        lifts = history.read(db, "strength", date.min, today)
        sync = history.read(db, "sync", date.min, date.max).get("activities")
        report = fatigue._report(db, date.fromisoformat(sync["end"]), sync) if sync else None

    def whole(x):
        return None if x is None else round(x)
    sleep = [dict(d=n["date"], score=n.get("sleep_score"), min=whole(n.get("total_sleep_min")),
                  deep=n.get("deep_min"), rem=n.get("rem_min"), light=n.get("light_min"), awake=n.get("awake_min"),
                  rhr=n.get("resting_hr"), hrv=whole(n.get("avg_overnight_hrv")), bb=n.get("body_battery_change"))
             for n in nights.values()]
    acts, by_workout = [], {}
    for key, a in activities.items():
        note, hr = notes.get(key, {}), a.get("hr") or 0
        # Un promedio menor de 60 lpm al correr o pedalear es una falla del sensor
        if hr < (60 if a.get("km") else 30):
            hr = None
        if a.get("workout_id"):
            by_workout.setdefault(str(a["workout_id"]), len(acts))
        acts.append(dict(d=a["date"], sport=a["sport"], km=round(a.get("km") or 0, 2), s=round(a.get("seconds") or 0),
                         pace=whole(a.get("pace") or None), hr=whole(hr), load=whole(a.get("load")),
                         gain=round(a.get("gain") or 0), rpe=note.get("rpe"), feel=note.get("feel"),
                         fit=note.get("garmin_compliance"), note=note.get("note"),
                         laps=[[round(l["distance_m"] / 1000, 2), round(l["pace_s_per_km"]), whole(l.get("avg_hr"))]
                               for l in laps.get(key, []) if l.get("pace_s_per_km") and (l.get("distance_m") or 0) >= 50]))
    weights = {}
    for row in sorted(lifts.values(), key=lambda r: (r["date"], r["line"])):
        if row.get("weight_kg") is not None:
            weights[row["exercise"]] = row["weight_kg"]
    # Primero el vínculo de Garmin. Si falta, misma fecha y deporte sin otra sesión asignada
    sessions, used = [], set(by_workout[k] for k in plan if k in by_workout)
    for key, p in plan.items():
        act = by_workout.get(key)
        if act is None:
            act = next((i for i, a in enumerate(acts) if i not in used and a["d"] == p["date"]
                        and p.get("sport") and p["sport"].split("_")[0] in a["sport"]), None)
            used.add(act)
        sessions.append(dict(d=p["date"], title=p["title"], min=p.get("est_duration_min"), km=p.get("est_distance_km"),
                             sport=p.get("sport"), steps=p.get("steps") or [], notes=p.get("coach_notes"), act=act))
    return dict(demo=False, today=str(today), updated=sync["updated"] if sync else None, sleep=sleep, acts=acts,
                plan=sessions,
                strength=[dict(name=k, kg=v) for k, v in weights.items()],
                state=report and dict(status=report["status"], sustained=report["sustained"],
                                      today=report["today_changes"]),
                goal=goal())


def week(data):
    """Lo mínimo para el widget del teléfono: sesiones desde el lunes y kilómetros corridos por día."""
    today = date.fromisoformat(data["today"])
    monday = str(today - today.weekday() * DAY)
    sessions = []
    for p in data["plan"]:
        if p["d"] < monday:
            continue
        a = data["acts"][p["act"]] if p.get("act") is not None else None
        sessions.append(dict(d=p["d"], title=p["title"], done=a is not None, km=(a and a["km"]) or p.get("km"),
                             min=round(a["s"] / 60) if a else p.get("min")))
    run = {}
    for a in data["acts"]:
        if a["d"] >= monday and "running" in a["sport"]:
            run[a["d"]] = round(run.get(a["d"], 0) + a["km"], 2)
    return dict(updated=data["updated"], sessions=sorted(sessions, key=lambda s: s["d"]), run=run)


def write_private(data):
    write(ROOT / "data/panel.html", render(data))
    write(ROOT / "data/semana.json", json.dumps(week(data), ensure_ascii=False, allow_nan=False))


def encrypt(data, phrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    if len(phrase) < MIN_PHRASE:
        raise ValueError(f"Usá una frase de al menos {MIN_PHRASE} caracteres, con varias palabras al azar.")
    salt, iv = urandom(16), urandom(12)
    key = PBKDF2HMAC(SHA256(), 32, salt, ITERATIONS).derive(phrase.encode("utf-8"))
    body = AESGCM(key).encrypt(iv, json.dumps(data, allow_nan=False).encode("utf-8"), None)
    return dict(iter=ITERATIONS, **{k: b64encode(v).decode() for k, v in dict(salt=salt, iv=iv, ct=body).items()})


def render(data, secret=None):
    def embed(x):
        return json.dumps(x, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    page = (ROOT / "panel_plantilla.html").read_text(encoding="utf-8")
    image = b64encode((ROOT / "panel_fondo.jpg").read_bytes()).decode()
    return (page.replace("@@FONDO@@", image).replace("/*SECRET*/null", embed(secret))
            .replace("/*DATA*/null", embed(data)))


def write(path, page):
    """Reemplaza el archivo de una vez, para no dejar una página a medias."""
    path.parent.mkdir(exist_ok=True)
    draft = path.with_suffix(".tmp")
    draft.write_text(page, encoding="utf-8")
    replace(draft, path)


def update(limit=15, force=False):
    """Sincroniza con Garmin, en modo lectura, y regenera la copia privada."""
    import garmin_core
    import progress
    import training_history as history
    today = date.today()
    garmin_core.planned_workouts("today", 14)
    progress.daily_sync(force)
    # daily_sync solo trae valoraciones de carreras. Acá se completan los demás deportes
    with history.database() as db:
        activities = history.read(db, "activity", today - 14 * DAY, today)
        rated = history.read(db, "feedback", today - 14 * DAY, today)
    pending = [(k, a) for k, a in reversed(activities.items()) if "running" not in a["sport"]
               and (k not in rated or a["date"] >= str(today - DAY))]
    for key, a in pending[:limit]:
        garmin_core.activity_feedback(garmin_core.get_client(), key, a["date"])
    write_private(real())


def manual_update():
    """Actualización pedida desde la página. Varios toques seguidos comparten una sola consulta."""
    global _last_manual
    with _updating:
        if time.monotonic() - _last_manual < COOLDOWN and _last_manual:
            return
        update(force=True)
        _last_manual = time.monotonic()


class Handler(BaseHTTPRequestHandler):
    """Sirve la página, la semana para el widget y una sola acción. Nunca expone otros archivos."""

    def _allowed(self):
        # Rechazar nombres ajenos evita que otra web alcance el panel cambiando su DNS
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        return host in ("localhost", "127.0.0.1") or host.endswith(".ts.net")

    def _send(self, status, body=b"", kind="text/plain; charset=utf-8"):
        self.send_response(status)
        for key, value in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                           ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                           ("Referrer-Policy", "no-referrer")):
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._allowed():
            return self._send(403)
        name, kind = {"/": ("panel.html", "text/html"), "/semana.json": ("semana.json", "application/json")}.get(
            self.path.split("?")[0], (None, None))
        if not name:
            return self._send(404)
        path = ROOT / "data" / name
        if not path.exists():
            return self._send(503, "El panel todavía no se generó.".encode())
        self._send(200, path.read_bytes(), f"{kind}; charset=utf-8")

    def do_POST(self):
        # El encabezado propio impide que otra página dispare la acción
        if not self._allowed() or self.headers.get("X-Panel") != "1":
            return self._send(403)
        if self.path != "/actualizar":
            return self._send(404)
        try:
            manual_update()
        except Exception:  # noqa: BLE001 - sin red o sesión vencida: la página conserva lo anterior
            log.warning("no pude actualizar el panel", exc_info=True)
            return self._send(502)
        self._send(204)

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


def serve(port=PORT):
    """Escucha solo dentro de esta PC. El teléfono entra por una red privada como Tailscale."""
    global _server
    if _server is None:
        _server = Server(("127.0.0.1", port), Handler)
        threading.Thread(target=_server.serve_forever, name="panel-http", daemon=True).start()
    return _server


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--real", action="store_true", help="historial local, sin cifrar")
    mode.add_argument("--actualizar", action="store_true", help="sincroniza con Garmin y regenera la copia local")
    mode.add_argument("--servir", action="store_true", help=f"abre el panel en http://localhost:{PORT}")
    mode.add_argument("--cifrar", action="store_true", help="historial local cifrado con una frase")
    args = parser.parse_args()
    if args.servir:
        serve()
        print(f"http://localhost:{PORT}")
        threading.Event().wait()
    if args.actualizar:
        update()
        print("Panel actualizado")
        return
    if args.real:
        write_private(real())
        print(ROOT / "data/panel.html")
        return
    if args.cifrar:
        phrase = getpass("Frase: ")
        if phrase != getpass("Repetila: "):
            raise SystemExit("Las frases no coinciden.")
        try:
            secret = encrypt(real(), phrase)
        except ValueError as exc:
            raise SystemExit(str(exc))
        path, page = ROOT / "data/panel_cifrado.html", render(demo(), secret)
    else:
        path, page = ROOT / "docs/index.html", render(demo())
    write(path, page)
    print(path, len(page) // 1024, "KB")


if __name__ == "__main__":
    main()
