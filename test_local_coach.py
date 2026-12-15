import os
import unittest
from datetime import date, timedelta
from unittest.mock import AsyncMock, Mock, patch

from claude_agent_sdk import RateLimitEvent, RateLimitInfo, ResultMessage

with patch.dict(os.environ, LITELLM_LOCAL_MODEL_COST_MAP="True"):
    import bot

import claude_backend as backend
import local_coach


class FakeClient:
    def __init__(self, *events):
        self.events = events
        self.query = AsyncMock()

    async def receive_response(self):
        for event in self.events:
            yield event


def result(text, error=False):
    return Mock(spec=ResultMessage, is_error=error, session_id="test", subtype="success", result=text)


class QuotaTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for setting in (patch.object(bot.agent_metrics.Request, "save"),
                        patch.object(backend, "_retry_at", 0),
                        patch.object(bot, "USE_CLAUDE_ACCOUNT", True),
                        patch.object(bot.memory, "system_prompt_section", return_value="")):
            setting.start()
            self.addCleanup(setting.stop)

    async def test_rejection_then_resume(self):
        event = RateLimitEvent(RateLimitInfo(status="rejected", resets_at=1200), "id", "test")
        with patch.object(backend.time, "time", return_value=1000) as clock:
            with self.assertRaises(backend.QuotaExceeded):
                await backend._ask(FakeClient(event, result("quota", True)), "hola", None)
            data = {}
            with patch.object(backend, "_get_chat") as get_chat, patch.object(
                local_coach.garmin, "sleep", return_value={"total_sleep_min": 455}
            ) as sleep:
                reply = await bot._generate(data, "¿Cómo dormí anoche?", 1, [])
                self.assertIn("7 h 35 min", reply)
                await bot._generate(data, "¿Y ayer?", 1, [])
                sleep.assert_called_with(str(date.today() - timedelta(days=1)))
                get_chat.assert_not_called()
                clock.return_value = 1200
                get_chat.return_value = Mock(ask=AsyncMock(return_value=(["respuesta normal"], "s", None))), True
                self.assertEqual(await bot._generate(data, "hola", 1, []), "respuesta normal")
                self.assertNotIn("local_topic", data)

    async def test_text_limit_without_reset(self):
        message = "You've hit your 5-hour limit · resets 11:20am (America/Argentina/Buenos_Aires)"
        with patch.object(backend.time, "time", return_value=1000):
            with self.assertRaises(backend.QuotaExceeded):
                await backend._ask(FakeClient(result(message, True)), "hola", None)
            self.assertEqual(backend._retry_at, 1300)

    async def test_warning_and_other_errors_are_not_quota(self):
        event = RateLimitEvent(RateLimitInfo(status="allowed_warning"), "id", "test")
        texts, _, error = await backend._ask(FakeClient(event, result("ok")), "hola", None)
        self.assertEqual(texts, ["ok"])
        self.assertIsNone(error)
        with patch.object(backend, "reply", side_effect=RuntimeError("authentication_failed")):
            with self.assertRaisesRegex(RuntimeError, "authentication_failed"):
                await bot._generate({}, "¿Cómo dormí?", 1, [])
        self.assertFalse(backend.quota_paused())

    async def test_no_write_replay(self):
        async def interrupted(**kwargs):
            kwargs["run_tool"]("remember", {})
            raise backend.QuotaExceeded()

        with patch.object(backend, "reply", interrupted), patch.object(bot, "_run_tool", return_value={"ok": True}) as tool:
            reply = await bot._generate({}, "Guardá mi meta", 1, [])
            tool.assert_called_once()
            self.assertIn("Memoria actualizada", reply)

    async def test_telegram_entry_and_graph(self):
        update = Mock(effective_user=Mock(id=7), message=Mock(text="¿Cómo progresé las últimas seis semanas?"))
        context = Mock(bot=AsyncMock(), chat_data={})
        with patch.object(bot, "ALLOWED_IDS", {7}), patch.object(backend, "_retry_at", float("inf")), patch.object(
            local_coach.progress, "render", return_value=("Progreso", [b"imagen"])
        ) as render:
            await bot.on_text(update, context)
            render.assert_called_once_with(6)
            context.bot.send_photo.assert_awaited_once()
            self.assertIn("Modo local", context.bot.send_message.await_args.kwargs["text"])


class LocalTest(unittest.TestCase):
    def test_questions(self):
        for text, topic in [
            ("¿Qué me toca mañana?", "plan"), ("¿Cómo vengo de fatiga?", "fatigue"),
            ("¿Cuánto corrí esta semana?", "week"), ("¿Cómo está mi HRV?", "hrv"),
            ("Mostrame mi perfil", "profile"), ("Analizá mi última salida", "activities"),
            ("¿Cómo estuvo mi sueño?", "sleep"), ("¿Cómo voy para el sub 40?", "race"),
            ("Evaluá mi semana pasada, carga y recuperación", "week"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(local_coach._topic(local_coach._normalize(text), None), topic)

    def test_simulation_only(self):
        with patch.object(local_coach.races, "race_plan", return_value={"report": "ok"}) as race:
            local_coach.answer("Parciales para 10 km en 43 minutos", 7, [])
            race.assert_called_once_with(7, distance="10K", time="43:00")
            local_coach.answer("Guardá esta meta de carrera", 7, [])
            race.assert_called_once()

    def test_existing_goal_keeps_month(self):
        goals = {"10K": ("2027-03", "sub-40:00")}
        with patch.object(local_coach.races, "_saved", return_value=(goals, [])):
            text, topic = local_coach.answer("¿Cómo voy para el sub-40?", 7, [])
            self.assertIn("2027-03", text)
            simulation, _ = local_coach.answer("¿Y si apunto a 43?", 7, [], topic)
            self.assertIn("Meta · 43:00", simulation)
