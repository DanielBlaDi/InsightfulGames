# Interoperabilidad PGN

El escenario I1 del Prototipo 4 pide intercambiar partidas de ajedrez con herramientas externas. La importación de un archivo válido debe conservar las jugadas, la posición final y el resultado. La exportación debe poder leerse de nuevo como PGN. El escenario original comprueba también rechazo de archivos corruptos sin escrituras, estadísticas sin cambios y análisis con el Tutor. [Ensayo original](https://github.com/DanielBlaDi/InsightfulGames/blob/31072db/backend/api-gateway/escenarios/medir_pgn.py)

## Diseño y alcance

El gateway web autentica al usuario, interpreta el PGN y envía a Game Logic el FEN inicial, la línea principal en UCI y las cabeceras admitidas. Game Logic verifica las jugadas con chesslib y guarda la partida en MongoDB como `imported` y terminada. Es una entrada histórica, con versión inicial 0 y sin reloj activo. El Tutor recibe el FEN, las jugadas y el resultado. La importación no crea un evento de finalización ni cambia estadísticas. Consume el cupo de creación de la réplica de Game Logic. Si el cliente envía `Idempotency-Key`, el índice de MongoDB permite recuperar la misma partida a través de cualquier réplica. Una clave reutilizada con contenido distinto produce `409`. El historial web permite reintentar la misma operación con su clave y el gateway móvil puede consultar la partida conforme a su visibilidad.

El formato de salida usa las siete cabeceras principales, SAN y un único marcador coherente con `Result`. Una posición inicial alternativa incluye `SetUp` y `FEN`. Se admiten partidas estándar terminadas, con una línea principal de hasta 600 medias jugadas y hasta 64 KiB de texto UTF-8. Los comentarios, NAG y variantes se descartan al construir el historial. La exportación de una partida en curso usa `*`. La importación exige un resultado definitivo. Para posiciones de mate y ahogado el resultado debe coincidir con el tablero. Las cabeceras originales admitidas se conservan con longitud limitada y se escapan al exportar. [Especificación PGN](https://www.saremba.de/chessgml/standards/pgn/pgn-complete.htm)

Se consideró almacenar el archivo original para conservar las variantes y anotaciones. Eso habría requerido mantener y autorizar otra representación además de GameState. Se eligió normalizar al modelo existente y revalidar antes de persistir, a cambio de perder el formato y anotaciones del archivo. El adaptador reutiliza `chess==1.11.2` en el gateway web. Ni las sesiones ni el contenido importado se guardan en los procesos del gateway.

La importación toma la identidad del JWT y la visibilidad predeterminada es privada. La descarga de una partida privada exige participación. Una partida compartida puede descargarse con una sesión válida. La visibilidad se cambia con el control de versión existente. TLS, CRS del WAF y NetworkPolicies conservan su configuración. La rama original añadía una exclusión CRS por falsos positivos en el campo PGN. Con las reglas actuales, la aceptación de esos archivos detrás del WAF debe medirse en el laboratorio.

## Validación reproducible

Compile Game Logic, ambos gateways y el frontend con sus herramientas habituales. Para reproducir el escenario en K3s, aplique el [perfil del laboratorio](deployment.md) con las imágenes de esta revisión. El gateway web necesita el adaptador, Game Logic necesita la ruta interna de importación y el frontend necesita los controles del historial. Ejecute las pruebas de borde con cuentas de prueba y una base aislada. Los ficheros de sesión quedan fuera del repositorio.

```bash
python3 -m venv /tmp/ig-pgn-tools
/tmp/ig-pgn-tools/bin/python -m pip install -r backend/api-gateway/requirements-dev.txt
/tmp/ig-pgn-tools/bin/python -B k8s/pruebas/pgn_interop.py

lab() { kubectl --context "$IG_LAB" -n insightfulgames "$@"; }
lab get deployment game-logic-component api-gateway-component api-gateway-mobile frontend-component
lab label namespace insightfulgames testing.insightfulgames/pgn=true --overwrite
umask 077
IG_PGN=$(mktemp -d)
trap 'rm -f -- "$IG_PGN/owner.json" "$IG_PGN/other.json"; rmdir -- "$IG_PGN"' EXIT
python3 -B performance/load-balancer/session.py --origin "$IG_ORIGIN" --output "$IG_PGN/owner.json"
python3 -B performance/load-balancer/session.py --origin "$IG_ORIGIN" --output "$IG_PGN/other.json"
/tmp/ig-pgn-tools/bin/python -B k8s/pruebas/pgn_interop.py --execute \
  --test-context "$IG_LAB" --origin "$IG_ORIGIN" \
  --session "$IG_PGN/owner.json" --other-session "$IG_PGN/other.json" \
  --output "out/pgn/$(date -u +%Y%m%dT%H%M%SZ).json"
lab label namespace insightfulgames testing.insightfulgames/pgn-
```

Use dos cuentas distintas. El ensayo deja margen para la cuota de seguridad de importación y toma varios minutos. Para aceptar el escenario, los 10 archivos del corpus deben dar 201 y mantener jugadas, resultado y posición tras la exportación. Una repetición con la misma clave debe dar 200 con la misma partida. Los casos corruptos deben dar 400 sin cambiar el historial. La segunda cuenta debe obtener 404 para la partida privada y poder descargarla tras compartirla. Las estadísticas deben conservarse y el Tutor debe terminar el análisis de una importación. Registre un 403 del WAF como fallo de interoperabilidad de la entrada probada. Las partidas de prueba quedan en la base del laboratorio.

El [registro original de Compose](evidencias/resultados-pgn.json) se conserva sin cambios. Describe una ejecución con la configuración de WAF de aquella rama. Las pruebas locales actuales cubren el corpus, el contrato, la revalidación, la autorización, la concurrencia en MongoDB y los controles del historial. La aceptación a través del WAF y la ejecución del Tutor de principio a fin están pendientes en K3s.
