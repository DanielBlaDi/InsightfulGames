# InsightfulGames

InsightfulGames es una plataforma para practicar ajedrez que ofrece partidas locales, juego contra Botcito, multijugador y análisis de partidas mediante Tutor. El navegador y el cliente Android utilizan entradas independientes. Kubernetes mediante K3s es la arquitectura de despliegue del Prototipo 4.

## Despliegue y arquitectura

- [Guía de despliegue en K3s](docs/deployment.md). Prepara los equipos, verifica el enlace Tailscale y aplica las seis etapas desde los datos hasta la entrada HTTPS. Reproduce los dos nodos del experimento y explica cómo agregar PC-C.
- [Arquitectura del Prototipo 4](docs/architecture.md). Describe componentes, comunicaciones, decisiones, alternativas y compromisos de calidad.
- [Manifiestos y perfiles](k8s/README.md). Inventario de cargas, configuración, almacenamiento y operación.
- [Seguridad del despliegue](docs/security.md). Delimita los tramos TLS, la segmentación y la regresión del Prototipo 3.
- [Evaluación del Prototipo 4](docs/p4-readiness.md). Resume los resultados observados, los incidentes y las comprobaciones pendientes.
- [Pruebas y rendimiento](docs/testing-performance.md). Procedimientos de conectividad y recuperación, y acceso al protocolo de balanceo de carga.

La entrada web se encuentra en `https://<nombre-MagicDNS-de-PC-A>:30443`. El acceso móvil usa el puerto `30444` del mismo nombre, a través de su propio WAF y gateway. La aplicación Android se compila desde [`mobile/`](mobile/README.md).

## Entorno histórico con Docker Compose

[Guía de Docker Compose del Prototipo 3](docs/archive/compose-prototipo-3.md). Conserva el procedimiento local y su acceso HTTPS para reproducir experimentos históricos y desarrollar componentes. La instalación principal utiliza la guía de K3s.
