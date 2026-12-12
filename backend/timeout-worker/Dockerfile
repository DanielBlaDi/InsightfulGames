FROM eclipse-temurin:21-jdk@sha256:a23dfdaf46f0fed2a5332565fe504fc02cfe0149ca68f6a58722ab96020cf68d AS build
WORKDIR /app
COPY . .
RUN chmod +x gradlew && ./gradlew bootJar --no-daemon

FROM eclipse-temurin:21-jre@sha256:29a28010cbba870b62ada5c495c258393aef8476c9ba886059de4901024bbd6b
WORKDIR /app
COPY --from=build /app/build/libs/timeout-worker.jar app.jar
COPY --chmod=755 docker/timeout-worker /app/timeout-worker
# Puerto de la ficha técnica (contrato, 18.1). El valor real lo fija la variable PORT.
# UID numérico: Kubernetes solo puede comprobar runAsNonRoot si no es un nombre.
USER 10001:10001
EXPOSE 8088
ENTRYPOINT ["/app/timeout-worker"]
