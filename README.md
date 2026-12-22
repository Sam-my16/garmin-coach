# Garmin Coach

**English** · [Español](README.es.md)

```mermaid
flowchart TD
    G([Garmin Connect]) --> D["Workouts, sleep, HRV<br/>and training plan"]
    T([Question on Telegram]) --> C["Garmin Coach<br/>Assess load and recovery"]
    D --> C
    W["Weather forecast<br/>and saved goals"] -.-> C
    C --> A(["Advice and charts<br/>on Telegram"])
    D --> P(["Local dashboard"])
    D -.-> M(["MCP client"])

    classDef source fill:#e0e7ff,stroke:#6366f1,color:#1e1b4b
    classDef core fill:#115e59,stroke:#0f766e,color:#ffffff
    classDef output fill:#ccfbf1,stroke:#0d9488,color:#134e4a
    classDef optional fill:#fef3c7,stroke:#b45309,color:#78350f,stroke-dasharray:5 4
    class G,T source
    class C core
    class A,P output
    class W,M optional
```

A personal running coach built on your own Garmin Connect data. Chat with it on
Telegram, see your training on a visual dashboard, or plug the same data into any
MCP client. It runs on your PC. The bot and the dashboard speak Spanish.

![Dashboard home: sleep, weekly distance, last run, next race and training load](docs/img/panel-inicio.jpg)

<details>
<summary>More screenshots</summary>

**Health**
![Health: sleep, overnight HRV, sleep score and resting heart rate](docs/img/panel-salud.jpg)

**Workouts**
![Workouts: session list and details for the selected run](docs/img/panel-entrenamientos.jpg)

**Plan**
![Plan: road to the next race, this week's sessions and weekly distance](docs/img/panel-plan.jpg)

**Mobile**

<img src="docs/img/panel-movil.jpg" alt="Dashboard home on a narrow screen" width="260">

</details>

*Screenshots show a fictional athlete. To try the demo without a Garmin account,
clone the repo and open `docs/index.html`.*

## What it does

- **Chat:** ask about sleep, HRV, workouts, fatigue or your plan, and get charts back.
- **Coaching:** compares training periods, estimates race splits and remembers your goals and injuries.
- **Dashboard:** rest, workouts and plan on one page, at `http://localhost:8770` while the bot runs.
- **MCP server:** exposes your Garmin data as tools for Claude Desktop and other clients.
- **Your choice of model:** Gemini by default, any [LiteLLM](https://github.com/BerriAI/litellm) model, or your Claude subscription.

## Quick start

You need Python 3.11 and a Telegram bot token from **@BotFather**. Commands are for
Windows PowerShell.

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

Fill in `.env` with your Garmin login, model API key, Telegram token and
[Telegram user ID](https://t.me/userinfobot). Then log in to Garmin once and start the bot:

```powershell
.venv\Scripts\python -m garmin_core --login
.venv\Scripts\python bot.py
```

Set `TELEGRAM_ALLOWED_IDS`: if it is empty, the bot answers anyone.

The [full guide](docs/guia.md) (in Spanish) covers autostart, all commands, Claude
Desktop, using a Claude subscription and cloud deployment.

## Privacy

Your history, memory and Garmin token are stored locally and ignored by Git. The data
needed to answer a question is sent to the model provider you choose, and replies
go through Telegram.

## Credits

Uses [python-garminconnect](https://github.com/cyberjunky/python-garminconnect) by Ron
Klinkien. Not affiliated with Garmin: it relies on an unofficial API that may change
without notice.

[MIT License](LICENSE)
