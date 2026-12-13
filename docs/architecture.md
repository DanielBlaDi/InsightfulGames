# Arquitectura de InsightfulGames para el Prototipo 4

InsightfulGames es una plataforma de ajedrez con juego local, partidas contra Botcito, partidas multijugador y análisis posterior mediante Tutor. La separación entre presentación, orquestación, dominio, mensajería y persistencia se conserva en Kubernetes. El cambio principal del Prototipo 4 está en la estructura de despliegue, el descubrimiento de instancias, la distribución de conexiones y la recuperación de cargas.

La [guía operativa](deployment.md) documenta el perfil de dos nodos empleado. La [evaluación](p4-readiness.md) distingue lo observado de los escenarios verificados únicamente en configuración y de los experimentos pendientes. Las imágenes de estructura de entregas anteriores, en [`doc_img/`](doc_img/), sirven como antecedentes de las vistas.

## Vista de componentes y conectores

```mermaid
flowchart LR
    Web[Navegador] -->|HTTPS y WSS| WAFW[WAF web]
    Android[Android] -->|HTTPS| WAFM[WAF móvil]
    WAFW -->|TLS con CA interna y nombre verificado| PW[Proxy inverso web]
    WAFM -->|TLS con CA interna y nombre verificado| PM[Proxy inverso móvil]
    PW -->|HTTP de páginas| FE[Frontend Vike]
    PW -->|HTTP y WS de API| SVC[Service ClusterIP web]
    FE -->|HTTP de SSR| SVC
    SVC --> GW[Gateway web · 3 réplicas]
    PM -->|HTTP| GM[Gateway móvil]
    GW --> Auth[Auth]
    GW --> GL[Game Logic]
    GW --> Hubs[Single Player y Multiplayer]
    GW --> Profile[Profile/Stats]
    GW --> Tutor[Tutor y Botcito de juego]
    GM --> Domain[Servicios internos de su contrato]
    Hubs --> GL
    Workers[Analysis Worker y Timeout Worker] --> GL
    Workers --> Stores[(Datos y motores)]
    Auth --> Stores
    GL --> Stores
    Profile --> Stores
    Tutor --> Stores
    Auth --> MQ[RabbitMQ]
    GL --> MQ
    Tutor --> MQ
    MQ --> Workers
    MQ --> Hubs
    MQ --> Profile
```

| Capa | Elementos y conectores |
|---|---|
| Presentación | Navegador con React/Vike y cliente Android con Kotlin/Jetpack Compose. Express sirve el frontend y consulta el gateway web para SSR. |
| Borde | Dos WAF OWASP CRS/ModSecurity y dos proxies inversos Nginx. Las rutas web de páginas y API se encaminan por separado; el proxy conserva el upgrade de WebSocket donde corresponde. |
| Orquestación | Los gateways FastAPI autentican mediante JWT y llaman a servicios de dominio por REST. El gateway web mantiene el puente WebSocket por conexión; el gateway móvil expone una API REST adaptada a Android. |
| Dominio | Auth y Profile/Stats funcionan con Spring Boot; Game Logic aplica las reglas y controla el estado autorizado de partidas. Single Player es un hub WebSocket Java y Multiplayer un hub Go. Botcito usa Stockfish; los roles de juego y análisis son cargas distintas. |
| Procesamiento asíncrono | RabbitMQ transporta `user.registered`, `game.finished` y `tutor.analysis.requested`. Analysis Worker procesa análisis y Timeout Worker consulta Game Logic para cerrar partidas vencidas. Los hubs y workers que necesitan el estado consultan directamente a Game Logic. |
| Persistencia | MySQL almacena identidad; PostgreSQL, perfiles y estadísticas; dos MongoDB independientes, partidas y análisis. RabbitMQ mantiene su volumen propio para mensajes y colas persistentes. |

La identidad interna se transmite en `X-User-Id` después de autenticar en el gateway. Los proxies descartan esa cabecera si llega del cliente. La validez de esta frontera depende de que las reglas de red impidan acceso directo indiscriminado a los servicios internos. [Contratos y componentes](../backend/documentation.md) · [Conexiones verificadas estáticamente](../k8s/validar_k8s.py)

## Vista de despliegue y descomposición

PC-A aloja el plano de control, participa como worker y recibe la entrada web y móvil a través de NodePort. PC-B participa como agente y worker. Ambos intercambian tráfico de Flannel VXLAN por Tailscale. Los Services internos usan DNS de Kubernetes y direcciones virtuales. Los Services headless ofrecen nombres estables para las instancias de las bases. Las cargas comparten un Namespace y las NetworkPolicies materializan la segmentación.

