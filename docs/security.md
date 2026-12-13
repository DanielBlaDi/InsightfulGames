# Seguridad

El acceso pasa por un WAF y un proxy inverso por canal. El navegador usa HTTPS y WSS en el puerto web. Android usa HTTPS en su entrada. Los NodePorts se restringen a Tailscale.

- El WAF termina TLS y aplica OWASP CRS. Para reenviar tráfico al proxy, verifica su certificado con la CA interna.
- El proxy elimina el `X-User-Id` aportado por el cliente. El gateway identifica al usuario con el JWT.
- Las [NetworkPolicies](../k8s/comun/networkpolicy.yaml) deniegan el tráfico entre Pods por defecto. La configuración habilita DNS y permite los accesos que necesita cada componente.
- El proxy limita registro e inicio de sesión por IP. La cuota autenticada por usuario y operación queda pendiente para el gateway web replicado.

Restrinja el acceso a los kubeconfigs, archivos `.env` y claves privadas. Para comprobar el despliegue, pruebe TLS y WSS por el borde, y verifique que un Pod sin permisos no alcance los servicios internos. [Acceso y certificados](../k8s/ACCESO.md) · [Pruebas](testing-performance.md)
