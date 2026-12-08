<#
.SYNOPSIS
  Prepara y levanta Insightful Games en un solo paso (Windows). Uso normal: doble clic en iniciar.cmd, o
  .\iniciar.cmd desde una terminal en la raíz del repositorio.

.DESCRIPTION
  1. Comprueba que Docker responda; si Docker Desktop está cerrado, lo abre y espera.
  2. Instala mkcert si falta (winget) e instala su CA en Windows: la primera vez Windows pide confirmar con un
     cuadro, hay que pulsar «Sí». Genera el certificado público de desarrollo en certs\edge y copia el
     certificado de la CA (solo el público) a certs\ca-desarrollo.crt.
  3. Con un contenedor de un solo uso (no hace falta Python): completa .env sin cambiar ningún valor que ya
     tenga, genera las contraseñas que falten y crea los certificados internos (WAF -> reverse proxy).
  4. docker compose up -d --build --wait
  Se puede repetir sin miedo, por ejemplo después de un git pull: no borra ni cambia nada que ya exista.

.PARAMETER IpLan
  IP (o nombre) del PC en la red local, para entrar desde un teléfono u otro equipo. Se agrega al certificado
  y a WS_ALLOWED_ORIGINS. Ej.: .\iniciar.cmd -IpLan 192.168.0.14

.PARAMETER SinArrancar
  Solo prepara .env y certificados; no levanta los contenedores.

.PARAMETER RenovarCertificado
  Vuelve a generar certs\edge (por ejemplo, si se reinstaló mkcert o el certificado se copió de otro PC).
#>
param(
  [string[]]$IpLan = @(),
  [switch]$SinArrancar,
  [switch]$RenovarCertificado
)
# 'Continue': en Windows PowerShell 5.1 lo que docker y mkcert escriben en stderr no debe cortar el script;
# cada paso revisa $LASTEXITCODE.
$ErrorActionPreference = 'Continue'
$codificacionAnterior = [Console]::OutputEncoding
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8   # lo que imprime el contenedor llega en UTF-8

function Write-Paso([string]$Texto) { Write-Host "`n==> $Texto" -ForegroundColor Cyan }

function Test-DobleClic {
  # Con doble clic, el Explorador abre "cmd /c iniciar.cmd", y la ventana se cerraría sin dejar leer el
  # resultado. Un cmd abierto a mano no lleva /c, y desde PowerShell el padre de cmd no es el Explorador.
  try {
    $yo = Get-CimInstance Win32_Process -Filter "ProcessId=$PID"
    $cmd = Get-CimInstance Win32_Process -Filter "ProcessId=$($yo.ParentProcessId)"
    if ($cmd.Name -ne 'cmd.exe' -or $cmd.CommandLine -notmatch '\s/c\s') { return $false }
    return (Get-Process -Id $cmd.ParentProcessId -ErrorAction Stop).ProcessName -eq 'explorer'
  } catch { return $false }
}

function Exit-Iniciar([int]$Codigo) {
  [Console]::OutputEncoding = $codificacionAnterior
  if (Test-DobleClic) { Read-Host "`nPulsa Enter para cerrar" | Out-Null }
  exit $Codigo
}

function Stop-ConError([string]$Texto) {
  Write-Host "`n$Texto" -ForegroundColor Red
  Exit-Iniciar 1
}

