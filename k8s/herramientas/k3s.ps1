# Consultas SEGURAS (solo lectura) sobre el clúster K3s remoto, para Windows PowerShell 5.1 o PowerShell 7.
#
#   . .\k8s\herramientas\k3s.ps1                       # cargar las funciones en la sesión (punto + espacio)
#   Set-IgKubeconfig -Ruta "$HOME\.kube\insightful-k3s.yaml"
#   Set-IgContexto -Contexto insightful-k3s
#   Test-IgConexion
#
# Todas las llamadas pasan por Invoke-IgKubectl, que SOLO permite verbos de lectura (get, describe, logs, top,
# diff, auth can-i...), "apply" únicamente con --dry-run=server, y "exec" únicamente para las comprobaciones de
# conectividad. Ninguna función crea, borra, escala, drena ni reinicia nada: las acciones de las pruebas de
# recuperación se ejecutan a mano, una a una, siguiendo k8s/K3S.md.

$script:IgNamespace = 'insightfulgames'
$script:IgContexto = $null
$script:IgRaiz = Split-Path -Parent (Split-Path -Parent $PSCommandPath)   # carpeta k8s
# Etapa -> cargas que añade. Las etapas son acumulativas (k8s/etapas).
$script:IgEtapas = [ordered]@{
    '0-base'              = @()
    '1-datos'             = @('statefulset/rabbitmq', 'statefulset/mongo', 'statefulset/mongo-analysis', 'statefulset/mysql',
        'statefulset/postgres-profile')
    '2-dominio'           = @('deployment/auth-component', 'deployment/profile-stats-component', 'deployment/botcito-component',
        'deployment/botcito-analysis-component', 'deployment/game-logic-component', 'deployment/tutor-component')
    '3-hubs-workers'      = @('deployment/single-player-component', 'deployment/multiplayer-component',
        'deployment/timeout-worker', 'deployment/analysis-worker')
    '4-gateways-frontend' = @('deployment/api-gateway-component', 'deployment/api-gateway-mobile', 'deployment/frontend-component')
    '5-borde'             = @('deployment/reverse-proxy-web', 'deployment/reverse-proxy-mobile', 'deployment/waf-web',
        'deployment/waf-mobile')
}

function Invoke-IgKubectl {
    # Sin bloque param a propósito: así "-n", "-o", "-l"... llegan a kubectl en $args y PowerShell no los
    # interpreta como parámetros propios.
    $KubectlArgs = @($args | ForEach-Object { "$_" })
    if ($KubectlArgs.Count -eq 0) { throw 'Invoke-IgKubectl: faltan argumentos.' }
    $verbo = $KubectlArgs[0]
    $lectura = @('get', 'describe', 'logs', 'top', 'version', 'cluster-info', 'api-resources', 'api-versions',
        'explain', 'diff', 'kustomize', 'events', 'auth', 'config', 'exec', 'apply', 'rollout')
    if ($lectura -notcontains $verbo) { throw "Invoke-IgKubectl: '$verbo' no está permitido (solo lectura)." }
    if ($verbo -eq 'rollout' -and @('status', 'history') -notcontains $KubectlArgs[1]) {
        throw 'Invoke-IgKubectl: de "rollout" solo se permiten status e history.'
    }
    if ($KubectlArgs -contains '--raw') { throw 'Invoke-IgKubectl: --raw mostraría credenciales; no se permite.' }
    if ($verbo -eq 'exec') {
        $i = [array]::IndexOf($KubectlArgs, '--')
        if ($i -lt 0 -or @('wget', 'python') -notcontains $KubectlArgs[$i + 1]) {
            throw 'Invoke-IgKubectl: exec solo se permite para las comprobaciones de conectividad (wget/python).'
        }
    }
    if ($verbo -eq 'apply' -and ($KubectlArgs -notcontains '--dry-run=server')) {
        throw 'Invoke-IgKubectl: apply solo se permite con --dry-run=server.'
    }
    if ($verbo -eq 'config' -and @('view', 'get-contexts', 'current-context') -notcontains $KubectlArgs[1]) {
        throw 'Invoke-IgKubectl: de "config" solo se permiten view, get-contexts y current-context.'
    }
    if ($verbo -eq 'auth' -and $KubectlArgs[1] -ne 'can-i') { throw 'Invoke-IgKubectl: de "auth" solo can-i.' }
    $global_ = @()
    if ($script:IgContexto -and $verbo -ne 'kustomize') { $global_ += "--context=$($script:IgContexto)" }
    & kubectl @global_ @KubectlArgs
}

