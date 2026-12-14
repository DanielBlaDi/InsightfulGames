# Imágenes del clúster

Las referencias de la aplicación se fijan en [Kustomize](transformaciones/kustomization.yaml). Use etiquetas de revisión para las imágenes propias y conserve los digests de las externas.

Después de generar el perfil, compruebe el registro:

```bash
python3 -B k8s/herramientas/verificar_imagenes.py "$IG_RENDER_DIR/5-borde.yaml"
```

Para obtener solo la lista local, añada `--listar`. El comprobador requiere Skopeo para consultar Docker Hub.

## 5. Descargar desde el clúster

Para imágenes privadas, cree en el namespace de la aplicación un Secret de registro llamado `dockerhub`. Si ya dispone de un archivo de autenticación con permiso de lectura, introdúzcalo como ruta privada:

```bash
read -r -p 'Ruta del archivo privado de autenticación del registro: ' IG_REGISTRY_AUTH
kubectl -n insightfulgames create secret generic dockerhub \
  --type=kubernetes.io/dockerconfigjson \
  --from-file=.dockerconfigjson="$IG_REGISTRY_AUTH"
```

Si necesita publicar nuevas imágenes, el [script de publicación](herramientas/publicar_imagenes.sh) muestra el plan y requiere indicar expresamente la publicación. Actualice las etiquetas, renderice de nuevo el perfil y verifique las referencias antes de desplegar.