function Get-RutaReal([string]$Ruta) {
  # Docker Compose distingue mayúsculas en las rutas de los montajes: con "d:\insightfulgames" en vez de
  # "D:\InsightfulGames" recrearía todos los contenedores. Se usa la ruta con las mayúsculas reales.
  $dir = Get-Item -LiteralPath $Ruta
  $nombres = New-Object System.Collections.Generic.List[string]
  while ($dir.Parent) {
    $nombres.Insert(0, ($dir.Parent.GetDirectories($dir.Name) | Select-Object -First 1).Name)
    $dir = $dir.Parent
  }
  $unidad = $dir.FullName.ToUpper()
  if ($nombres.Count -eq 0) { return $unidad }
  return Join-Path $unidad ($nombres -join '\')
}

function Test-Docker {
  docker info --format '{{.ServerVersion}}' 2>$null | Out-Null
  return $LASTEXITCODE -eq 0
}

function Find-DockerDesktop {
  $candidatos = @("$env:ProgramFiles\Docker\Docker\Docker Desktop.exe")
  $cli = Get-Command docker -ErrorAction SilentlyContinue
  # docker.exe está en <instalación>\resources\bin
  if ($cli) { $candidatos += Join-Path (Split-Path (Split-Path (Split-Path $cli.Source))) 'Docker Desktop.exe' }
  foreach ($c in $candidatos) { if (Test-Path -LiteralPath $c) { return $c } }
  return $null
}

function Find-Mkcert {
  $cmd = Get-Command mkcert -ErrorAction SilentlyContinue
  if ($cmd) { return $cmd.Source }
  # Recién instalado con winget, esta sesión aún no tiene el PATH nuevo
  $enlace = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links\mkcert.exe'
  if (Test-Path -LiteralPath $enlace) { return $enlace }
  $paquete = Get-ChildItem (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages') -Filter mkcert.exe -Recurse -ErrorAction SilentlyContinue |
    Select-Object -First 1
  if ($paquete) { return $paquete.FullName }
  return $null
}

function Get-ValorEnv([string]$Clave, [string]$Defecto) {
  $linea = Select-String -LiteralPath '.env' -Pattern "^$Clave=(.*)$" -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($linea) {
    $valor = $linea.Matches[0].Groups[1].Value.Trim()
    if ($valor) { return $valor }
  }
  return $Defecto
}

$raiz = Get-RutaReal $PSScriptRoot
Set-Location -LiteralPath $raiz
# Desde iniciar.cmd, "-IpLan a,b" llega como un solo texto
$IpLan = @($IpLan | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })

# ---------------------------------------------------------------- 1. Docker
Write-Paso 'Docker'
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Stop-ConError 'No se encontró Docker. Instala Docker Desktop (https://www.docker.com/products/docker-desktop/), ábrelo y vuelve a ejecutar iniciar.'
}
if (-not (Test-Docker)) {
  $desktop = Find-DockerDesktop
  if (-not $desktop) { Stop-ConError 'Docker no responde. Abre Docker Desktop, espera a que diga "Engine running" y vuelve a ejecutar iniciar.' }
  Write-Host 'Docker Desktop está cerrado: abriéndolo (puede tardar un par de minutos)...'
  Start-Process -FilePath $desktop
  $limite = (Get-Date).AddMinutes(4)
  while (-not (Test-Docker)) {
    if ((Get-Date) -gt $limite) { Stop-ConError 'Docker Desktop no terminó de arrancar. Espera a que diga "Engine running" y vuelve a ejecutar iniciar.' }
    Start-Sleep -Seconds 3
  }
}
docker compose version 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) { Stop-ConError 'Falta Docker Compose v2 ("docker compose"). Actualiza Docker Desktop.' }
Write-Host 'Docker responde.'

# ---------------------------------------------------------------- 2. Certificado público (mkcert)
Write-Paso 'Certificado HTTPS de desarrollo (mkcert)'
$mkcert = Find-Mkcert
if (-not $mkcert) {
  if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
    Stop-ConError 'Falta mkcert y no hay winget para instalarlo. Descarga mkcert-*-windows-amd64.exe de https://github.com/FiloSottile/mkcert/releases, renómbralo a mkcert.exe, ponlo en una carpeta del PATH y vuelve a ejecutar iniciar.'
  }
  Write-Host 'Instalando mkcert con winget...'
  winget install --id FiloSottile.mkcert -e --accept-source-agreements --accept-package-agreements
  $mkcert = Find-Mkcert
  if (-not $mkcert) { Stop-ConError 'No se pudo instalar mkcert con winget. Cierra esta ventana, abre otra y vuelve a ejecutar iniciar.' }
}
Write-Host 'Instalando la CA de desarrollo en Windows. Si aparece un aviso de seguridad, pulsa «Sí» (solo la primera vez).'
& $mkcert -install
if ($LASTEXITCODE -ne 0) { Stop-ConError 'mkcert -install falló. Si rechazaste el aviso de Windows, vuelve a ejecutar iniciar y pulsa «Sí».' }