function Set-IgKubeconfig {
    <# Usa un kubeconfig concreto SOLO en esta sesión de PowerShell (no modifica ~/.kube/config). #>
    param([Parameter(Mandatory)][string]$Ruta)
    if (-not (Test-Path -LiteralPath $Ruta)) { throw "No existe $Ruta" }
    $env:KUBECONFIG = (Resolve-Path -LiteralPath $Ruta).Path
    Write-Host "KUBECONFIG de esta sesión: $env:KUBECONFIG"
    Invoke-IgKubectl config get-contexts
}

function Set-IgContexto {
    <# Fija el contexto que usarán todas las funciones; falla si no existe en el kubeconfig. #>
    param([Parameter(Mandatory)][string]$Contexto, [string]$Namespace = 'insightfulgames')
    $existentes = & kubectl config get-contexts -o name
    if ($existentes -notcontains $Contexto) { throw "El contexto '$Contexto' no existe. Disponibles: $($existentes -join ', ')" }
    $script:IgContexto = $Contexto
    $script:IgNamespace = $Namespace
    Write-Host "Contexto: $Contexto   Namespace: $Namespace"
}

function Assert-IgContexto {
    if (-not $script:IgContexto) { throw 'Primero: Set-IgContexto -Contexto <nombre>' }
}

function Test-IgConexion {
    <# Versión cliente/servidor, nodos y permisos básicos en el namespace. #>
    Assert-IgContexto
    Invoke-IgKubectl version
    Invoke-IgKubectl get nodes -o wide
    foreach ($p in @('list pods', 'get pods/log', 'list events', 'create pods/exec', 'list nodes')) {
        $partes = $p.Split(' ')
        $r = Invoke-IgKubectl auth can-i $partes[0] $partes[1] -n $script:IgNamespace 2>$null
        Write-Host ("can-i {0,-18} {1}" -f $p, $r)
    }
}

function Get-IgNodos {
    <# Estado, roles, versión, taints y recursos asignables de cada nodo. #>
    Assert-IgContexto
    Invoke-IgKubectl get nodes -o wide
    Invoke-IgKubectl get nodes -o 'custom-columns=NODO:.metadata.name,CPU:.status.allocatable.cpu,MEMORIA:.status.allocatable.memory,TAINTS:.spec.taints[*].key'
}

function Get-IgPodsJson {
    $json = Invoke-IgKubectl get pods -n $script:IgNamespace -o json | Out-String
    return ($json | ConvertFrom-Json).items
}

function Get-IgDistribucion {
    <# Cuántas réplicas de cada componente hay en cada nodo (y cuántas están Ready). #>
    Assert-IgContexto
    $filas = foreach ($p in Get-IgPodsJson) {
        $ready = @($p.status.conditions | Where-Object { $_.type -eq 'Ready' -and $_.status -eq 'True' }).Count -gt 0
        [pscustomobject]@{
            Componente = $p.metadata.labels.'app.kubernetes.io/name'
            Nodo       = if ($p.spec.nodeName) { $p.spec.nodeName } else { '(sin asignar)' }
            Ready      = $ready
            Terminando = [bool]$p.metadata.deletionTimestamp
        }
    }
    $filas | Group-Object Componente, Nodo | ForEach-Object {
        [pscustomobject]@{
            Componente = $_.Group[0].Componente
            Nodo       = $_.Group[0].Nodo
            Pods       = $_.Count
            Ready      = @($_.Group | Where-Object Ready).Count
            Terminando = @($_.Group | Where-Object Terminando).Count
        }
    } | Sort-Object Componente, Nodo | Format-Table -AutoSize
}

