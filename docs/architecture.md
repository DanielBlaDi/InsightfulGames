# Arquitectura

InsightfulGames separa los clientes, el acceso HTTPS, los gateways y los servicios que llevan el estado del juego.

```mermaid
flowchart LR
    W[Navegador] -->|HTTPS / WSS| BW[WAF y proxy web]
    M[Android] -->|HTTPS| BM[WAF y proxy móvil]
    BW --> F[Frontend]
    BW --> G[Service del gateway web]
    F --> G
    G --> GW[Gateway web × 3]
    BM --> GM[Gateway móvil]
    GW --> S[Servicios de aplicación]
    GM --> S
    S --> D[(Bases de datos)]
    S --> E[RabbitMQ]
    E --> A[Hubs y workers]
```

Auth gestiona la identidad. Game Logic guarda las partidas. Single Player y Multiplayer mantienen las sesiones de juego, Botcito calcula jugadas y Tutor coordina el análisis. Profile/Stats mantiene los perfiles y las estadísticas. Los servicios se comunican por HTTP y publican eventos a través de RabbitMQ.

## Despliegue

PC-A aloja el plano de control y las entradas HTTPS. Los Pods de aplicación se distribuyen entre los nodos. CoreDNS resuelve los nombres de los Services y Kubernetes dirige las conexiones a endpoints preparados. Las tres réplicas del gateway web se reparten entre los nodos disponibles.

El gateway valida el JWT con una clave compartida. Cada conexión WebSocket permanece en el Pod que la aceptó hasta cerrarse. También puede haber un reparto desigual de solicitudes si el proxy reutiliza conexiones. Las pruebas de carga miden el tráfico que atendió cada Pod. [Balanceo](../performance/load-balancer/README.md)

Las bases usan volúmenes locales y replicación propia. Si se pierde un nodo, su volumen no se traslada automáticamente. En el perfil de dos nodos MongoDB necesita ambos miembros para mantener mayoría. Las réplicas SQL requieren promoción manual. [Datos](../k8s/DATOS.md)

La entrada conserva los WAF, los proxies y TLS. Las políticas de red permiten únicamente los flujos necesarios entre Pods. [Seguridad](security.md) · [Despliegue](deployment.md) · [Validación](p4-readiness.md)