Kustomize compone bases por componente, seis etapas acumulativas y un perfil reducido. El perfil temporal de dos nodos deriva del reducido y cambia el arranque de los dos conjuntos MongoDB, además de configurar el origen efectivo. La topología ampliada mantiene la misma descomposición del software y añade PC-C como agente. La organización del repositorio refleja la división entre `frontend/`, `mobile/`, `backend/`, `database/`, los manifiestos en `k8s/` y las pruebas de carga en `performance/`. [Inventario y variantes](../k8s/README.md)

### Adaptaciones de la migración

Se conservaron los nombres de servicios y los contratos HTTP entre componentes. Los manifiestos trasladan la configuración de red de Compose a Services, referencias DNS y políticas. Secret y ConfigMap suministran las credenciales y el origen público en cada entorno. En las capas de persistencia se añadieron bootstrap de las réplicas y sondas por rol para distinguir un proceso activo de una réplica utilizable. La verificación del JWT conserva un secreto y algoritmo comunes entre réplicas. El gateway valida expiración y sujeto desde la cookie o el encabezado Bearer sin mantener un registro local de sesiones HTTP. En WSS conserva el estado efímero de cada conexión y de su enlace ascendente durante la vida del proceso. [Gateway web](../backend/api-gateway/main.py) · [Configuración del gateway](../k8s/api-gateway-web/deployment.yaml) · [Datos y credenciales](../k8s/VARIABLES.md)

## Decisiones arquitectónicas

### Clúster de Kubernetes sobre Tailscale

