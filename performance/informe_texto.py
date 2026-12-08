"""Texto del informe de rendimiento (performance/informe.py).

Las partes de diseño, alcance y procedimiento son fijas. Las de resultados y análisis se escribieron para la corrida
documentada (2026-11-24) y hay que revisarlas si se repiten las pruebas.
"""

TEXTO = {}

TEXTO["alcance"] = """
<p>Medir cuánto tráfico aguanta la aplicación en este equipo antes de dejar de cumplir sus objetivos de tiempo de
respuesta, cómo se comporta ante subidas bruscas y qué componente se satura primero. Las peticiones entran por las
mismas puertas que los usuarios reales: los WAF por HTTPS, luego los reverse proxies, los gateways y los servicios.</p>
<table>
<tr><th>Se prueba</th><th>Cómo</th></tr>
<tr><td>Web (navegador)</td><td>Páginas con renderizado en el servidor (<code>/</code>, <code>/historial</code>, <code>/estadisticas</code>) y la API
que llama el navegador: perfil, estadísticas, historial (en paralelo, como el frontend) y detalle de una partida.</td></tr>
<tr><td>App Android</td><td>La API del gateway móvil: inicio (<code>/home</code>), historial, detalle, estadísticas y, en el 30 % de las sesiones,
una partida local corta (crear, 4 jugadas y rendirse).</td></tr>
<tr><td>Partidas contra el bot</td><td>Por WebSocket seguro (WSS), con 1, 2, 4, 8 y 12 partidas simultáneas.</td></tr>
<tr><td>Inicio de sesión</td><td>A 20 intentos/s desde una sola IP, por encima del límite de los reverse proxies.</td></tr>
</table>
<p><b>No se prueba:</b> el multijugador en línea (necesita dos jugadores coordinados por WebSocket), el análisis del
tutor (asíncrono), la descarga de JavaScript y CSS del frontend, ni la interfaz de la app Android.</p>
"""

TEXTO["diseno"] = """
<table>
<tr><th>Prueba</th><th>Usuarios virtuales (VUs)</th><th>Duración</th><th>Para qué</th></tr>
<tr><td>Humo</td><td>1 web + 1 móvil</td><td>1 min</td><td>Comprobar que todos los recorridos funcionan (todas las sesiones móviles juegan) y calentar el sistema.</td></tr>
<tr><td>Carga</td><td>0 → 40 en 1 min, 40 durante 5 min</td><td>6,5 min</td><td>Comportamiento con un uso normal sostenido.</td></tr>
<tr><td>Estrés</td><td>50 → 100 → 200 → 300, 2 min en cada nivel</td><td>12,5 min</td><td>Encontrar el nivel en que deja de cumplir los objetivos.</td></tr>
<tr><td>Pico</td><td>10 → 200 en 10 s, 1 min arriba, vuelta a 10</td><td>3 min</td><td>Reacción ante una subida brusca y recuperación.</td></tr>
<tr><td>Bot</td><td>1, 2, 4, 8 y 12 partidas, 90 s cada nivel</td><td>7,8 min</td><td>Capacidad del motor (Botcito) y del WebSocket.</td></tr>
<tr><td>Login</td><td>20 intentos/s (tasa constante)</td><td>1 min</td><td>Comprobar el límite de 10/s por IP de los reverse proxies.</td></tr>
</table>
<ul>
<li><b>Mezcla:</b> el 60 % de los VUs navega la web y el 40 % usa la app. Cada VU hace pausas de 1 a 3 s entre acciones
(tiempo de una persona leyendo o pensando), así que 40 VUs generan unas 30 peticiones/s, no 40.</li>
<li><b>Usuarios:</b> 50 cuentas de prueba (<code>perf_001</code> a <code>perf_050</code>) con al menos 3 partidas cada una.
Las sesiones se abren antes de cada prueba y despacio, porque el login tiene un límite de frecuencia que, si no,
frenaría la propia prueba.</li>
<li><b>Medición:</b> k6 registra cada petición. Un monitor anota cada 3 s la CPU y la memoria de cada contenedor, la CPU
del equipo y de k6, la memoria paginada de Windows y el tiempo de una sonda trivial (<code>/health</code>).</li>
</ul>
<h3>Objetivos (SLO) usados como umbrales</h3>
<table>
<tr><th>Métrica</th><th>Objetivo</th><th>Por qué</th></tr>
<tr><td>Peticiones fallidas</td><td>&lt; 1 %</td><td>Casi ninguna acción del usuario debe fallar.</td></tr>
<tr><td>Checks (respuesta correcta)</td><td>&gt; 99 %</td><td>Además del código HTTP, el contenido esperado.</td></tr>
<tr><td>p95 de páginas (SSR)</td><td>&lt; 1 s</td><td>Una página que tarda más de 1 s ya se percibe lenta.</td></tr>
<tr><td>p95 de lecturas de la API</td><td>&lt; 500 ms</td><td>Lo que el usuario espera al abrir el historial o el inicio.</td></tr>
<tr><td>p95 de escrituras (jugadas, crear, rendirse)</td><td>&lt; 800 ms</td><td>Una jugada debe sentirse inmediata.</td></tr>
<tr><td>p95 de la respuesta del bot</td><td>&lt; 3 s</td><td>Incluye ~0,5 s que el motor piensa a propósito.</td></tr>
<tr><td>Jugadas del bot que llegan</td><td>&gt; 99 %</td><td>Si el bot no responde, la partida queda bloqueada.</td></tr>
</table>
<p class="note">p50, p95 y p99: tiempo por debajo del cual queda el 50 %, el 95 % y el 99 % de las peticiones.</p>
"""

