# Panel del atleta

**Para qué.** Ver de un vistazo el estado, el descanso, los entrenamientos y el plan que hoy se consultan al bot por Telegram. Lo prioritario es el diseño visual.

**Referencia.** Video aportado por el usuario: paisaje alpino, tarjetas de vidrio, menú lateral de íconos, titular que resume cada sección y animaciones al entrar. Se toma el estilo, no el nombre, los textos ni la foto. El fondo es una foto del Fitz Roy aportada por el usuario, guardada sin metadatos.

## Alcance

Inicio, Salud, Entrenamientos y Plan, en español, con km y min/km, para escritorio y celular.
Fuera por ahora: zancada, nutrición, grafo de notas, chat y estilos alternativos.
No debe mostrar un puntaje único inventado ni publicar datos personales legibles.

## Enfoques

| Enfoque | A favor | En contra |
|---|---|---|
| **Una sola plantilla HTML con datos incrustados (elegido)** | Abre con doble clic, sirve en GitHub Pages y sigue el patrón de los paneles actuales | Hay que regenerarla para actualizar |
| Servidor local con datos en vivo | Siempre actualizado | No funciona en GitHub Pages |
| Aplicación con framework | Cómoda si crece mucho | Agrega compilación y dependencias sin necesidad actual |

## Tres salidas de `panel.py`

1. `docs/index.html`, con datos ficticios creados desde cero y rotulados en la página. Es la versión publicable.
2. `data/panel.html`, con `--real`. Lee el historial local sin consultar Garmin. Queda fuera de Git.
3. `data/panel_cifrado.html`, con `--cifrar`. AES-256-GCM con clave derivada por PBKDF2-SHA256. La frase se escribe en la terminal. Publicarla requiere autorización expresa, porque el texto cifrado quedaría público de forma permanente.

## Camino a la cima

Plan abre con una persona que sube una montaña cuya cima es la próxima carrera. Reemplaza la barra de avance.

- La posición depende solo de los días que faltan, así que sube todos los días y llega el día de la carrera. No mide sesiones cumplidas ni estado físico, y la tarjeta lo aclara.
- El recorrido cubre las últimas 12 semanas. Si falta más de 8, cuenta desde hace 28 días.
- Si la carrera solo tiene mes, la persona espera cerca de la cima hasta que haya un día confirmado.
- Sin carrera cargada, la tarjeta invita a usar `/carrera`.

## Reglas

- Cada dato lleva su fecha. Lo que falta se muestra vacío.
- El estado usa los criterios de `fatigue.py`, sin crear otro puntaje.
- Sin recursos remotos, coordenadas ni identificadores de actividad.
- El movimiento se desactiva con la preferencia de movimiento reducido.
