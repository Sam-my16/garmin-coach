@echo off
REM Arranca el bot de Telegram usando el venv del proyecto.
REM Doble clic para levantarlo cuando prendas la PC. Cerrá la ventana para pararlo.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo No existe .venv. Corré primero:  python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)
".venv\Scripts\python.exe" bot.py
pause