TEXTO["entorno_nota"] = """
<div class="warn"><b>Aviso sobre el entorno.</b> El sistema y el generador de carga corren en el mismo portátil, y al
empezar quedaban solo 2 GB de RAM libres. Se decidió hacer las pruebas igual y documentar el efecto: cuando Windows
se queda sin memoria pagina la máquina virtual de Docker y la congela por momentos, lo que aparece como peticiones
de varios segundos que no se deben a la aplicación. La sección «Salud del entorno» separa ese ruido usando una sonda
que no ejecuta nada de la aplicación.</div>
"""

TEXTO["humo_intro"] = "<p>Un usuario web y uno móvil durante un minuto; todas las sesiones móviles juegan una partida.</p>"
TEXTO["carga_intro"] = "<p>Uso normal sostenido: 40 usuarios simultáneos (24 en la web y 16 en la app) durante 5 minutos.</p>"
TEXTO["estres_intro"] = "<p>La carga sube por escalones hasta 300 usuarios simultáneos para ver dónde deja de cumplir los objetivos.</p>"
TEXTO["pico_intro"] = "<p>De 10 a 200 usuarios en 10 segundos, un minuto arriba y vuelta a 10 para medir la recuperación.</p>"
TEXTO["bot_intro"] = """<p>Cada usuario virtual crea una partida contra el bot (nivel 5), se conecta por WSS y juega 8 jugadas
legales al azar, pensando de 1 a 3 s cada una. Se mide desde que envía su jugada hasta que recibe la del bot.</p>"""
TEXTO["login_intro"] = """<p>20 inicios de sesión por segundo con credenciales correctas, todos desde el mismo equipo
(una IP), durante un minuto. El límite de los reverse proxies es 10/s por IP con ráfaga de 20.</p>"""

TEXTO["recursos_intro"] = """<p>CPU y memoria medidas por el monitor durante las pruebas. Muestran qué componente
trabaja más con cada nivel de carga.</p>"""

TEXTO["entorno_salud"] = """<p>La sonda pide <code>/health</code> a través del WAF cada 3 s; ese endpoint no toca la
aplicación, así que si tarda más de 1 s el retraso es del entorno. Una «lectura de CPU imposible» es una muestra de
<code>docker stats</code> por encima de 12 núcleos: ocurre cuando la máquina virtual se detuvo entre dos mediciones.</p>"""

