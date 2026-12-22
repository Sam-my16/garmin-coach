# Garmin Coach · Guía para los días de prueba

Estado revisado el 15 de diciembre de 2026. Esta guía describe la instalación
actual en Windows. Para instalar desde cero, seguí el [README](README.es.md).

## Cómo usarlo

Iniciá sesión en Windows y escribile al bot en Telegram. Podés cerrar Codex y
bloquear la pantalla. La PC debe seguir despierta y conectada a Internet.
Si la apagás, la suspendés o cerrás sesión, el bot deja de responder hasta que
vuelva a estar disponible. El despliegue en la nube queda pendiente.

El bot sincroniza en segundo plano las actividades, el plan y los datos de
recuperación. Los análisis se piden por chat. La instalación actual tiene
desactivado el envío semanal del domingo.

| Probá escribirle | Qué conviene comprobar |
| --- | --- |
| «¿Cómo dormí anoche?» y después «¿Y ayer?» | Compará las fechas, la duración y la puntuación con Garmin. |
| «¿Qué me toca mañana?» | Verificá el día, la distancia y los pasos contra el plan del entrenador. |
| «Analizá mi última salida» | Mirá si tomó la sesión correcta y usó el esfuerzo y la sensación que ya cargaste. Si faltan datos, debería decirlo. |
| «¿Cómo vengo de fatiga?» | Revisá qué cambió en siete días y qué evidencia hay de una tendencia. Los umbrales son orientativos. |
| «Compará mis últimas cuatro semanas con las anteriores y graficá los kilómetros» | Revisá fechas, kilómetros y cantidad de pares comparables. |
| «¿Cuál es mi ritmo habitual a 150–159 lpm?» | El perfil toma los 90 días completos anteriores y exige una muestra mínima. |
| «¿Cómo voy para mi carrera?» y después «¿Y si apunto a otro tiempo?» | Una simulación debe conservar la meta. Para estimar el nivel actual usa marcas confirmadas de hasta 90 días de antigüedad. |

Para conservar el contexto, seguí en el mismo chat. «Arranquemos de cero»
reinicia el hilo y conserva los recuerdos guardados.

## Panel visual

Abrí `data/panel.html` con doble clic. El bot lo regenera cada tres horas mientras
está activo. Para actualizarlo en el momento, ejecutá este comando.

```powershell
.\.venv\Scripts\python.exe panel.py --actualizar
```

La página lee un archivo local, no consulta Garmin al abrirse. Si la PC estuvo
apagada, se actualiza cuando vuelve a arrancar el bot. El esfuerzo, la sensación y
el comentario de cada sesión se toman de lo que cargues en Garmin.

### Botón de actualizar y teléfono

Con el bot activo, el panel también está en `http://localhost:8770`. Ahí aparece el
botón con una flecha circular, que consulta Garmin en el momento. Varios toques dentro de un
minuto comparten una consulta. El archivo abierto con doble clic no tiene el botón.

