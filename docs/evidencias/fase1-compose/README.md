# Evidencias de la fase 1 (Docker Compose)

Registros y scripts de las pruebas del 2026-12-12 sobre la rama `fix/estabilizacion-pre-k3s`. La ejecución de pruebas
está cerrada por decisión del equipo. La interpretación está en
[`docs/estabilizacion-pre-k3s.md`](../../estabilizacion-pre-k3s.md).

| Carpeta | Contenido |
|---|---|
| `validacion-inicial/` | Primer recorrido web y móvil (24/27 y 27/27) y canal seguro (84/84) |
| `pausas-vm-y-auth/` | Estudio de las pausas de la VM y del arranque de Auth sin MySQL |
| `estabilizacion/scripts/` | `fase1.py` (funcional, concurrencia y caídas), `escala.py` (dos instancias), `unit.sh` y `unit2.sh` (suites), `witness.py` (testigo de pausas), `cadena.sh` (secuencia de recuperación) |
| `estabilizacion/resultados/` | Un `.log` por grupo, `resultados.json`, `escala.json`, `testigo-pausas.log`, `unit/` (suites) e `imagenes-vs-arbol.txt` (las imágenes probadas coinciden con el código) |

## Cómo leerlas

- **Horas en UTC.** `testigo-pausas.log` anota el final de cada pausa de la VM y su duración.
- **`validacion-inicial/`** es una salida recuperada del registro de la sesión y está recortada. Los scripts originales se
  perdieron al reiniciarse la VM. El detalle completo del 84/84 no se conserva:
  `backend/reverse-proxy/secure-channel/resultados-canal-seguro.json` es de la ejecución del 2026-11-24.
- **`rabbit.log`** contiene un fallo (10 de 11) debido a una espera mal calculada en la prueba. No está en
  `resultados.json` porque se retiró para repetirlo, y la repetición no llegó a ejecutarse.
- **`postgres_larga.log`** está incompleto: la sesión se interrumpió durante la caída.
- **`escala-1.log` a `escala-4.log`** incluyen ejecuciones con errores del propio arnés. `escala.json` y `cadena.log`
  tienen la versión final de cada grupo.
- **Los scripts tienen rutas de una carpeta temporal ya inexistente** (`S=/tmp/...`) y dependencias que no se copiaron
  (`httpx`, `websockets`). Para reutilizarlos hay que ajustar `S`, `PYTHONPATH` y `REPO`. Detienen y matan contenedores.

Se comprobó que ningún archivo contiene las contraseñas de `.env` ni tokens. Las copias de las bases previas a las pruebas
incluyen datos de usuarios, así que están fuera de Git, en `respaldos-locales/fase1-bases/`.
