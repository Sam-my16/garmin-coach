# Registra una tarea programada que arranca el bot de Telegram (oculto, sin ventana)
# cada vez que iniciás sesión en Windows. Correr una vez:
#   powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1
# Para quitarla:
#   Unregister-ScheduledTask -TaskName GarminBot -Confirm:$false
# Los logs quedan en bot.log, en esta carpeta.

$ErrorActionPreference = 'Stop'
$dir = $PSScriptRoot
$pythonw = Join-Path $dir '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $pythonw)) { throw "No existe $pythonw. Creá primero el .venv (ver README.es.md)." }

$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument '-u bot.py' -WorkingDirectory $dir
$loginTrigger = New-ScheduledTaskTrigger -AtLogOn -User $user
# IgnoreNew evita duplicados. El disparador sigue vigente aunque se agoten
# los reintentos de Windows o el proceso termine con código de salida cero.
$recoveryTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 2)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable `
    -Priority 4  # normal; el default (7) es 'debajo de lo normal' y el bot se traba si otra cosa usa la CPU
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName 'GarminBot' -Action $action -Trigger @($loginTrigger, $recoveryTrigger) `
    -Settings $settings -Principal $principal -Force `
    -Description 'Bot de Telegram con datos de Garmin. Inicio de sesion y recuperacion cada 2 minutos.' | Out-Null

Write-Host "Tarea 'GarminBot' registrada. Arranca sola al iniciar sesion."
Write-Host "Para arrancarla ahora: Start-ScheduledTask -TaskName GarminBot"