- **Problema y escenario.** Ante la saturación o indisponibilidad de un equipo, el proyecto necesita poder distribuir cargas entre trabajadores y observar o recuperar componentes mediante un plano de control común. El atributo principal es la fiabilidad operativa, con efectos sobre la escalabilidad.
- **Alternativas y decisión.** Se consideraron Compose en un único host, K3d en un único equipo físico y K3s en máquinas distintas. Se eligió el patrón **Cluster** con un servidor K3s que también ejecuta cargas y agentes conectados mediante Tailscale. El grupo podía desplegar y administrar recursos de forma uniforme sin depender de que todos los equipos estuvieran en la misma red local. El backend VXLAN de Flannel usa `tailscale0`.
- **Compromiso y evidencia.** La conectividad depende de la calidad de la ruta entre los nodos. Se observaron dos nodos `Ready`, distribución, DNS y comunicación según los casos probados. El servidor de PC-A y la entrada única siguen siendo puntos de fallo. El experimento de dos equipos deja pendiente la validación de una topología de tres dominios y de continuidad ante la pérdida del plano de control. [Evidencia de clúster](../evidence/cluster/) · [Opciones de Flannel en K3s](https://docs.k3s.io/networking/basic-network-options)

### Replicación del gateway y colocación

- **Problema y escenario.** Si un Pod web desaparece durante solicitudes, se espera conservar endpoints disponibles y recuperar el número deseado de instancias. Se busca fiabilidad ante la pérdida de una instancia.
- **Alternativas y decisión.** Se valoraron una instancia reiniciable, una reserva pasiva y copias activas. Se eligió **Replication de tipo Hot Spare con instancias activas**: tres Pods bajo un Deployment, sondas, terminación ordenada, PDB para desalojos voluntarios y dispersión preferente por hostname. La dispersión preferente permite crear las tres copias con dos nodos. Una restricción obligatoria habría dejado copias pendientes en este entorno.
- **Compromiso y evidencia.** El JWT se verifica localmente con configuración compartida; las conexiones WebSocket, colas y tareas activas pertenecen al proceso que las atiende. Los dos hubs mantienen sesiones en memoria y conservan una copia por servicio. La rotación normal de un Pod del gateway dejó al menos dos endpoints observados y recuperó tres en 14,23 s en el ensayo completo. La muestra de salud incluyó 15 fallos. La distribución observada de gateway fue dos Pods en PC-A y uno en PC-B, por lo que la prueba de un Pod tiene un alcance distinto de la pérdida de un equipo. [Deployment del gateway](../k8s/api-gateway-web/deployment.yaml) · [Evidencia de recuperación](../evidence/replication/recovery-run2.txt)

### Servicios, descubrimiento y balanceo

- **Problema y escenario.** Al cambiar el número o las direcciones de Pods, los clientes internos deben seguir encontrando un destino utilizable. El escenario de rendimiento compara solicitudes autenticadas ofrecidas a la entrada HTTPS con una y tres copias.
- **Alternativas y decisión.** Se consideraron destinos de Pod escritos en configuración, un monitor de descubrimiento propio y los Services nativos. Se eligió **Service Discovery** mediante CoreDNS, Services y EndpointSlices; las sondas determinan las instancias elegibles para los Services de aplicación. Para **Load Balancer**, el proxy web usa el ClusterIP del gateway. El Service distribuye conexiones TCP entre sus endpoints. Los NodePorts de los WAF publican el perímetro y `externalTrafficPolicy: Local` conserva la entrada designada. Se deshabilitaron Traefik y ServiceLB para concentrar el encaminamiento en el borde existente.
- **Compromiso y evidencia.** Un Service facilita sustitución de destinos y reduce configuración duplicada. La reutilización de conexiones puede producir repartos desiguales por solicitud, y un WebSocket permanece en un Pod hasta cerrar. El WAF, el proxy o los servicios del dominio pueden limitar el caudal. El DNS y las solicitudes de diagnóstico al gateway están observados. Se completaron 12 ensayos HTTP con una y tres copias a través del perímetro y se verificó la restauración de tres réplicas. El análisis de caudal, latencia y reparto debe considerar los pares con enlace estable y la atribución observable por Pod. [Ejecución registrada](p4-readiness.md#ejecución-del-balanceo-http) [Service del gateway](../k8s/api-gateway-web/service.yaml) · [Ensayo de balanceo](../performance/load-balancer/README.md)

### Segmentación y perímetro seguro

- **Problema y escenarios.** Un Pod sin autorización no debe alcanzar rutas internas ni una base de datos. Un cliente debe poder establecer HTTPS/WSS con un nombre verificable y el WAF debe inspeccionar peticiones antes de reenviarlas. Son escenarios de seguridad y conservación de las garantías del Prototipo 3.
- **Alternativas y decisión.** Frente a depender de una red plana, direcciones fijas o solo del cortafuegos del equipo, se eligieron denegación de entrada y salida por defecto, excepción de DNS y permisos por origen, destino y puerto. Frente a la terminación única de TLS, se mantienen dos tramos: cliente a WAF con certificado del nombre MagicDNS, y WAF a proxy con CA propia y verificación del nombre interno. Se conservan WAF separados, filtros de rutas internas y cabeceras, control de origen de WebSocket y limitación de registro/inicio de sesión en Nginx.
- **Compromiso y evidencia.** La política se debe actualizar al introducir un flujo legítimo. Los proxies y componentes internos intercambian HTTP/WS en la red de Pods, de modo que la segmentación sigue siendo necesaria. La renovación de certificados exige gestión operativa y los WAF permanecen en PC-A. Se observaron la llegada a destinos autorizados y el rechazo desde un Pod sin permiso en los casos archivados. La regresión íntegra del Prototipo 3, incluida la cuota autenticada por usuario, conserva comprobaciones pendientes en Kubernetes. [Políticas comunes](../k8s/comun/networkpolicy.yaml) · [Seguridad](security.md)

### Persistencia y recuperación de datos

- **Problema y escenario.** La recreación de un Pod no debe borrar el estado local. Una réplica de base debe recibir cambios del primario antes de calificarse como disponible para el rol. Los atributos son fiabilidad y recuperabilidad.
- **Alternativas y decisión.** Frente a volúmenes efímeros o almacenamiento distribuido adicional, se eligieron StatefulSets y PVC de `local-path` más replicación nativa de las bases. MongoDB usa Replica Sets; MySQL usa replicación asíncrona por GTID; PostgreSQL usa streaming. La antiafinidad obligatoria de las bases evita almacenar dos copias en el mismo nodo. RabbitMQ mantiene una instancia y un volumen.
- **Compromiso y evidencia.** Los PVC se vinculan a un disco local. Un equipo perdido también pierde temporalmente acceso a ese volumen. Un conjunto de dos votantes de MongoDB requiere ambos para mantener la mayoría; las réplicas SQL tienen promoción manual y pueden tener datos recientes pendientes. La configuración amplía la protección frente a pérdida de Pod, con condiciones distintas para pérdida de disco o nodo. Se verificó sincronización de las bases tras corregir MySQL. La conmutación de bases y la restauración integral no se validaron experimentalmente. [Topología de bases y almacenamiento](../k8s/DATOS.md) · [Incidente y comprobaciones](p4-readiness.md#incidente-de-replicación-mysql)

### Despliegue por etapas

- **Problema y escenario.** El primer arranque combina aprovisionamiento de volúmenes, sincronización de datos y arranque de servicios dependientes. Un fallo debe poder localizarse antes de abrir el acceso a clientes.
- **Alternativas y decisión.** Frente a aplicar la configuración final de una vez, se eligieron seis etapas acumulativas, validación previa de objetos contra la API, sondeos y comprobaciones del plano de datos antes de avanzar.
- **Compromiso y evidencia.** El despliegue inicial requiere más pasos y un operador que interprete las comprobaciones, pero reduce arranques simultáneos y limita el alcance del diagnóstico. La comprobación explícita en la etapa de datos detectó el falso positivo de MySQL que el sondeo inicial no cubría. [Guía por etapas](deployment.md#4-aplicación-de-las-seis-etapas)
