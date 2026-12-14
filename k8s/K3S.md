# K3s desde el equipo operador

La [guía de despliegue](../docs/deployment.md) contiene los pasos de instalación y los comandos Bash. [Pruebas](../docs/testing-performance.md) recoge los procedimientos de conectividad y recuperación. Los resultados del laboratorio local se conservan en [K3d](../docs/evidencias/fase2-k3d/README.md).

## Acceso desde PowerShell

Instale `kubectl` y solicite un kubeconfig con los permisos de su tarea. El archivo debe usar la dirección del servidor accesible desde su equipo y una CA de confianza. Conserve el archivo fuera del repositorio.

```powershell
winget install -e --id Kubernetes.kubectl
$env:KUBECONFIG = Read-Host 'Ruta del kubeconfig privado'
kubectl config current-context
kubectl get nodes -o wide
```

Para consultar un clúster remoto ejecute los comandos de `kubectl` con el mismo contexto. Abra una terminal Bash en el equipo operador para ejecutar los scripts `.sh` del proyecto. El módulo [k3s.ps1](herramientas/k3s.ps1) agrupa consultas y tareas desde Windows.

## Dimensionar los perfiles

Desde la raíz del repositorio:

```bash
python3 -B k8s/herramientas/capacidad.py --nodo 4,8Gi --nodo 4,8Gi --nodo 4,8Gi
```

Cambie las cifras de CPU y RAM por las disponibles en cada nodo. Compruebe también la [capacidad de disco y los volúmenes](DATOS.md#3-almacenamiento).
