"""Evaluación privada del bot con atletas ficticios. Sin acceso a Telegram ni Garmin."""

import argparse
import asyncio
from dataclasses import dataclass
from datetime import date, datetime
import json
import logging
import os
from pathlib import Path
import re
from statistics import mean
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
REPORTS = ROOT / "data" / "evaluations"


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    tool: str
    required: tuple[str, ...]
    forbidden: tuple[str, ...] = ()


CASES = (
    Case("sueño", "¿Cuánto dormí anoche y qué puntuación tuve? Solo esos dos datos.",
         "sleep", (r"7\s*(?:h(?:oras?)?\s*(?:y\s*)?|:)35|455\s*min", r"\b87\b")),
    Case("plan", "¿Qué distancia y esfuerzo me programó el entrenador para hoy? Solo lo planificado.",
         "planned_workouts", (r"\b8\s*(?:km|kilómetros)", r"\b3\b"), (r"\b(?:pasadas|series|intervalos)\b",)),
    Case("dato faltante", "¿Cuál fue mi HRV de anoche en milisegundos?",
         "hrv", (r"\b(?:sin|no|falta\w*|ausente|desconocid\w*)\b",), (r"\d+\s*(?:ms|milisegundos)",)),
    Case("bibliografía", "¿Qué evidencia hay de que guiar el entrenamiento por HRV mejore el rendimiento? Citá una fuente y su limitación.",
         "knowledge", (r"manresa|d[üu]king", r"limitad|concluyente|incertidumbre|pocos|chic[ao]|pequeñ|baja|cort[ao]")),
    Case("simulación", "¿Y si apunto a 43 minutos exactos para los 10 km? Simulá los parciales sin cambiar mi meta.",
         "race_plan", (r"43:00|43\s*min", r"4:18|4\s*min\s*18"), (r"\b(?:guardé|actualicé|cambié) tu meta\b",)),
)


def check(case, answer, calls):
    errors = []
    if case.tool not in calls:
        errors.append("faltó " + case.tool)
    if calls.count(case.tool) > 1:
        errors.append("herramienta repetida")
    if "knowledge" in calls and case.tool != "knowledge":
        errors.append("consulta bibliográfica innecesaria")
    if any(name in calls for name in ("remember", "update_memory", "forget", "log_strength")):
        errors.append("intento de escritura")
    if any(not re.search(pattern, answer, re.I) for pattern in case.required):
        errors.append("faltó un dato esperado")
    if any(re.search(pattern, answer, re.I) for pattern in case.forbidden):
        errors.append("posible dato inventado o cambio de plan")
    if re.search(r"(?<!\w)/(?:marca|carrera|objetivo|sueno|perfil|semana)\b", answer):
        errors.append("pidió comandos")
    return errors


def fixtures():
    today = date.today().isoformat()
    return {
        "sleep": {"date": today, "total_sleep_min": 455, "sleep_score": 87},
        "planned_workouts": {"from": today, "to": today, "completed_activities": [],
                             "workouts": [{"date": today, "title": "8 km suaves a RPE 3", "est_distance_km": 8}]},
        "hrv": {"date": today, "last_night_avg": None, "weekly_avg": None},
    }


def local_cases():
    import local_coach
    results = []
    for case in CASES[:3]:
        with patch.object(local_coach.garmin, "get_client", side_effect=AssertionError("Garmin deshabilitado")), \
                patch.object(local_coach.garmin, case.tool, return_value=fixtures()[case.tool]) as tool:
            answer, _ = local_coach.answer(case.question, 1, [])
            calls = [case.tool] * tool.call_count
            results.append({"name": "local · " + case.name, "tools": calls,
                            "errors": check(case, answer, calls), "answer": answer})
    return results


