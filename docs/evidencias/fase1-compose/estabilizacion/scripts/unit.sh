#!/bin/bash
# Suites automáticas en contenedores desechables, sobre una copia del árbol. Uso: unit.sh <copia> <salida> <cache>
SRC=$1; OUT=$2; C=$3; U=$(id -u):$(id -g)
docker network create f1-unit >/dev/null 2>&1
docker run -d --rm --name f1-mongo --network f1-unit mongo:7 >/dev/null
docker run -d --rm --name f1-rabbit --network f1-unit rabbitmq:3.13-management >/dev/null
until docker logs f1-rabbit 2>&1 | grep -q "Server startup complete"; do sleep 2; done
run(){ n=$1; shift; s=$(date +%s); timeout 900 docker run --rm --network f1-unit -e HOME=/tmp/h "$@" > $OUT/$n.log 2>&1; echo "$n exit=$? $(( $(date +%s)-s ))s"; }
run game-logic   -u $U -e GRADLE_USER_HOME=/c -e MONGO_TEST_URL=mongodb://f1-mongo:27017/gl_test -v $C/gradle:/c -v $SRC/backend/GameLogic:/w -w /w eclipse-temurin:21-jdk sh -c 'chmod +x gradlew; ./gradlew test --no-daemon --console=plain'
run timeout-worker -u $U -e GRADLE_USER_HOME=/c -v $C/gradle:/c -v $SRC/backend/timeout-worker:/w -w /w eclipse-temurin:21-jdk sh -c 'chmod +x gradlew; ./gradlew test --no-daemon --console=plain'
for j in GameService auth-component profile-stats-component; do
run $j -u $U -v $C/m2:/c -v $SRC/backend/$j:/w -w /w maven:3.9-eclipse-temurin-21 mvn -q -B -Dmaven.repo.local=/c -Dsurefire.printSummary=true test; done
run multiplayer -e GOCACHE=/c/b -e GOPATH=/c/p -v $C/go:/c -v $SRC/backend/multiplayer-component:/w -w /w golang:1.24-alpine sh -c 'go vet ./... && go test -count=1 -v ./...'
run multiplayer-race -e GOCACHE=/c/b -e GOPATH=/c/p -v $C/go:/c -v $SRC/backend/multiplayer-component:/w -w /w golang:1.24 go test -race -count=1 ./...
py(){ n=$1; img=$2; d=$3; shift 3; run $n -v $C/pip:/tmp/h/.cache/pip -v $SRC/backend:/b -w /b/$d "$@" $img sh -c 'pip install -q --root-user-action=ignore -r requirements-dev.txt && python -m pytest -q -rs -p no:cacheprovider'; }
py tutor python:3.12-slim-bookworm tutor-component
py analysis-worker python:3.12-slim-bookworm analysis-worker -e MONGO_TEST_URL=mongodb://f1-mongo:27017 -e RABBITMQ_TEST_URL=amqp://guest:guest@f1-rabbit:5672 -e RABBITMQ_MANAGEMENT_URL=http://f1-rabbit:15672
py gateway-web python:3.10-slim api-gateway
py gateway-movil python:3.12-slim api-gateway-mobile
py botcito python:3.12-slim-bookworm botcito-component
run frontend -u $U -v $SRC/frontend:/w -w /w node:22-alpine sh -c 'npm ci --no-audit --no-fund && npm test'
run validador-proxy -v $SRC:/r -w /r python:3.12-slim sh -c 'pip install -q --root-user-action=ignore crossplane pyyaml && python backend/reverse-proxy/secure-channel/validar_config.py'
docker stop f1-mongo f1-rabbit >/dev/null; docker network rm f1-unit >/dev/null