$caOrigen = Join-Path ((& $mkcert -CAROOT) | Select-Object -First 1).Trim() 'rootCA.pem'
if (-not (Test-Path -LiteralPath $caOrigen)) { Stop-ConError "No se encontró la CA de mkcert en $caOrigen." }
New-Item -ItemType Directory -Force 'certs\edge' | Out-Null
$caDestino = 'certs\ca-desarrollo.crt'
# Si la CA de mkcert cambió (se reinstaló), el certificado anterior ya no sirve
$caCambio = (Test-Path -LiteralPath $caDestino) -and ((Get-FileHash -LiteralPath $caOrigen).Hash -ne (Get-FileHash -LiteralPath $caDestino).Hash)
Copy-Item -LiteralPath $caOrigen -Destination $caDestino -Force   # solo el certificado público, nunca rootCA-key.pem

$nombres = @('localhost', '127.0.0.1', '::1', '10.0.2.2') + $IpLan   # 10.0.2.2 = este PC visto desde el emulador
$archivoNombres = 'certs\edge\nombres.txt'
$nombresDeseados = $nombres -join ' '
$falta = -not ((Test-Path 'certs\edge\tls.crt') -and (Test-Path 'certs\edge\tls.key'))
$ipNueva = ($IpLan.Count -gt 0) -and (-not (Test-Path $archivoNombres) -or (Get-Content $archivoNombres -Raw).Trim() -ne $nombresDeseados)
if ($falta -or $ipNueva -or $caCambio -or $RenovarCertificado) {
  & $mkcert -cert-file 'certs\edge\tls.crt' -key-file 'certs\edge\tls.key' @nombres
  if ($LASTEXITCODE -ne 0) { Stop-ConError 'mkcert no pudo generar el certificado en certs\edge.' }
  Set-Content -LiteralPath $archivoNombres -Value $nombresDeseados -Encoding ascii
} else {
  Write-Host 'certs\edge ya existe: no se toca (usa -RenovarCertificado para regenerarlo).'
}

# ---------------------------------------------------------------- 3. .env y certificados internos
$proyecto = $env:COMPOSE_PROJECT_NAME
if (-not $proyecto) {
  $linea = Select-String -LiteralPath 'compose.yaml' -Pattern '^name:\s*(\S+)' | Select-Object -First 1
  $proyecto = if ($linea) { $linea.Matches[0].Groups[1].Value } else { (Split-Path $raiz -Leaf).ToLower() }
}
if (-not (Test-Path '.env')) {
  $volumenes = @(docker volume ls -q --filter "label=com.docker.compose.project=$proyecto")
  if ($volumenes.Count -gt 0) {
    Stop-ConError ("No hay .env, pero ya existen datos de las bases de '$proyecto' ($($volumenes.Count) volúmenes). " +
      "Un .env nuevo tendría otras contraseñas y las bases no aceptarían la conexión.`n" +
      "  - Si tienes tu .env anterior, ponlo de nuevo en la raíz y vuelve a ejecutar iniciar.`n" +
      "  - Si esos datos NO te importan, bórralos (se pierden usuarios y partidas) y vuelve a ejecutar iniciar:`n" +
      "      docker volume rm $($volumenes -join ' ')")
  }
}

