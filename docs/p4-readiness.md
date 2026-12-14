# Resultados del Prototipo 4

| Prueba | Resultado |
|---|---|
| Clúster | Dos nodos `Ready` y cargas distribuidas. Se verificaron DNS, comunicación entre nodos y rechazo de tráfico sin permiso. [Registros](../evidence/cluster/) |
| Réplicas | Tras eliminar un Pod del gateway, quedaron al menos dos endpoints listos. El clúster recuperó el tercer endpoint en 14,23 s. Respondieron correctamente 345 de 360 consultas de salud. [Registro](../evidence/replication/recovery-run2.txt) |
| Balanceo HTTP | Se completaron 12 ensayos con una y tres réplicas. El ejecutor restauró tres endpoints listos. Hubo cinco ensayos con enlace inestable y dos pares con enlace estable en ambos brazos. [Resumen](../evidence/load-balancer/ejecucion-http.json) |
| Throttling | Se verificaron cupos locales, renovación, concurrencia y respuestas HTTP y WebSocket en pruebas automatizadas. Queda pendiente el ensayo comparativo en K3s. [Protocolo](../performance/throttling/README.md) |
| Descubrimiento de servicios | Se verificaron la configuración nativa de Game Logic y el contrato de error de ambos gateways. Queda pendiente medir los tiempos de alta y retirada en K3s. [Protocolo](service-discovery.md) |
| Circuit Breaker | Se verificaron los estados, los plazos y el aislamiento entre servicios en pruebas automatizadas. Queda pendiente probar la recuperación por réplica en K3s. [Protocolo](circuit-breaker.md) |
| Interoperabilidad PGN | Se verificaron ida y vuelta, permisos e importación idempotente en pruebas locales. Quedan pendientes la aceptación detrás del WAF y el recorrido completo del Tutor en K3s. [Protocolo](pgn.md) |
| Cuota autenticada | Se verificaron cinco admisiones concurrentes en MySQL 8.4, identidad JWT, aislamiento de los cupos y fallo cerrado. Queda pendiente comprobar ambos canales y tres réplicas web en K3s. [Protocolo](security.md#regresión-del-prototipo-3) |

## Recuperación del gateway web

La prueba consultó el Service interno durante la sustitución de un Pod. Solo un fallo con marca temporal identificable cayó dentro del intervalo observado de recuperación. Varias marcas del cliente aparecen fuera de orden, así que el registro no permite atribuir los fallos a la eliminación del Pod. [Registro del cliente](../evidence/replication/cliente.log)

## Incidente de replicación MySQL

El sondeo anterior podía marcar la réplica como lista aunque no estuviera replicando. MySQL rechazaba la contraseña de replicación de 64 caracteres porque `SOURCE_PASSWORD` admite hasta 32. Se sincronizaron las credenciales, se recreó el Pod de la réplica conservando su volumen y se verificaron GTID, TLS y solo lectura. La integración comprueba el rol y los hilos de replicación en el sondeo. [Diagnóstico de datos](../k8s/DATOS.md)

## Ejecución del balanceo HTTP

Los ensayos usaron tasas de 10 y 30 solicitudes/s con reutilización, y 10 solicitudes/s con conexiones nuevas. Se registró tráfico en las tres réplicas en cinco de los seis ensayos de ese tamaño. El [protocolo](../performance/load-balancer/README.md) permite repetir la prueba y consultar sus métricas. Queda pendiente el análisis de rendimiento y la ejecución WSS.

## Limitaciones experimentales

El enlace entre nodos presentó pérdida y picos de latencia. Separe los ensayos con red estable de los que no cumplan ese criterio. También quedan pendientes las pruebas de pérdida de un nodo, conmutación y restauración de bases, y la regresión completa de seguridad. El perfil probado tiene un solo plano de control.