TEXTO["resumen"] = """
<p>Pruebas de carga con k6 contra el stack completo, entrando por los WAF por HTTPS como un usuario real, con la
aplicación y el generador de carga en el mismo portátil. Resultados principales:</p>
<ul>
<li><b>Uso normal (carga, 40 usuarios):</b> una vez caliente, el sistema va holgado: 0 fallos en 7.977 peticiones y
p95 de 68 ms en lecturas, 67 ms en páginas y 115 ms en escrituras. Los 31 fallos y la cola de varios segundos de esa
prueba ocurrieron todos en los dos primeros minutos: es el arranque en frío de los servicios.</li>
<li><b>Subida brusca (pico, 10 → 200 usuarios en 10 s):</b> sin fallos y con p95 de 127 ms. El sistema absorbe el salto.</li>
<li><b>Capacidad (estrés):</b> hasta 200 usuarios simultáneos (~157 peticiones/s) no hay ningún fallo y el p95 queda
por debajo de 300 ms. Al subir a 300 aparecen respuestas 503 en la API web y peticiones que esperan hasta 60 s: el
punto de quiebre en este equipo está entre 200 y 300 usuarios.</li>
<li><b>Bot:</b> cuando hay un motor libre, el bot responde en ~0,55 s (p95 747 ms, objetivo 3 s), pero Botcito tiene
2 motores y rechaza lo que no cabe (<code>ENGINE_BUSY</code>). Con 4 partidas simultáneas ya falla el 12 % de las
jugadas del bot, y con 12 partidas el 46 %. Es el cuello de botella más bajo del sistema.</li>
<li><b>Inicio de sesión:</b> ver la sección «Inicio de sesión por encima del límite».</li>
</ul>
"""

TEXTO["analisis"] = """
<h3>1. El sistema caliente cumple holgadamente con uso normal</h3>
<p>La prueba de carga no cumple dos umbrales en el total: p95 de lecturas de 575 ms (objetivo 500 ms) y una cola
p99 de 11,9 s. Pero todas las peticiones de más de 5 s (125) y los 31 fallos están entre los segundos 30 y 130, en
dos ráfagas de unos 10 s, mientras los usuarios subían de 0 a 40. En esas ráfagas la sonda del entorno respondía
normal (solo 6 de las 125 coinciden con una sonda lenta), así que no fue la máquina virtual detenida, sino los
servicios recién arrancados: compilación JIT de la JVM en Game Logic y Profile/Stats y pools de conexiones que se abren
con las primeras peticiones. Del segundo 130 al final: 0 fallos y p95 entre 67 y 115 ms en todos los tipos. La prueba
de humo, la primera tras levantar el stack, muestra el mismo efecto con lecturas a p95 de 814 ms.</p>

<h3>2. Capacidad: estable hasta 200 usuarios, quiebre al pasar a 300</h3>
<table>
<tr><th>Escalón (estrés)</th><th>Peticiones/s</th><th>p95</th><th>Fallos</th></tr>
<tr><td>50 usuarios</td><td>~40</td><td>43–50 ms</td><td>0</td></tr>
<tr><td>100 usuarios</td><td>~81</td><td>52–54 ms</td><td>0</td></tr>
<tr><td>200 usuarios</td><td>~157</td><td>144–297 ms</td><td>0</td></tr>
<tr><td>subida de 200 a 300</td><td>~117</td><td>3,8 s</td><td>0</td></tr>
<tr><td>300 usuarios</td><td>cae a ~30–84</td><td>hasta 60 s</td><td>905 (503 y timeouts)</td></tr>
</table>
<p>El rendimiento crece casi lineal hasta 200 usuarios y, al pasar a 300, el sistema deja de atender más: las
peticiones por segundo caen en vez de subir. Es la señal de saturación. Los fallos son casi todos respuestas
<b>503 en las lecturas de la API web</b> (<code>/api/profile/me</code>, <code>/api/stats/me</code>,
<code>/api/games</code>), que la página pide en paralelo, más peticiones que k6 corta a los 60 s. La app móvil casi
no falla (13 respuestas 503). El componente con más CPU es el gateway web (p95 141 % de un núcleo), seguido del
móvil y del WAF web, mientras la CPU total del equipo se queda en una media del 31 %. Eso sugiere que el límite no es
la CPU de la máquina, sino un componente de un solo proceso que se satura (el gateway web y sus llamadas en paralelo
a Profile/Stats y Game Logic). En ese tramo la sonda del entorno también tuvo 6 lecturas lentas, así que parte de la
cola extrema es del entorno.</p>

<h3>3. Picos: se absorben sin pérdida</h3>
<p>Pasar de 10 a 200 usuarios en 10 s no produjo ningún fallo y el p95 fue de 127 ms. Como 200 usuarios está dentro de
la capacidad medida en estrés, el sistema absorbe la subida sin colas visibles y vuelve al nivel bajo sin arrastrar
errores.</p>

<h3>4. Bot: la capacidad del motor es de 2 jugadas a la vez</h3>
<p>El tiempo de respuesta del bot cumple el objetivo cuando hay un motor libre: mediana 548 ms, casi todo los
~0,5 s que el motor piensa a propósito, y la jugada humana se confirma por WSS con p95 de 68 ms. El problema es la
disponibilidad: Botcito tiene un pool de 2 motores y, si los dos están ocupados, responde <code>ENGINE_BUSY</code> en
vez de esperar. 317 de los 334 errores son de ese tipo, y crecen con la concurrencia:</p>
<table>
<tr><th>Partidas simultáneas</th><th>Jugadas del bot que llegan</th></tr>
<tr><td>4</td><td>112 de 127 (88 %)</td></tr>
<tr><td>8</td><td>195 de 273 (71 %)</td></tr>
<tr><td>12</td><td>234 de 435 (54 %)</td></tr>
</table>
<p>Como una partida se corta en el primer error y cada partida pide 8 jugadas al bot, solo 22 de 356 partidas
terminaron completas. Con 1 y 2 partidas, los 17 errores fueron <code>ENGINE_TIMEOUT</code> y
<code>SERVICES_UNAVAILABLE</code> en el primer minuto y medio: el motor recién arrancado, no la concurrencia.</p>
"""