function Get-IgSondas {
    <# Por Pod: fase, Ready, reinicios, motivo y hora de la última terminación; después, los fallos de sondas. #>
    Assert-IgContexto
    $filas = foreach ($p in Get-IgPodsJson) {
        foreach ($c in @($p.status.containerStatuses)) {
            if (-not $c) { continue }
            $ult = $c.lastState.terminated
            [pscustomobject]@{
                Pod          = $p.metadata.name
                Contenedor   = $c.name
                Nodo         = $p.spec.nodeName
                Fase         = $p.status.phase
                Ready        = $c.ready
                Reinicios    = $c.restartCount
                UltimoMotivo = if ($ult) { "$($ult.reason) (exit $($ult.exitCode))" } else { '' }
                UltimoFin    = if ($ult) { $ult.finishedAt } else { '' }
                Esperando    = if ($c.state.waiting) { $c.state.waiting.reason } else { '' }
            }
        }
    }
    $filas | Format-Table -AutoSize
    Write-Host "`nFallos de sondas (eventos Unhealthy recientes):"
    Invoke-IgKubectl get events -n $script:IgNamespace --field-selector reason=Unhealthy --sort-by=.lastTimestamp
}

function Get-IgEventos {
    <# Eventos del namespace ordenados por tiempo; -SoloAvisos filtra los de tipo Warning. #>
    param([switch]$SoloAvisos)
    Assert-IgContexto
    $f = @()
    if ($SoloAvisos) { $f = @('--field-selector', 'type=Warning') }
    Invoke-IgKubectl get events -n $script:IgNamespace --sort-by=.lastTimestamp @f
}

function Get-IgLogs {
    <# Logs de todas las réplicas de un componente, con prefijo de Pod. -Anterior: los del contenedor que se reinició. #>
    param(
        [Parameter(Mandatory)][ValidateScript({
            (@($script:IgEtapas.Values | ForEach-Object { $_ }) -replace '^.*/', '') -contains $_ })][string]$Componente,
        [int]$Lineas = 100,
        [string]$Desde = '',
        [switch]$Anterior
    )
    Assert-IgContexto
    $a = @('logs', '-n', $script:IgNamespace, '-l', "app.kubernetes.io/name=$Componente", '--all-containers',
        '--prefix', "--tail=$Lineas", '--max-log-requests=6')
    if ($Desde) { $a += "--since=$Desde" }
    if ($Anterior) { $a += '--previous' }
    Invoke-IgKubectl @a
}

function Get-IgEndpoints {
    <# Direcciones listas y no listas detrás de cada Service (EndpointSlices). #>
    Assert-IgContexto
    $json = Invoke-IgKubectl get endpointslices -n $script:IgNamespace -o json | Out-String
    $filas = foreach ($s in ($json | ConvertFrom-Json).items) {
        $eps = @($s.endpoints)
        [pscustomobject]@{
            Service  = $s.metadata.labels.'kubernetes.io/service-name'
            Listos   = (@($eps | Where-Object { $_.conditions.ready -eq $true } | ForEach-Object { "$($_.addresses[0])@$($_.nodeName)" }) -join ' ')
            NoListos = (@($eps | Where-Object { $_.conditions.ready -ne $true } | ForEach-Object { "$($_.addresses[0])@$($_.nodeName)" }) -join ' ')
        }
    }
    $filas | Sort-Object Service | Format-Table -AutoSize -Wrap
}

function Get-IgRecursos {
    <# Consumo real (requiere metrics-server, incluido en K3s salvo que se desactive). #>
    Assert-IgContexto
    Invoke-IgKubectl top nodes
    Invoke-IgKubectl top pods -n $script:IgNamespace --containers
}

function Save-IgNodosJson {
    <# Guarda `kubectl get nodes -o json` en un archivo local para k8s/herramientas/capacidad.py. #>
    param([string]$Ruta = (Join-Path $env:TEMP 'insightful-nodos.json'))
    Assert-IgContexto
    Invoke-IgKubectl get nodes -o json | Out-File -FilePath $Ruta -Encoding utf8
    Write-Host "Guardado en $Ruta  ->  python k8s\herramientas\capacidad.py --nodos-json `"$Ruta`""
}

function Wait-IgRollout {
    <# Espera (solo observa) a que las cargas que añade una etapa terminen su despliegue. #>
    param([Parameter(Mandatory)][ValidateSet('0-base', '1-datos', '2-dominio', '3-hubs-workers', '4-gateways-frontend', '5-borde')][string]$Etapa,
        [int]$TimeoutSegundos = 600)
    Assert-IgContexto
    foreach ($d in $script:IgEtapas[$Etapa]) {
        Invoke-IgKubectl rollout status $d -n $script:IgNamespace "--timeout=${TimeoutSegundos}s"
    }
}

function Test-IgValidacionServidor {
    <# apply --dry-run=server (validación del API server, sin cambios) y diff contra lo desplegado. #>
    # -Perfil reducido: la misma etapa de k8s/perfiles/reducido/etapas (DESPLIEGUE-3-PCS.md). Wait-IgRollout sirve igual.
    param([Parameter(Mandatory)][ValidateSet('0-base', '1-datos', '2-dominio', '3-hubs-workers', '4-gateways-frontend', '5-borde')][string]$Etapa,
        [ValidateSet('completo', 'reducido')][string]$Perfil = 'completo')
    Assert-IgContexto
    $ruta = if ($Perfil -eq 'reducido') { Join-Path $script:IgRaiz "perfiles\reducido\etapas\$Etapa" } else { Join-Path $script:IgRaiz "etapas\$Etapa" }
    Invoke-IgKubectl apply -k $ruta --dry-run=server
    Write-Host "`n== kubectl diff (código 1 = hay diferencias, no es un error)"
    Invoke-IgKubectl diff -k $ruta
    Write-Host "diff terminó con código $LASTEXITCODE"
}