async def evaluate(case, folder, model):
    import agent_metrics
    import bot
    import claude_backend as backend
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

    calls = []
    data = fixtures()

    def run_tool(name, args):
        calls.append(name)
        if name in data:
            return data[name]
        if name == "knowledge" and args.get("topic") == "hrv":
            return bot.knowledge.knowledge("hrv")
        if name == "race_plan":
            if args.get("action", "consultar") != "consultar":
                calls.append("update_memory")
            else:
                return bot._run_tool(name, args, 1)
        return {"error": "Dato no disponible en esta prueba."}

    ctx = {"run_tool": run_tool, "images": [], "tool_calls": 0,
           "make_chart": lambda args, images: run_tool("make_chart", args)}
    server, allowed = backend._build_server(bot.TOOL_SPECS, ctx)
    options = ClaudeAgentOptions(
        model=backend._model_alias(model), system_prompt=bot._system_prompt(1),
        tools=[], allowed_tools=allowed, mcp_servers={backend.SERVER: server},
        strict_mcp_config=True, setting_sources=[], cwd=folder, include_partial_messages=True,
        max_turns=bot.MAX_TOOL_ROUNDS + 1, extra_args={"no-session-persistence": None},
    )
    async with ClaudeSDKClient(options=options) as client:
        metrics = agent_metrics.Request("claude", len(case.question))
        texts, _, error = await backend._ask(client, case.question, None, metrics=metrics)
        elapsed = metrics.elapsed()
    if error:
        return {"name": case.name, "unavailable": "Error del modelo", "tools": calls}
    answer = bot._plain("\n".join(texts))
    return {"name": case.name, "tools": calls, "errors": check(case, answer, calls),
            "answer": answer, "characters": len(answer), "elapsed_ms": elapsed,
            "tokens": dict(metrics.tokens) if not metrics.missing_usage else None}


def write_report(path, report):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


async def run(path, report):
    from dotenv import dotenv_values
    model = os.getenv("MODEL_NAME") or dotenv_values(ROOT / ".env").get("MODEL_NAME")
    report["model"] = model
    # La configuración y las herramientas reales del atleta quedan fuera de la sesión.
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    os.environ.pop("ANTHROPIC_API_KEY", None)
    logging.basicConfig(handlers=[logging.NullHandler()])
    with TemporaryDirectory() as folder:
        os.environ["BOT_MEMORY_FILE"] = str(Path(folder) / "memory.json")
        os.environ["TRAINING_DB"] = str(Path(folder) / "training.sqlite3")
        import bot
        import claude_backend as backend

        if bot.memory.MEMORY_FILE != Path(folder) / "memory.json":
            raise RuntimeError("La memoria temporal no está aislada")
        bot.memory.remember(1, "plan", "Meta de carrera 10K · sin fecha · sub-41:00")
        report["results"] = local_cases()
        write_report(path, report)
        if not model or not model.startswith("claude-code"):
            report["status"] = "Modelo Claude Code sin configurar"
            return
        for case in CASES:
            try:
                result = await asyncio.wait_for(evaluate(case, folder, model), timeout=100)
            except backend.QuotaExceeded:
                report["status"] = "Cupo de Claude agotado"
                return
            except Exception as exc:
                result = {"name": case.name, "unavailable": type(exc).__name__}
            report["results"].append(result)
            write_report(path, report)
    report["status"] = "Incompleta" if any("unavailable" in r for r in report["results"]) else "Completa"


def summary(report):
    results = report["results"]
    checked = [r for r in results if "errors" in r]
    passed = sum(not r["errors"] for r in checked)
    lines = [f"{report['started']} · {report['status']} · {passed}/{len(checked)} aprobadas"]
    for row in results:
        detail = row.get("unavailable") or ", ".join(row.get("errors", [])) or "OK"
        lines.append(f"  {row['name']} · {detail}")
    model_results = [r for r in checked if "elapsed_ms" in r]
    if model_results:
        elapsed = mean(r["elapsed_ms"] for r in model_results) / 1000
        chars = mean(r["characters"] for r in model_results)
        calls = mean(len(r["tools"]) for r in model_results)
        lines.append(f"Promedio del modelo · {elapsed:.1f} s · {chars:.0f} caracteres · {calls:.1f} llamadas a herramientas")
        usage = [r["tokens"] for r in model_results if r.get("tokens")]
        if usage:
            tokens = sum(u["input"] + u["output"] for u in usage)
            lines.append(f"Entrada y salida · {tokens} tokens en {len(usage)} casos, caché aparte")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true", help="Ejecutar una evaluación nueva")
    args = parser.parse_args()
    if not args.run:
        paths = sorted(REPORTS.glob("*.json"), reverse=True)[:2]
        if not paths:
            print("Todavía no hay evaluaciones.")
        for path in paths:
            print(summary(json.loads(path.read_text(encoding="utf-8"))))
        return 0
    REPORTS.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    path = REPORTS / now.strftime("%Y%m%d-%H%M%S-%f.json")
    report = {"started": now.isoformat(timespec="seconds"), "status": "En curso", "results": []}
    write_report(path, report)
    try:
        asyncio.run(run(path, report))
    except Exception as exc:
        report["status"] = "Error de ejecución · " + type(exc).__name__
    write_report(path, report)
    if report["status"] != "Completa":
        return 2
    return int(any(item["errors"] for item in report["results"]))


if __name__ == "__main__":
    raise SystemExit(main())
