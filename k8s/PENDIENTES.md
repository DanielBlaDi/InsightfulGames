# Configuración del entorno y pruebas pendientes

El [instalador](herramientas/instalar_nodo.sh) resuelve las direcciones de cada nodo. El [renderizador](herramientas/preparar_perfil.py) fija el origen HTTPS. Los [respaldos](RESPALDOS.md) requieren programar el horario y la retención.

| Marcadores | Qué configurar |
|---|---|
| `<PENDIENTE_IP_TAILSCALE_PC_A>`, `<PENDIENTE_IP_TAILSCALE_PC_B>`, `<PENDIENTE_IP_TAILSCALE_PC_C>` | Dirección de Tailscale de cada equipo |
| `<PENDIENTE_NOMBRE_MAGICDNS_PC_A>` | Nombre MagicDNS del nodo de entrada |
| `<PENDIENTE_HORARIO_MONGO>`, `<PENDIENTE_HORARIO_MONGO_ANALYSIS>`, `<PENDIENTE_HORARIO_MYSQL>`, `<PENDIENTE_HORARIO_POSTGRES>`, `<PENDIENTE_RETENCION_DIAS>` | Programación de respaldos |

Antes de dar por validado el clúster, complete las pruebas de restauración, caída de nodo y seguridad. Consulte el [estado del Prototipo 4](../docs/p4-readiness.md).