TEXTO["recomendaciones"] = """
<ol>
<li><b>Botcito:</b> encolar las peticiones al motor con un tiempo máximo de espera (p. ej. 2 s) en vez de rechazarlas
al instante, y dimensionar el pool según los núcleos disponibles o con réplicas. Con jugadas de ~0,5 s, 2 motores
atienden unas 4 jugadas/s. Cada partida pide una jugada cada ~2,6 s (1–3 s de pausa más la respuesta), así que con
una cola 8 partidas (~3 jugadas/s) caben sin errores, y 12 (~4,6 jugadas/s) necesitan al menos 3 motores.</li>
<li><b>Gateways:</b> ejecutar varios procesos (workers) por gateway o varias réplicas detrás de los reverse proxies;
son el primer componente que se satura al pasar de 200 usuarios. Encaja con los patrones de escalabilidad y
confiabilidad del Prototipo 4.</li>
<li><b>Fallar rápido:</b> peticiones de hasta 60 s indican que nadie corta la espera. Poner tiempos máximos cortos
en las llamadas del gateway a los servicios y en los proxies, con reintentos acotados o un circuit breaker, para que
con sobrecarga el usuario reciba un error rápido y el sistema no acumule peticiones colgadas.</li>
<li><b>Calentamiento:</b> hacer unas peticiones de calentamiento al desplegar, o readiness checks que ejerciten la
base de datos, para que los primeros usuarios no paguen el arranque en frío de la JVM.</li>
<li><b>Repetir con mejor entorno:</b> correr k6 en otra máquina, o con más RAM libre, para separar el ruido del
entorno de los límites reales, y repetir cada prueba para tener varias corridas.</li>
</ol>
"""

TEXTO["limitaciones"] = """
<ul>
<li>El sistema y k6 corrieron en el mismo portátil, con unos 2 GB de RAM libres y unos 3 GB paginados. Las cifras
describen esta máquina, no la capacidad de un servidor.</li>
<li>Una sola corrida por prueba: no hay repeticiones ni intervalos de confianza.</li>
<li>No se probó el multijugador en línea, el análisis del tutor, la descarga de los archivos estáticos ni la interfaz
de la app Android.</li>
<li>En Docker Desktop todos los clientes del equipo llegan a los proxies con la misma IP, así que el límite de login
de 10/s por IP actúa como un límite global para la prueba: los usuarios de prueba se preparan despacio por eso.</li>
<li>La sonda del entorno (<code>/health</code> cada 3 s) detecta pausas largas de la máquina virtual, pero no las de
menos de 3 s.</li>
</ul>
"""

TEXTO["repetir"] = """
<pre>winget install GrafanaLabs.k6             # una vez
pip install psutil                          # para el monitor de recursos
.\\iniciar.cmd                               # stack con los WAF y los certificados (docs/deployment.md)
.\\performance\\ejecutar.ps1                 # toda la batería (~40 min); o -Pruebas carga,bot
python performance\\informe.py               # genera performance\\resultados\\informe.html
msedge --headless --no-pdf-header-footer --print-to-pdf=docs\\pruebas-rendimiento-k6.pdf performance\\resultados\\informe.html</pre>
<p>Los scripts de k6 están en <code>performance/k6/</code> y los resultados en <code>performance/resultados/</code>
(los CSV por petición y los tokens no se versionan).</p>
"""

