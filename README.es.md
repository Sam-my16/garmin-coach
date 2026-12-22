# Garmin Coach

[English](README.md) · **Español**

```mermaid
flowchart TD
    G([Garmin Connect]) --> D["Entrenamientos, sueño,<br/>HRV y plan"]
    T([Pregunta por Telegram]) --> C["Garmin Coach<br/>Evalúa carga y recuperación"]
    D --> C
    W["Pronóstico del tiempo<br/>y objetivos guardados"] -.-> C
    C --> A(["Sugerencias y gráficos<br/>por Telegram"])
    D --> P(["Panel local"])
    D -.-> M(["Cliente MCP"])

    classDef source fill:#e0e7ff,stroke:#6366f1,color:#1e1b4b
    classDef core fill:#115e59,stroke:#0f766e,color:#ffffff
    classDef output fill:#ccfbf1,stroke:#0d9488,color:#134e4a
    classDef optional fill:#fef3c7,stroke:#b45309,color:#78350f,stroke-dasharray:5 4
    class G,T source
    class C core
    class A,P output
    class W,M optional
```

Un entrenador personal de running basado en tus propios datos de Garmin Connect.
Hablale por Telegram, mirá tu entrenamiento en un panel visual o conectá los mismos
datos a cualquier cliente MCP. Corre en tu PC.

![Inicio del panel: descanso, kilómetros de la semana, última salida, próxima carrera y carga semanal](docs/img/panel-inicio.jpg)

<details>
<summary>Más capturas</summary>

**Salud**
![Salud: sueño, HRV nocturna, puntuación de sueño y FC en reposo](docs/img/panel-salud.jpg)

**Entrenamientos**
![Entrenamientos: lista de sesiones y detalle de la elegida](docs/img/panel-entrenamientos.jpg)

**Plan**
![Plan: camino a la próxima carrera, sesiones de la semana y kilómetros por semana](docs/img/panel-plan.jpg)

**Celular**

<img src="docs/img/panel-movil.jpg" alt="Inicio del panel en una pantalla angosta" width="260">

</details>

*Las capturas muestran un atleta ficticio. Para probar el ejemplo sin cuenta de Garmin,
cloná el repo y abrí `docs/index.html`.*

## Qué hace

- **Chat:** preguntale por tu sueño, HRV, entrenamientos, fatiga o plan. También manda gráficos.
- **Entrenamiento:** compara períodos, estima parciales de carrera y recuerda tus metas y lesiones.
- **Panel:** descanso, entrenamientos y plan en una página, en `http://localhost:8770` con el bot activo.
- **Servidor MCP:** ofrece tus datos de Garmin como herramientas para Claude Desktop y otros clientes.
- **Modelo a elección:** Gemini por defecto, cualquiera de [LiteLLM](https://github.com/BerriAI/litellm) o tu suscripción de Claude.

## Instalación rápida

Necesitás Python 3.11 y un token de bot de Telegram, que te da **@BotFather**. Los
comandos son para PowerShell en Windows.

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

Completá `.env` con tu cuenta de Garmin, la API key del modelo, el token de Telegram y
[tu ID de Telegram](https://t.me/userinfobot). Después iniciá sesión en Garmin una vez y
arrancá el bot:

```powershell
.venv\Scripts\python -m garmin_core --login
.venv\Scripts\python bot.py
```

Completá `TELEGRAM_ALLOWED_IDS`: si queda vacío, el bot le responde a cualquiera.

La [guía completa](docs/guia.md) explica el arranque automático, todos los comandos,
Claude Desktop, el uso con tu suscripción de Claude y el despliegue en la nube.

## Privacidad

Tu historial, la memoria y el token de Garmin se guardan en tu PC, fuera de Git. Los
datos necesarios para responder se envían al proveedor del modelo que elijas, y las
respuestas pasan por Telegram.

## Créditos

Usa [python-garminconnect](https://github.com/cyberjunky/python-garminconnect), de Ron
Klinkien. No está afiliado a Garmin: depende de una API no oficial que puede cambiar
sin aviso.

[Licencia MIT](LICENSE)
