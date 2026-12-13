# Configuración dependiente del entorno y verificaciones pendientes

Los manifiestos de la integración están desplegados con el perfil temporal de dos nodos. Para una instalación independiente sustituya los valores del entorno en copias renderizadas o en una rama de configuración. Use la [guía principal](../docs/deployment.md). El estado experimental se documenta en la [evaluación del Prototipo 4](../docs/p4-readiness.md).

## Marcadores y valores

| Marcador | Mecanismo en una instalación nueva |
|---|---|
| `<PENDIENTE_IP_TAILSCALE_PC_A>`, `<PENDIENTE_IP_TAILSCALE_PC_B>`, `<PENDIENTE_IP_TAILSCALE_PC_C>` | Obtenga las direcciones de los equipos y ajuste una copia de `nodos/`. El instalador completa la dirección local y recibe la del servidor en los agentes. |
| `<PENDIENTE_NOMBRE_MAGICDNS_PC_A>` | Use el nombre real en `WS_ALLOWED_ORIGINS` y `CORS_ORIGINS` y para emitir el certificado. La guía ajusta el origen renderizado. |
| `<PENDIENTE_ORGANIZACION_DOCKER_HUB>`, `<PENDIENTE_USUARIO_DOCKER_HUB>`, `<PENDIENTE_COMMIT>` | Solo si se publican imágenes propias. La rama de referencia ya fija sus imágenes. [Registro](IMAGENES.md) |
| `<PENDIENTE_TOKEN_DOCKER_HUB>` | Utilice un token de solo lectura si el registro es privado. Gestione la credencial fuera de Git. |
| `<PENDIENTE_HORARIO_MONGO>`, `<PENDIENTE_HORARIO_MONGO_ANALYSIS>`, `<PENDIENTE_HORARIO_MYSQL>`, `<PENDIENTE_HORARIO_POSTGRES>` | Horario y zona horaria de los respaldos opcionales (A3). |
| `<PENDIENTE_RETENCION_DIAS>` | Retención de los respaldos opcionales (A4). |

El perfil temporal requiere las credenciales de replicación en `.env.k3s` además del `.env` original. El validador comprueba el límite de MySQL y el generador crea los Secrets al desplegar. [Variables](VARIABLES.md#3-crear-los-secrets)

## Verificaciones pendientes

- **I4. IP original.** Comprobar la IP por origen en el WAF ante SNAT y confirmar las cuotas reales a través del borde.
- **I5. Disponibilidad.** PC-A concentra el plano de control, el borde y el destino previsto de respaldos. PC-C queda pendiente de incorporación. El clúster de dos nodos contiene dos votantes por conjunto MongoDB.
- **I6. Persistencia.** Se usó `local-path`. Confirmar conmutación, respaldo y restauración de bases en el entorno integrado.
- **Operación.** Probar la renovación de certificados con su configuración definitiva y conservar el inventario del cortafuegos y las comprobaciones de red. Los scripts versionados preparan las etapas bajo `out/`.
- **Validación experimental.** Analizar los 12 ensayos HTTP ya completados y ejecutar la regresión de seguridad del Prototipo 4. [Protocolo](../performance/load-balancer/README.md)
