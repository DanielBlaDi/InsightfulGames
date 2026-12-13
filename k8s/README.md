# Manifiestos K3s

Siga la [guía de despliegue](../docs/deployment.md) para generar los YAML y aplicarlos desde el equipo operador. Use [el perfil de tres nodos](DESPLIEGUE-3-PCS.md) si dispone de un segundo agente.

- `etapas/` define el despliegue por etapas. Cada etapa incluye las anteriores.
- `perfiles/reducido/` ajusta recursos y réplicas. El [renderizador](herramientas/preparar_perfil.py) añade el origen HTTPS y adapta MongoDB al número de nodos.
- `nodos/` contiene las plantillas del servidor y los agentes.
- `pruebas/` contiene las comprobaciones de conectividad y recuperación. `respaldos/` se administra aparte.

```bash
python3 -B k8s/validar_k8s.py --controles-negativos
```

[Variables](VARIABLES.md) · [Acceso](ACCESO.md) · [Datos](DATOS.md) · [Imágenes](IMAGENES.md) · [Respaldo](RESPALDOS.md)