function Watch-IgEstado {
    <#
    Registra cada -Intervalo segundos el estado de nodos y Pods en un CSV, hasta Ctrl+C o -Duracion segundos.
    Pensado para dejarlo corriendo en otra ventana durante una prueba de recuperación.
    #>
    param([int]$Intervalo = 2, [int]$Duracion = 0,
        [string]$Archivo = (Join-Path $env:TEMP ("insightful-estado-{0:yyyyMMdd-HHmmss}.csv" -f (Get-Date))))
    Assert-IgContexto
    Write-Host "Registrando en $Archivo (Ctrl+C para parar)"
    $fin = if ($Duracion -gt 0) { (Get-Date).AddSeconds($Duracion) } else { [datetime]::MaxValue }
    while ((Get-Date) -lt $fin) {
        $t = (Get-Date).ToString('o')
        $nodos = (Invoke-IgKubectl get nodes -o json | Out-String | ConvertFrom-Json).items
        $filas = foreach ($n in $nodos) {
            $r = ($n.status.conditions | Where-Object type -eq 'Ready').status
            [pscustomobject]@{ Hora = $t; Tipo = 'nodo'; Nombre = $n.metadata.name; Nodo = $n.metadata.name
                Fase = "Ready=$r"; Ready = ($r -eq 'True'); Reinicios = ''; Terminando = '' }
        }
        $filas += foreach ($p in Get-IgPodsJson) {
            $c = @($p.status.containerStatuses)
            [pscustomobject]@{ Hora = $t; Tipo = 'pod'; Nombre = $p.metadata.name; Nodo = $p.spec.nodeName
                Fase = $p.status.phase
                Ready = @($p.status.conditions | Where-Object { $_.type -eq 'Ready' -and $_.status -eq 'True' }).Count -gt 0
                Reinicios = ($c | Measure-Object -Property restartCount -Sum).Sum
                Terminando = [bool]$p.metadata.deletionTimestamp }
        }
        $filas | Export-Csv -Path $Archivo -Append -NoTypeInformation -Encoding UTF8
        $listos = @($filas | Where-Object { $_.Tipo -eq 'pod' -and $_.Ready }).Count
        $total = @($filas | Where-Object { $_.Tipo -eq 'pod' }).Count
        Write-Host ("{0:HH:mm:ss}  Pods Ready {1}/{2}  Nodos: {3}" -f (Get-Date), $listos, $total,
            (($filas | Where-Object Tipo -eq 'nodo' | ForEach-Object { "$($_.Nombre)=$($_.Fase)" }) -join ' '))
        Start-Sleep -Seconds $Intervalo
    }
}

