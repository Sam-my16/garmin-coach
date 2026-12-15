import os
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import agent_metrics
import claude_backend
from claude_agent_sdk import ResultMessage, StreamEvent

with patch.dict(os.environ, LITELLM_LOCAL_MODEL_COST_MAP="True"):
    import bot


class AgentMetricsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = patch.object(agent_metrics, "DB", Path(folder.name) / "metrics.sqlite3")
        path.start()
        self.addCleanup(path.stop)

    async def test_claude_usage_and_first_text(self):
        async def events():
            yield Mock(spec=StreamEvent, parent_tool_use_id=None,
                       event={"delta": {"type": "text_delta", "text": "privado"}})
            yield Mock(spec=ResultMessage, session_id="session", is_error=False, result="privado",
                       usage={"input_tokens": 30, "output_tokens": 8, "cache_read_input_tokens": 55})

        client = Mock(query=AsyncMock(), receive_response=events)
        request = agent_metrics.Request("claude", 7)
        await claude_backend._ask(client, "mensaje", None, metrics=request)
        self.assertIsNotNone(request.first_text_ms)
        request.save(request.elapsed(), 7, 0)
        report = agent_metrics.summary()
        self.assertIn("38 tokens", report)
        self.assertIn("55 tokens", report)
        for word in (b"privado", b"mensaje", b"session"):
            self.assertNotIn(word, agent_metrics.DB.read_bytes())

    async def test_litellm_rounds_and_tool(self):
        tool = Mock(function=Mock(arguments="{}"), id="one")
        tool.function.name = "hrv"
        def response(calls):
            return Mock(usage={"prompt_tokens": 10, "completion_tokens": 3},
                        choices=[Mock(message=Mock(tool_calls=calls, content="texto"))])
        with patch.object(bot, "USE_CLAUDE_ACCOUNT", False), patch.object(bot, "_system_prompt", return_value=""), \
                patch.object(bot, "_run_tool", return_value={}), \
                patch.object(bot, "completion", side_effect=[response([tool]), response([])]):
            await bot._generate({}, "hola", 1, [])
        report = agent_metrics.summary()
        self.assertIn("26 tokens", report)
        self.assertIn("hrv · 1", report)
        self.assertIn("Caracteres de salida · promedio 5.0", report)

    async def test_missing_usage_and_failures(self):
        request = agent_metrics.Request("claude", 15)
        request.status = "error"
        request.usage(None)
        request.save(100, None, 0)
        with closing(sqlite3.connect(agent_metrics.DB)) as db:
            self.assertEqual(db.execute("SELECT status,input_tokens FROM requests").fetchone(), ("error", None))
        self.assertIn("sin informar", agent_metrics.summary())