Write-Paso '.env y certificados internos (contenedor de un solo uso; la primera vez tarda un minuto)'
docker build -q -t insightfulgames-preparar -f scripts/Dockerfile.preparar scripts | Out-Null
if ($LASTEXITCODE -ne 0) { Stop-ConError 'No se pudo construir scripts/Dockerfile.preparar (¿hay conexión a internet?).' }
$argumentos = @()
foreach ($ip in $IpLan) { $argumentos += @('--ip-lan', $ip) }
docker run --rm -v "$($raiz):/repo" -w /repo insightfulgames-preparar python scripts/preparar_entorno.py @argumentos
if ($LASTEXITCODE -ne 0) { Exit-Iniciar $LASTEXITCODE }

if ($SinArrancar) {
  Write-Host "`nListo: .env y certificados preparados. Para levantar: docker compose up -d --build --wait" -ForegroundColor Green
  Exit-Iniciar 0
}

# ---------------------------------------------------------------- 4. Imágenes y contenedores
Write-Paso 'Construyendo las imágenes (la primera vez, o después de un pull con cambios, tarda varios minutos)'
docker compose build
if ($LASTEXITCODE -ne 0) {
  # Con poca RAM, construir todas a la vez agota el tiempo de BuildKit ("context deadline exceeded"):
  # se reintenta de a una. La caché conserva lo que ya se construyó.
  Write-Host "`nLa construcción en paralelo falló (suele ser falta de memoria). Reintentando de a una imagen..." -ForegroundColor Yellow
  foreach ($servicio in @(docker compose config --services)) {
    Write-Host "  - $servicio"
    docker compose build $servicio
    if ($LASTEXITCODE -ne 0) { Stop-ConError "No se pudo construir '$servicio'. El error está arriba; si dice 'context deadline exceeded', cierra programas para liberar memoria y vuelve a ejecutar iniciar." }
  }
}

Write-Paso 'Levantando los contenedores'
# En la primera instalación las bases tardan minutos en inicializarse y algunos servicios (o RabbitMQ) fallan el
# primer arranque y se recuperan al reiniciarse, pero Compose se rinde en cuanto ve una dependencia "unhealthy".
# Cada intento nuevo arranca lo que ya tiene sus dependencias listas.
# Se reintenta hasta 15 minutos en total: en un equipo con poca RAM, MySQL puede tardar 5 minutos en inicializarse.
$limite = (Get-Date).AddMinutes(15)
docker compose up -d --wait --wait-timeout 600
while ($LASTEXITCODE -ne 0 -and (Get-Date) -lt $limite) {
  Write-Host "`nAlgún servicio todavía no está listo (en la primera instalación es normal: las bases se están inicializando). Reintentando en 15 s..." -ForegroundColor Yellow
  Start-Sleep -Seconds 15
  docker compose up -d --wait --wait-timeout 600
}
if ($LASTEXITCODE -ne 0) {
  docker compose ps -a --format 'table {{.Service}}\t{{.Status}}'
  Stop-ConError 'Algún servicio no quedó listo (arriba, el que no dice healthy o Up). Mira por qué con: docker compose logs --tail 80 <servicio>'
}

$puertoWeb = Get-ValorEnv 'FRONTEND_HTTPS_PORT' '8443'
$puertoMovil = Get-ValorEnv 'MOBILE_HTTPS_PORT' '8444'
$web = if ($puertoWeb -eq '443') { 'https://localhost' } else { "https://localhost:$puertoWeb" }
Write-Host "`nListo. Insightful Games está corriendo:" -ForegroundColor Green
Write-Host "  Web:          $web"
Write-Host "  App Android:  abre mobile\ en Android Studio y pulsa Run (el emulador usa https://10.0.2.2:$puertoMovil/)"
foreach ($ip in $IpLan) { Write-Host "  Otro equipo:  https://$($ip):$puertoWeb  (teléfono: https://$($ip):$puertoMovil/)" }
Write-Host '  Registros:    docker compose logs -f <servicio>'
Write-Host '  Detener:      docker compose down   (los datos se conservan)'
Exit-Iniciar 0
