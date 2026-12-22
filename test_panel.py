"""Pruebas del panel con datos sintéticos."""
import json
import threading
import unittest
from base64 import b64decode
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import panel
import training_history as history


class PanelTests(unittest.TestCase):
    def test_demo_is_labelled_and_deterministic(self):
        self.assertEqual(panel.demo(), panel.demo())
        self.assertTrue(panel.demo()["demo"])

    def test_page_is_self_contained_and_escapes_data(self):
        data = dict(panel.demo(), plan=[dict(d="2026-12-21", title="</script><b>", min=1, sport="running", steps=[])])
        page = panel.render(data)
        self.assertNotIn("</script><b>", page)
        self.assertNotIn("@@FONDO@@", page)
        self.assertNotIn("/*DATA*/null", page)
        self.assertNotIn("/*SECRET*/null", page)
        self.assertIn("default-src 'none'", page)

    def test_encryption_round_trip_hides_content(self):
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.hashes import SHA256
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        with patch.object(panel, "ITERATIONS", 1000):
            box = panel.encrypt({"nota": "privada"}, "frase ficticia de prueba")

        def opened(phrase):
            key = PBKDF2HMAC(SHA256(), 32, b64decode(box["salt"]), box["iter"]).derive(phrase.encode())
            return json.loads(AESGCM(key).decrypt(b64decode(box["iv"]), b64decode(box["ct"]), None))
        self.assertEqual(opened("frase ficticia de prueba"), {"nota": "privada"})
        with self.assertRaises(InvalidTag):
            opened("otra frase ficticia")
        self.assertNotIn("privada", json.dumps(box))
        with self.assertRaises(ValueError):
            panel.encrypt({}, "corta")

    def test_week_keeps_only_this_week_and_minimal_fields(self):
        acts = [dict(d="2026-12-21", sport="running", km=10.0, s=3400, feel="bien", note="privado", hr=150),
                dict(d="2026-12-20", sport="running", km=12.0, s=4000, feel=None, note=None, hr=150)]
        plan = [dict(d="2026-12-20", title="Fondo", km=12, min=None, act=1),
                dict(d="2026-12-23", title="Media", km=None, min=56, act=None),
                dict(d="2026-12-21", title="Pasadas", km=None, min=None, act=0)]
        got = panel.week(dict(today="2026-12-23", updated=None, acts=acts, plan=plan))
        self.assertEqual([s["title"] for s in got["sessions"]], ["Pasadas", "Media"])
        self.assertEqual(got["sessions"][0], dict(d="2026-12-21", title="Pasadas", done=True, km=10.0, min=57))
        self.assertEqual(got["run"], {"2026-12-21": 10.0})
        self.assertNotIn("privado", json.dumps(got))

    def test_server_exposes_only_the_page_and_guards_the_action(self):
        import http.client
        calls = []
        with TemporaryDirectory() as folder, patch.object(panel, "ROOT", Path(folder)), \
                patch.object(panel, "_last_manual", 0.0), \
                patch.object(panel, "update", lambda force: calls.append(force)):
            (Path(folder) / "data").mkdir()
            (Path(folder) / "data/panel.html").write_text("hola", encoding="utf-8")
            server = panel.Server(("127.0.0.1", 0), panel.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()

            def ask(method, path, **headers):
                link = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                link.request(method, path, headers={k.replace("_", "-"): v for k, v in headers.items()})
                answer = link.getresponse()
                result = answer.status, answer.read()
                link.close()
                return result
            try:
                self.assertEqual(ask("GET", "/"), (200, b"hola"))
                self.assertEqual(ask("GET", "/", Host="pc.red.ts.net")[0], 200)
                self.assertEqual(ask("GET", "/", Host="ajena.example")[0], 403)
                self.assertEqual(ask("GET", "/semana.json")[0], 503)
                self.assertEqual(ask("GET", "/data/panel.html")[0], 404)
                self.assertEqual(ask("GET", "/../.env")[0], 404)
                self.assertEqual(ask("POST", "/actualizar")[0], 403)
                self.assertEqual(calls, [])
                self.assertEqual(ask("POST", "/actualizar", X_Panel="1")[0], 204)
                self.assertEqual(ask("POST", "/actualizar", X_Panel="1")[0], 204)
                self.assertEqual(calls, [True])  # el segundo toque no repite la consulta
            finally:
                server.shutdown()
                server.server_close()

    def test_real_reads_history_without_identifiers(self):
        run = dict(date="2026-12-20", sport="running", workout_id=55555, km=10, seconds=3600, pace=360,
                   hr=13, gain=None, load=None)
        laps = [dict(distance_m=1000, pace_s_per_km=360.4), dict(distance_m=0, pace_s_per_km=None)]
        with TemporaryDirectory() as folder, patch.object(panel, "goal", return_value=None), \
                patch.dict("os.environ", TRAINING_DB=str(Path(folder) / "t.sqlite3")):
            with history.database() as db:
                history.write(db, "activity", [("987654321", "2026-12-20", run)])
                history.write(db, "feedback", [("987654321", "2026-12-20", dict(rpe=4, feel="bien", note="Buen cierre"))])
                history.write(db, "plan", [(k, d, dict(date=d, title=t, sport="running", steps=[])) for k, d, t in
                                           (("55555", "2026-12-19", "Movida"), ("66666", "2026-12-20", "Otra"))])
                history.write(db, "laps", [("987654321", "2026-12-20", laps)])
            data = panel.real(date(2026, 12, 21))
        self.assertEqual(data["acts"][0]["laps"], [[1.0, 360, None]])
        self.assertIsNone(data["acts"][0]["hr"])
        self.assertEqual(data["acts"][0]["note"], "Buen cierre")
        # El vínculo de Garmin manda sobre la fecha y una actividad no completa dos sesiones
        self.assertEqual([(p["title"], p["act"]) for p in data["plan"]], [("Movida", 0), ("Otra", None)])
        self.assertIsNone(data["state"])
        self.assertNotIn("987654321", json.dumps(data))
        self.assertNotIn("55555", json.dumps(data))


if __name__ == "__main__":
    unittest.main()
