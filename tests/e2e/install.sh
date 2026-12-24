#!/bin/sh
# Belay in containers, installed the way the README says: compose.yaml of this checkout, one service, a drill and an update.
# Needs Docker and root, and uses /srv/apps and /var/lib/belay: only for a throwaway machine.
set -eu
cd "$(dirname "$0")/../.."
image=$(sed -n 's/^ *image: *//p' compose.yaml | sort -u)
docker build -q -t "$image" .
app=/srv/apps/hello
try=$(mktemp -d)

mkdir -p $app/html
echo hello > $app/html/index.html
cat > $app/compose.yaml <<'END'
services:
  web:
    image: nginx:1.28.0-alpine
    ports: ["127.0.0.1:8099:80"]
    volumes: ["./html:/usr/share/nginx/html"]
END
docker compose -f $app/compose.yaml up -d --wait

cp compose.yaml "$try"
cat > "$try/belay.yml" <<'END'
services:
  hello:
    title: Hello
    dir: /srv/apps/hello
    update: [web]
    tag: "{v}-alpine"
    only: '^1\.28\.'
    data: [./html]
    check: { url: "http://127.0.0.1:8099/", contains: hello }
END
cd "$try"
docker compose up -d --wait
sleep 3

ask() { docker exec belay-web python3 -c "import os; from belay import api; print(api.call(os.environ['BELAY_SOCKET'], 'overview')['ok'])"; }
says() { echo "$1" | grep -q "$2" || { echo "expected '$2' in: $1"; docker logs belay-engine; exit 1; }; }

docker exec belay-engine belay config
[ -n "$(docker exec belay-web belay setup-code)" ]
says "$(ask)" True
docker restart belay-engine
sleep 4
says "$(ask)" True # the page finds the engine again

docker exec belay-engine belay adopt hello
docker exec belay-engine belay update hello
status=$(docker exec belay-engine belay status)
echo "$status"
says "$status" current
running=$(docker inspect hello-web-1 --format '{{.Config.Image}}')
says "$running" "nginx:1.28.[1-9]"
says "$(curl -fsS http://127.0.0.1:8099/)" hello
says "$(docker ps -a --format '{{.Names}}' | sort | tr '\n' ' ')" "^belay-engine belay-web hello-web-1 $"
echo "the install of the README works"
