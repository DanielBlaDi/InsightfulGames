S=/tmp/claude-1000/s/398507512293/scratchpad
t0=$(date +%s.%N); el(){ python3 -c "import time;print(f'{time.time()-$t0:6.1f}s')"; }
ready(){ curl -s -m 40 -o /dev/null -w '%{http_code} en %{time_total}s' http://10.20.3.12:8081/ready; }
login(){ curl -s -m 60 --cacert $S/cli/edge.crt -w ' -> %{http_code} en %{time_total}s' -H 'Content-Type: application/json' -d '{"username":"noexiste123","password":"clave-segura-123"}' https://localhost:8443/api/auth/login; }
espera_ready(){ for i in $(seq 600); do [ "$(curl -s -m 3 -o /dev/null -w '%{http_code}' http://10.20.3.12:8081/ready)" = 200 ] && return 0; sleep 0.5; done; return 1; }
date; echo "base: ready=$(ready) login=$(login)"
echo "== A. Auth arranca sin MySQL"; docker stop auth-component mysql-db >/dev/null; echo "$(el) ambos parados"; docker start auth-component >/dev/null; echo "$(el) Auth arrancado; MySQL parado"
ant=; fin=$(( $(date +%s)+80 )); while [ $(date +%s) -lt $fin ]; do a=$(docker inspect -f '{{.State.Status}} reinicios={{.RestartCount}} exit={{.State.ExitCode}} salud={{.State.Health.Status}}' auth-component); [ "$a" != "$ant" ] && echo "$(el) $a"; ant=$a; sleep 0.3; done
docker start mysql-db >/dev/null; echo "$(el) MySQL arrancado"; until docker exec mysql-db sh -c 'mysqladmin ping -h127.0.0.1 -uroot -p"$MYSQL_ROOT_PASSWORD" --silent' >/dev/null 2>&1; do sleep 0.5; done; echo "$(el) MySQL responde"
espera_ready && echo "$(el) Auth /ready 200 $(docker inspect -f 'reinicios={{.RestartCount}}' auth-component)"; echo "login=$(login)"
echo "== B. MySQL cae con Auth en marcha"; p=$(docker inspect -f '{{.State.StartedAt}}' auth-component); docker stop mysql-db >/dev/null; echo "$(el) MySQL parado"
echo "login durante la caída=$(login)"; echo "$(el) ready=$(ready)"; sleep 20; echo "$(el) salud=$(docker inspect -f '{{.State.Health.Status}} reinicios={{.RestartCount}}' auth-component)"
docker start mysql-db >/dev/null; echo "$(el) MySQL arrancado"; until docker exec mysql-db sh -c 'mysqladmin ping -h127.0.0.1 -uroot -p"$MYSQL_ROOT_PASSWORD" --silent' >/dev/null 2>&1; do sleep 0.5; done; echo "$(el) MySQL responde"
espera_ready && echo "$(el) Auth /ready 200"; [ "$p" = "$(docker inspect -f '{{.State.StartedAt}}' auth-component)" ] && echo "mismo proceso: no se reinició"; echo "login=$(login)"; date
