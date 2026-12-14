# Pruebas de rendimiento

- **K3s.** Use [el ensayo del balanceador](load-balancer/README.md) para comparar réplicas del gateway.
- **Game Logic.** Use [el ensayo de throttling](throttling/README.md) para comparar el servicio con y sin protección de capacidad.
- **Compose.** Use [el entorno local](../docs/archive/compose-prototipo-3.md) y los escenarios de este directorio.

En PowerShell, con Docker activo, k6 y Python con `psutil` instalados:

```powershell
.\performance\ejecutar.ps1 -Pruebas humo,carga
```

Los [resúmenes históricos](resultados/) corresponden a Compose. Registre el perfil, las imágenes y los recursos de la máquina al guardar una ejecución nueva.