El servidor escucha solo dentro de la PC. Para entrar desde el teléfono, instalá
[Tailscale](https://tailscale.com/download) en ambos con la misma cuenta y ejecutá una
vez este comando. La dirección `https://….ts.net` que muestra es la del teléfono.

```powershell
tailscale serve --bg 8770
```

No uses `tailscale funnel`: dejaría el panel público, sin contraseña. La PC tiene que
estar prendida y despierta.

### Widget del iPhone

Muestra las sesiones de la semana. Lee `/semana.json` de esta PC por Tailscale, así
que necesita la PC prendida, el bot activo y Tailscale conectado en el teléfono.

Hay dos versiones, ambas fuera de Git. `data/widget-scriptable/Semana.js` funciona con
la app gratuita Scriptable y no necesita Claude. `data/widget-semana` funciona dentro
de la app de Claude.

## Si se agota el cupo de Claude

El bot avisa que entró en modo local. Python puede resolver consultas habituales
de lectura, como «¿qué me toca mañana?» o «mostrame mi progreso». La interpretación
abierta y los cambios por conversación requieren Claude. Al recibir otra pregunta
después de la renovación, el bot vuelve a intentarlo. Si desconoce la hora de
renovación, espera cinco minutos antes de volver a probar.

## Si vence el inicio de sesión de Claude

El bot lo avisa y responde en modo local. Strava tampoco está disponible hasta
renovarlo. En PowerShell, ejecutá `claude auth login` y después reiniciá la tarea
`GarminBot` con los comandos de la sección siguiente.

## Si el bot tarda o no responde

1. Comprobá que la PC esté despierta, con sesión iniciada e Internet.
2. Si se cerró el proceso, esperá el próximo control de Windows, cada dos minutos,
   más el tiempo de inicio. Si falla el servicio dentro del proceso, el bot vuelve
   a intentarlo después de 30 segundos.
3. Abrí PowerShell en la carpeta del proyecto y revisá las tareas y el final del log.

```powershell
Get-ScheduledTask -TaskName GarminBot,GarminCoachEvaluaciones | Select-Object TaskName,State
Get-Content .\bot.log -Tail 20
```

`GarminBot` debería figurar como `Running`. Buscá `Application started` después
del último arranque. `GarminCoachEvaluaciones` suele figurar como `Ready` entre
ejecuciones. Si el proceso sigue activo pero dejó de responder, el control de
Windows puede no detectarlo. Podés reiniciarlo con estos comandos.

```powershell
Stop-ScheduledTask -TaskName GarminBot
Start-ScheduledTask -TaskName GarminBot
```

La tarea de arranque se instala con [install_autostart.ps1](install_autostart.ps1).
El bloqueo de Windows evita duplicar el bot. La tarea de evaluaciones se configuró
por separado en esta PC y habría que recrearla al migrar.

## Revisión privada al terminar la prueba

Desde PowerShell, en la carpeta del proyecto, podés consultar ambos informes.

```powershell
.\.venv\Scripts\python.exe -m agent_metrics --days 7
.\.venv\Scripts\python.exe evaluate_coach.py
```

El primer comando resume las consultas que pasaron por el agente. Mirá la
proporción de respuestas completas, el tiempo hasta el primer texto, la duración
total de generación, los caracteres, los tokens informados y las herramientas
más usadas. Los tiempos miden la generación en la PC. La entrega de Telegram
puede agregar demora. Los atajos que llaman directamente a Python quedan fuera
del registro. Los tokens de caché figuran por separado.

El segundo comando muestra las dos últimas evaluaciones disponibles. Cada lunes
a las 10, hora local, Windows ejecuta tres casos locales y cinco consultas a
Claude con datos ficticios. Si la PC estaba apagada, la tarea se ejecuta cuando
vuelve a estar disponible. Las consultas al modelo consumen cupo. La primera
evaluación aprobó 8 de 8 casos. Estos controles revisan respuestas y herramientas
esperadas en escenarios concretos. Una evaluación incompleta puede indicar falta
de cupo o conectividad.

El historial está en `data/training.sqlite3`, las métricas en
`data/agent_metrics.sqlite3` y las evaluaciones en `data/evaluations/`.
Estos datos, la memoria, el registro de fuerza y los logs son privados y quedan
fuera de Git. Si compartís un error, copiá únicamente el fragmento necesario y
quitá credenciales, identificadores y datos personales.

## Qué anotar para la próxima revisión

Guardá en una nota privada los ejemplos que valga la pena corregir. Para cada
uno alcanza con fecha y hora, pregunta, respuesta esperada, qué pasó y si
apareció el aviso de modo local. Si hubo una demora, anotá cuánto tardó en
aparecer el primer texto y cuánto en terminar.

| Señal observada | Posible mejora |
| --- | --- |
| Una respuesta equivocada se repite | Convertir el ejemplo en una prueba con datos ficticios antes de ajustar las instrucciones. |
| Demoras frecuentes o varias llamadas para el mismo dato | Revisar herramientas repetidas y tiempos de inicio de Claude. |
| El modo local no reconoce una pregunta habitual | Sumar esa formulación y probarla junto con una repregunta. |
| El proceso figura activo pero Telegram no responde | Agregar un control de conexión y recuperación ante bloqueos. |
| Necesidad de recuperar el historial tras una falla de disco | Automatizar copias privadas y verificar una restauración en una carpeta aislada. |
| Se necesita acceso con la PC apagada | Retomar el alojamiento remoto y la migración del historial. |
