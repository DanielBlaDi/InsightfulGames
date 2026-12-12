FROM maven:3.9-eclipse-temurin-21@sha256:99e61abcff91a9b1333463bd8451fb18495d6eba9250ac66a338b518f8278320 AS build
WORKDIR /app
COPY pom.xml .
RUN mvn -B -q dependency:go-offline
COPY src ./src
RUN mvn -B -DskipTests package

FROM eclipse-temurin:21-jre@sha256:29a28010cbba870b62ada5c495c258393aef8476c9ba886059de4901024bbd6b
WORKDIR /app
COPY --from=build /app/target/profile-stats-component-0.0.1-SNAPSHOT.jar app.jar
# UID numérico: Kubernetes solo puede comprobar runAsNonRoot si no es un nombre.
USER 10001:10001
EXPOSE 8087
ENTRYPOINT ["java", "-jar", "app.jar"]