function Test-IgConectividad {
    <#
    Comprueba las NetworkPolicy SIN crear nada: usa los Pods de k8s/pruebas/conectividad (deben existir) y el Pod
    real del gateway. Resultado por par origen -> destino:
      LLEGA      hubo conexión TCP/HTTP (aunque la respuesta sea un error HTTP)
      TIMEOUT    sin respuesta: lo esperado cuando la NetworkPolicy bloquea
      RECHAZADA  conexión rechazada (normalmente el Service no tiene Endpoints listos): no concluyente
    #>
    Assert-IgContexto
    $destinos = [ordered]@{
        'api-gateway-component' = 8080; 'game-logic-component' = 8082; 'single-player-component' = 8083
        'multiplayer-component' = 8084; 'botcito-component' = 8086; 'botcito-analysis-component' = 8091
        'auth-component' = 8081; 'tutor-component' = 8085; 'profile-stats-component' = 8087; 'api-gateway-mobile' = 8090
        'frontend-component' = 80; 'rabbitmq' = 5672; 'mysql' = 3306; 'postgres-profile' = 5432
        'mongo-0.mongo-headless' = 27017; 'mongo-analysis-0.mongo-analysis-headless' = 27017
    }
    # origen -> destinos permitidos (los mismos llamadores que en compose.yaml)
    $permitidos = @{
        'prueba-sin-permiso'            = @()
        'prueba-como-reverse-proxy-web' = @('api-gateway-component', 'frontend-component')
        'prueba-como-analysis-worker'   = @('game-logic-component', 'botcito-analysis-component', 'rabbitmq',
            'mongo-analysis-0.mongo-analysis-headless')
        'api-gateway-component'         = @('game-logic-component', 'single-player-component', 'multiplayer-component', 'botcito-component',
            'auth-component', 'tutor-component', 'profile-stats-component')
    }
    $existentes = @(Invoke-IgKubectl get pods -n $script:IgNamespace -l insightfulgames.io/prueba=conectividad -o name) |
        ForEach-Object { $_ -replace '^pod/', '' }
    $res = foreach ($origen in $permitidos.Keys) {
        if ($origen -ne 'api-gateway-component' -and $existentes -notcontains $origen) {
            Write-Warning "Falta el Pod $origen (kubectl apply -k k8s/pruebas/conectividad)"; continue
        }
        foreach ($d in $destinos.Keys) {
            if ($d -eq $origen) { continue }
            $port = $destinos[$d]
            if ($origen -eq 'api-gateway-component') {
                # Sin comillas dobles en el código: Windows PowerShell 5.1 las rompe al pasarlas a un ejecutable.
                $py = "import socket,sys;s=socket.socket();s.settimeout(3);r=s.connect_ex((sys.argv[1],int(sys.argv[2])));print('LLEGA' if r==0 else ('RECHAZADA' if r==111 else 'TIMEOUT'))"
                $out = (Invoke-IgKubectl exec -n $script:IgNamespace deploy/api-gateway-component -c api-gateway -- python -c $py $d $port 2>&1 | ForEach-Object { "$_" }) -join ' '
            } else {
                $out = (Invoke-IgKubectl exec -n $script:IgNamespace $origen -- wget -q -O /dev/null -T 3 "http://${d}:${port}/health" 2>&1 | ForEach-Object { "$_" }) -join ' '
                # Las bases y RabbitMQ no hablan HTTP: cortar o contestar otra cosa también prueba que hubo conexión.
                if ($LASTEXITCODE -eq 0 -or $out -match 'server returned error|bad header|error getting response|reset by peer') { $out = 'LLEGA' }
                elseif ($out -match 'timed out') { $out = 'TIMEOUT' }
                elseif ($out -match 'refused') { $out = 'RECHAZADA' }
            }
            $obs = if ($out -match 'LLEGA') { 'LLEGA' } elseif ($out -match 'RECHAZADA') { 'RECHAZADA' } elseif ($out -match 'TIMEOUT') { 'TIMEOUT' } else { "ERROR: $out" }
            $esperado = if ($permitidos[$origen] -contains $d) { 'LLEGA' } else { 'TIMEOUT' }
            [pscustomobject]@{ Origen = $origen; Destino = "${d}:$port"; Esperado = $esperado; Observado = $obs
                Correcto = if ($obs -eq 'RECHAZADA') { 'no concluyente' } else { $obs -eq $esperado } }
        }
    }
    $res | Format-Table -AutoSize
}

Write-Host 'Funciones cargadas (solo lectura): Set-IgKubeconfig, Set-IgContexto, Test-IgConexion, Get-IgNodos,'
Write-Host '  Get-IgDistribucion, Get-IgSondas, Get-IgEventos, Get-IgLogs, Get-IgEndpoints, Get-IgRecursos,'
Write-Host '  Save-IgNodosJson, Test-IgValidacionServidor, Wait-IgRollout, Watch-IgEstado, Test-IgConectividad'
