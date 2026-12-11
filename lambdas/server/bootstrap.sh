#!/bin/bash
# =============================================================================
# Spawn Cloud - arranque de un servidor de Minecraft (Amazon Linux 2023, ARM)
#
# La Lambda "server-start" reemplaza los marcadores (por ejemplo, el de SERVER_ID)
# con los valores reales antes de lanzar la EC2.
# Este script:
#   1. Instala Java y descarga el server.jar oficial de Mojang, o instala Forge
#      y los mods del mundo (verificados con su sha512) si el mundo es de Forge.
#   2. Restaura el mundo del usuario (URL prefirmada; la instancia no lee S3).
#   3. Aplica la configuración del usuario (server.properties) y arranca
#      Minecraft con systemd. Después sincroniza operadores y lista blanca.
#   4. Programa: autosave cada 5 min y la métrica PlayerCount cada minuto.
#      Los guardados suben a sessions/<rol>:<instanceId>/, la única carpeta de S3
#      donde esta instancia puede escribir; el backend decide si entran.
#   5. Deja listo /opt/spawncloud/save-and-terminate.sh, que el backend ejecuta
#      por SSM para guardar el mundo y terminar la instancia.
#   6. Solo en modo económico (Spot): vigila el aviso de interrupción de AWS y
#      guarda el mundo en los 2 minutos que da antes de quitar la máquina.
# =============================================================================
set -euxo pipefail
exec > >(tee /var/log/spawncloud-bootstrap.log) 2>&1

SERVER_ID="__SERVER_ID__"
BUCKET="__BUCKET__"
REGION="__REGION__"
HEAP_MB="__HEAP_MB__"
MC_VERSION="__MC_VERSION__"
# Configuración de Minecraft del usuario: JSON en base64 (nunca se interpreta en bash)
SETTINGS_B64="__SETTINGS_B64__"

LOADER="__LOADER__"                 # vanilla | forge
FORGE_VERSION="__FORGE_VERSION__"
SESSION_PREFIX="__SESSION_PREFIX__"  # sessions/<id del rol>; se completa con :<instanceId>
MARKET="__MARKET__"                 # on-demand | spot
MC_DIR=/srv/minecraft
APP_DIR=/opt/spawncloud
export AWS_DEFAULT_REGION="$REGION"
set +x  # las URLs prefirmadas no deben quedar en el log
WORLD_URL="__WORLD_URL__"           # vacío si el mundo es nuevo
MODS_URL="__MODS_URL__"             # solo Forge
set -x
TOKEN=$(curl -fsS -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 300")
INSTANCE_ID=$(curl -fsS -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/instance-id)

# ---------------------------------------------------------------- paquetes ---
dnf install -y jq zstd tar python3

# --------------------------------------------- versión de Minecraft y Java ---
MANIFEST=$(curl -fsSL https://piston-meta.mojang.com/mc/game/version_manifest_v2.json)
if [ "$MC_VERSION" = "latest" ]; then
  MC_VERSION=$(echo "$MANIFEST" | jq -r '.latest.release')
fi
VERSION_URL=$(echo "$MANIFEST" | jq -r --arg v "$MC_VERSION" '.versions[] | select(.id==$v) | .url')
VERSION_JSON=$(curl -fsSL "$VERSION_URL")
JAVA_MAJOR=$(echo "$VERSION_JSON" | jq -r '.javaVersion.majorVersion // 21')
SERVER_URL=$(echo "$VERSION_JSON" | jq -r '.downloads.server.url')
SERVER_SHA1=$(echo "$VERSION_JSON" | jq -r '.downloads.server.sha1')

# Amazon Corretto: el Java de AWS, optimizado para Graviton.
# Versiones viejas de Minecraft piden Java 8, cuyo paquete se llama distinto.
if [ "$JAVA_MAJOR" = "8" ]; then
  JAVA_PKG="java-1.8.0-amazon-corretto-headless"
else
  JAVA_PKG="java-${JAVA_MAJOR}-amazon-corretto-headless"
fi
JAVA_BIN=/usr/bin/java
if ! dnf install -y "$JAVA_PKG"; then
  # Plan B: si el sistema no tiene ese paquete (p. ej. Java 25 para Minecraft 26.x),
  # se descarga Corretto directo de Amazon.
  curl -fsSL -o /tmp/jdk.tar.gz \
    "https://corretto.aws/downloads/latest/amazon-corretto-${JAVA_MAJOR}-aarch64-linux-jdk.tar.gz"
  mkdir -p /opt/java
  tar -xzf /tmp/jdk.tar.gz -C /opt/java --strip-components=1
  rm -f /tmp/jdk.tar.gz
  JAVA_BIN=/opt/java/bin/java
fi
"$JAVA_BIN" -version

id minecraft &>/dev/null || useradd --system --home "$MC_DIR" --shell /sbin/nologin minecraft
mkdir -p "$MC_DIR" "$APP_DIR"

# ------------------------------------------------------- restaurar mundo ---
# Si el mundo existe y no se puede descargar, se aborta: arrancar con un mundo
# vacío y guardarlo encima del bueno sería peor que no arrancar
if [ -n "$WORLD_URL" ]; then
  set +x
  curl -fsSL --retry 5 --retry-all-errors -o /tmp/world.tar.zst "$WORLD_URL"
  set -x
  tar -I zstd -xf /tmp/world.tar.zst -C "$MC_DIR"
  rm -f /tmp/world.tar.zst
  echo "Mundo restaurado"
else
  echo "Mundo nuevo: Minecraft lo generará"
fi

if [ "$LOADER" = "forge" ]; then
  # ------------------------------------------------------------- Forge ---
  # El instalador baja Minecraft y las librerías de Forge y deja run.sh,
  # user_jvm_args.txt y libraries/.../unix_args.txt (Forge 1.17 o más nuevo)
  FORGE_FULL="${MC_VERSION}-${FORGE_VERSION}"
  curl -fsSL --retry 5 -o /tmp/forge-installer.jar \
    "https://maven.minecraftforge.net/net/minecraftforge/forge/${FORGE_FULL}/forge-${FORGE_FULL}-installer.jar"
  (cd "$MC_DIR" && "$JAVA_BIN" -jar /tmp/forge-installer.jar --installServer)
  rm -f /tmp/forge-installer.jar "$MC_DIR"/forge-*-installer.jar.log
  test -f "$MC_DIR/libraries/net/minecraftforge/forge/${FORGE_FULL}/unix_args.txt"
  printf -- '-Xms%sM\n-Xmx%sM\n-XX:+UseG1GC\n' "$HEAP_MB" "$HEAP_MB" > "$MC_DIR/user_jvm_args.txt"
  MC_CMD="${JAVA_BIN} @user_jvm_args.txt @libraries/net/minecraftforge/forge/${FORGE_FULL}/unix_args.txt nogui"

  # Mods: solo los de la lista del mundo, cada uno verificado con su sha512
  rm -rf "$MC_DIR/mods" && mkdir -p "$MC_DIR/mods"
  set +x
  curl -fsSL --retry 5 -o "$APP_DIR/mods.json" "$MODS_URL"
  set -x
  python3 - "$APP_DIR/mods.json" "$MC_DIR/mods" <<'EOF'
import hashlib, json, re, sys, urllib.request
mods, folder = json.load(open(sys.argv[1])), sys.argv[2]
for m in mods:
    name = m["fileName"]
    if not re.fullmatch(r"[A-Za-z0-9._+\-]{1,120}\.jar", name) or not m["url"].startswith("https://cdn.modrinth.com/"):
        sys.exit(f"Mod con datos inválidos: {name!r}")
    data = urllib.request.urlopen(urllib.request.Request(m["url"], headers={"User-Agent": "spawncloud/1.0"}), timeout=60).read()
    if hashlib.sha512(data).hexdigest() != m["sha512"]:
        sys.exit(f"{name}: el archivo no coincide con su sha512")
    open(f"{folder}/{name}", "wb").write(data)
    print("mod", name)
print(len(mods), "mods instalados")
EOF
else
  # ------------------------------------------------------- server.jar ---
  curl -fsSL -o "$MC_DIR/server.jar" "$SERVER_URL"
  echo "${SERVER_SHA1}  $MC_DIR/server.jar" | sha1sum -c -   # verifica que no esté corrupto
  MC_CMD="${JAVA_BIN} -Xms${HEAP_MB}M -Xmx${HEAP_MB}M -XX:+UseG1GC -jar server.jar nogui"
fi

# --------------------------------------------------------- configuración ---
RCON_PASSWORD=$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')
echo "eula=true" > "$MC_DIR/eula.txt"
echo "$SETTINGS_B64" | base64 -d > "$APP_DIR/settings.json"
chmod 600 "$APP_DIR/settings.json"

# Aplica la configuración del usuario sobre el server.properties guardado:
# reemplaza solo las llaves que manda Spawn Cloud y conserva las demás.
cat > "$APP_DIR/apply-settings.py" <<'EOF'
#!/usr/bin/env python3
import json, os, sys
mc_dir, settings_file = sys.argv[1], sys.argv[2]
props = json.load(open(settings_file))["properties"]
path = os.path.join(mc_dir, "server.properties")
kept = []
if os.path.exists(path):
    for line in open(path, encoding="latin-1"):
        key = line.split("=", 1)[0].strip()
        if line.lstrip().startswith("#") or key not in props:
            kept.append(line.rstrip("\n"))
with open(path, "w", encoding="latin-1") as f:
    f.write("\n".join(kept + [f"{k}={v}" for k, v in props.items()]) + "\n")
print(f"server.properties: {len(props)} opciones aplicadas")
EOF
python3 "$APP_DIR/apply-settings.py" "$MC_DIR" "$APP_DIR/settings.json"
# RCON solo escucha dentro de la instancia (el security group no abre su puerto)
sed -i '/^enable-rcon=/d;/^rcon.password=/d;/^rcon.port=/d;/^broadcast-rcon-to-ops=/d' "$MC_DIR/server.properties"
cat >> "$MC_DIR/server.properties" <<EOF
enable-rcon=true
rcon.password=${RCON_PASSWORD}
rcon.port=25575
broadcast-rcon-to-ops=false
EOF

cat > "$APP_DIR/env" <<EOF
SERVER_ID=${SERVER_ID}
BUCKET=${BUCKET}
SESSION_PREFIX=${SESSION_PREFIX}
INSTANCE_ID=${INSTANCE_ID}
MC_DIR=${MC_DIR}
RCON_PASSWORD=${RCON_PASSWORD}
AWS_DEFAULT_REGION=${REGION}
EOF
chmod 600 "$APP_DIR/env"

# ------------------------------------------------ cliente RCON (Python) ---
cat > "$APP_DIR/rcon.py" <<'EOF'
#!/usr/bin/env python3
"""Cliente RCON mínimo: rcon.py "comando" -> imprime la respuesta."""
import os, socket, struct, sys

def packet(req_id, ptype, body):
    data = struct.pack("<ii", req_id, ptype) + body.encode() + b"\x00\x00"
    return struct.pack("<i", len(data)) + data

def read(sock):
    size = struct.unpack("<i", sock.recv(4))[0]
    data = b""
    while len(data) < size:
        data += sock.recv(size - len(data))
    req_id, _ = struct.unpack("<ii", data[:8])
    return req_id, data[8:-2].decode(errors="replace")

with socket.create_connection(("127.0.0.1", 25575), timeout=10) as s:
    s.sendall(packet(1, 3, os.environ["RCON_PASSWORD"]))
    if read(s)[0] == -1:
        sys.exit("RCON: contraseña incorrecta")
    s.sendall(packet(2, 2, " ".join(sys.argv[1:])))
    print(read(s)[1])
EOF
chmod 700 "$APP_DIR/rcon.py"

cat > "$APP_DIR/rcon" <<'EOF'
#!/bin/bash
set -a; source /opt/spawncloud/env; set +a
exec /opt/spawncloud/rcon.py "$@"
EOF
chmod 700 "$APP_DIR/rcon"

# ------------------------- operadores y lista blanca (por RCON al arrancar) ---
# Se aplican con comandos de Minecraft (op/deop, whitelist add/remove) porque
# el servidor resuelve el UUID de cada nombre. Quita a quien ya no esté en la lista.
cat > "$APP_DIR/sync-lists.py" <<'EOF'
#!/usr/bin/env python3
import json, os, subprocess, time
APP, MC = "/opt/spawncloud", os.environ.get("MC_DIR", "/srv/minecraft")
wanted = json.load(open(f"{APP}/settings.json"))

def rcon(cmd):
    return subprocess.run([f"{APP}/rcon", cmd], capture_output=True, text=True, timeout=30)

def current(file):
    try:
        return {e["name"].lower(): e["name"] for e in json.load(open(os.path.join(MC, file)))}
    except (OSError, ValueError, KeyError, TypeError):
        return {}

for _ in range(240):                       # hasta 20 min (Forge con muchos mods tarda)
    if rcon("list").returncode == 0:
        break
    time.sleep(5)
else:
    raise SystemExit("Minecraft no respondió por RCON")

for key, file, add, remove in (("ops", "ops.json", "op", "deop"),
                               ("whitelist", "whitelist.json", "whitelist add", "whitelist remove")):
    want = {n.lower(): n for n in wanted.get(key, [])}
    have = current(file)
    for low, name in have.items():
        if low not in want:
            print(remove, name, rcon(f"{remove} {name}").stdout.strip())
    for low, name in want.items():
        if low not in have:
            print(add, name, rcon(f"{add} {name}").stdout.strip())
rcon("whitelist reload")
EOF
chmod 700 "$APP_DIR/sync-lists.py"

# -------------------------------- guardar mundo en S3 (autosave y final) ---
# Uso: save-world.sh [--final]
#   sin --final: guarda en caliente (save-off -> comprimir -> save-on)
#   con --final: el servidor ya está detenido; solo comprime y sube
cat > "$APP_DIR/save-world.sh" <<'EOF'
#!/bin/bash
set -euo pipefail
set -a; source /opt/spawncloud/env; set +a
exec 9>/run/spawncloud-save.lock
flock 9   # nunca dos guardados al mismo tiempo

TMP=/tmp/world-upload.tar.zst
if [ "${1:-}" != "--final" ]; then
  /opt/spawncloud/rcon "save-off"
  /opt/spawncloud/rcon "save-all flush"
  sleep 2
fi
cd "$MC_DIR"
WORLDS=$(ls -d world world_nether world_the_end 2>/dev/null || true)
if [ -n "$WORLDS" ]; then
  # config/ y defaultconfigs/ son la configuración de los mods (solo existen con Forge)
  EXTRA=$(ls -d server.properties ops.json whitelist.json banned-players.json banned-ips.json config defaultconfigs 2>/dev/null || true)
  tar -I 'zstd -T0 -3' -cf "$TMP" $WORLDS $EXTRA
fi
if [ "${1:-}" != "--final" ]; then
  /opt/spawncloud/rcon "save-on"
fi
[ -f "$TMP" ] || { echo "No hay mundo que guardar"; exit 0; }

# Verificar que el archivo no esté corrupto ANTES de reemplazar el bueno
zstd -t -q "$TMP"
tar -I zstd -tf "$TMP" > /dev/null

# La instancia no puede escribir el mundo directo: sube a su carpeta de sesión y
# el backend (world_saved) lo acepta solo si cabe en el almacenamiento del usuario.
# El nombre lleva la hora en ms para que el backend descarte guardados viejos.
# ".final" = la partida terminó bien: solo ese reemplaza el mundo principal; los
# autoguardados van al slot de seguridad.
SUFFIX=""
[ "${1:-}" = "--final" ] && SUFFIX=".final"
UPLOAD="${SESSION_PREFIX}:${INSTANCE_ID}/$(date +%s%3N)${SUFFIX}.tar.zst"
aws s3 cp "$TMP" "s3://${BUCKET}/${UPLOAD}" --only-show-errors
rm -f "$TMP"
echo "Mundo enviado a s3://${BUCKET}/${UPLOAD}"
EOF
chmod 700 "$APP_DIR/save-world.sh"

# ------------------------- guardar y terminar (lo ejecuta el backend) ---
cat > "$APP_DIR/save-and-terminate.sh" <<'EOF'
#!/bin/bash
# Único camino de salida: detener Minecraft -> guardar mundo -> apagar.
# El apagado del sistema TERMINA la instancia (shutdown behavior = terminate).
set -uo pipefail
/opt/spawncloud/rcon "say El servidor se apagará en 10 segundos. ¡Tu mundo se guardará!" || true
sleep 10
systemctl stop minecraft-metrics.timer spawncloud-autosave.timer || true
systemctl stop minecraft            # ExecStop manda "stop" por RCON y espera
/opt/spawncloud/save-world.sh --final || /opt/spawncloud/save-world.sh --final
shutdown -h now
EOF
chmod 700 "$APP_DIR/save-and-terminate.sh"

# ------------------------- interrupción Spot (solo modo económico) ---
# AWS avisa 2 minutos antes en la metadata (spot/instance-action). Sin pausa de
# cortesía: detener Minecraft, guardar y apagar. Si Minecraft aún no había abierto
# el mundo no hay nada nuevo que guardar y se apaga directo.
cat > "$APP_DIR/spot-watch.sh" <<'EOF'
#!/bin/bash
set -uo pipefail
while true; do
  TOKEN=$(curl -fsS -X PUT http://169.254.169.254/latest/api/token \
          -H "X-aws-ec2-metadata-token-ttl-seconds: 60" 2>/dev/null || true)
  if curl -fsS -o /dev/null -H "X-aws-ec2-metadata-token: $TOKEN" \
       http://169.254.169.254/latest/meta-data/spot/instance-action 2>/dev/null; then
    break
  fi
  sleep 5
done
echo "Aviso de interrupción Spot: guardando"
systemctl stop spawncloud-boot-watch.service spawncloud-alive.timer minecraft-metrics.timer spawncloud-autosave.timer || true
if /opt/spawncloud/rcon "list" >/dev/null 2>&1; then
  /opt/spawncloud/rcon "say La capacidad de este servidor ya no esta disponible: guardando tu mundo y apagando." || true
  systemctl stop minecraft
  /opt/spawncloud/save-world.sh --final || /opt/spawncloud/save-world.sh --final
else
  systemctl stop minecraft || true
fi
shutdown -h now
EOF
chmod 700 "$APP_DIR/spot-watch.sh"

# ---------------------------------- métrica PlayerCount para CloudWatch ---
cat > "$APP_DIR/publish-players.sh" <<'EOF'
#!/bin/bash
# Publica cuántos jugadores hay (lo usa la alarma de inactividad). Si Minecraft no
# responde, no publica nada; los colgados los detecta ServerAlive (alive.sh).
set -euo pipefail
set -a; source /opt/spawncloud/env; set +a
OUT=$(/opt/spawncloud/rcon "list") || exit 0
PLAYERS=$(echo "$OUT" | grep -oE 'There are [0-9]+' | grep -oE '[0-9]+' || true)
[ -n "$PLAYERS" ] || exit 0
TOKEN=$(curl -fsS -X PUT http://169.254.169.254/latest/api/token -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
INSTANCE_ID=$(curl -fsS -H "X-aws-ec2-metadata-token: $TOKEN" http://169.254.169.254/latest/meta-data/instance-id)
aws cloudwatch put-metric-data --namespace SpawnCloud --metric-name PlayerCount \
  --dimensions InstanceId="$INSTANCE_ID" --value "$PLAYERS" --unit Count
EOF
chmod 700 "$APP_DIR/publish-players.sh"

# ------------------------------------------- arranque y salud de Minecraft ---
# ServerAlive=1 solo cuando Minecraft responde por RCON (Java vivo no basta: un Forge
# con mods rotos puede quedarse reiniciando). La página muestra "listo" hasta entonces.
cat > "$APP_DIR/put-metric.sh" <<'EOF'
#!/bin/bash
# put-metric.sh NOMBRE VALOR
set -euo pipefail
set -a; source /opt/spawncloud/env; set +a
aws cloudwatch put-metric-data --namespace SpawnCloud --metric-name "$1" \
  --dimensions InstanceId="$INSTANCE_ID" --value "$2" --unit Count
EOF
chmod 700 "$APP_DIR/put-metric.sh"

cat > "$APP_DIR/alive.sh" <<'EOF'
#!/bin/bash
# Cada 5 min: si Minecraft responde, avisa que sigue vivo; si no, se queda callado
/opt/spawncloud/rcon "list" >/dev/null 2>&1 || exit 0
exec /opt/spawncloud/put-metric.sh ServerAlive 1
EOF
chmod 700 "$APP_DIR/alive.sh"

cat > "$APP_DIR/boot-watch.py" <<'EOF'
#!/usr/bin/env python3
"""Vigila el arranque: ServerAlive en cuanto Minecraft responde, o BootFailed con el motivo.

Códigos de BootFailed (los traduce servers_common.BOOT_FAIL_REASONS):
1 faltan dependencias, 2 mods incompatibles o repetidos, 3 sin memoria, 4 otro, 5 tiempo agotado.
"""
import glob, os, re, subprocess, time
APP, MC = "/opt/spawncloud", os.environ.get("MC_DIR", "/srv/minecraft")
PATTERNS = [
    (1, r"Missing or unsupported mandatory dependencies|MissingModsException|Missing mods|requires .{1,80} or above"
        r"|Unbound values in registry|Unknown registry key"),
    (2, r"[Ii]ncompatible mod set|is incompatible with|DuplicateModsFoundException|Found duplicate mods"),
    (3, r"OutOfMemoryError"),
]

# Errores tras los que Minecraft ya no arranca pero Java sigue vivo (systemd lo ve "active"):
# p. ej. un mod cuyos datos de mundo usan otro mod que falta. Sin esto se esperaban 25 min
FATAL = re.compile(r"Registry loading errors|Unbound values in registry|Failed to load datapacks"
                   r"|Failed to start the minecraft server|Encountered an unexpected exception")

def fatal_in_log():
    try:
        with open(os.path.join(MC, "logs", "latest.log"), errors="replace") as f:
            return bool(FATAL.search(f.read()[-2000000:]))
    except OSError:
        return False

def sh(*cmd):
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=60)

def reason():
    files = [os.path.join(MC, "logs", "latest.log")] + sorted(glob.glob(os.path.join(MC, "crash-reports", "*.txt")))[-1:]
    text = ""
    for f in files:
        try:
            text += open(f, errors="replace").read()[-300000:]
        except OSError:
            pass
    return next((code for code, pat in PATTERNS if re.search(pat, text)), 4)

deadline = time.time() + 25 * 60
while time.time() < deadline:
    if sh(f"{APP}/rcon", "list").returncode == 0:
        sh(f"{APP}/put-metric.sh", "ServerAlive", "1")
        raise SystemExit(0)
    # Un Forge que truena al cargar mods sale con error y systemd lo reinicia en bucle:
    # dos caídas seguidas = no va a arrancar
    # (o sale con código 0 y se queda detenido: Restart=on-failure ya no lo levanta)
    restarts = sh("systemctl", "show", "-p", "NRestarts", "--value", "minecraft").stdout.strip()
    state = sh("systemctl", "show", "-p", "ActiveState", "--value", "minecraft").stdout.strip()
    if int(restarts or 0) >= 2 or state in ("failed", "inactive") or fatal_in_log():
        code = reason()
        sh("systemctl", "stop", "minecraft")
        sh(f"{APP}/put-metric.sh", "BootFailed", str(code))
        raise SystemExit(f"Minecraft no arrancó (código {code})")
    time.sleep(5)
sh(f"{APP}/put-metric.sh", "BootFailed", "5")
EOF
chmod 700 "$APP_DIR/boot-watch.py"

chown -R minecraft:minecraft "$MC_DIR"

# --------------------------------------------------------------- systemd ---
cat > /etc/systemd/system/minecraft.service <<EOF
[Unit]
Description=Minecraft (Spawn Cloud)
After=network-online.target

[Service]
User=minecraft
WorkingDirectory=${MC_DIR}
ExecStart=${MC_CMD}
ExecStop=+/opt/spawncloud/rcon stop
TimeoutStopSec=120
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/spawncloud-lists.service <<'EOF'
[Unit]
Description=Operadores y lista blanca del usuario
After=minecraft.service
Requires=minecraft.service
[Service]
Type=oneshot
EnvironmentFile=/opt/spawncloud/env
ExecStart=/opt/spawncloud/sync-lists.py
EOF

cat > /etc/systemd/system/spawncloud-autosave.service <<'EOF'
[Unit]
Description=Autosave del mundo a S3
[Service]
Type=oneshot
ExecStart=/opt/spawncloud/save-world.sh
EOF
cat > /etc/systemd/system/spawncloud-autosave.timer <<'EOF'
[Unit]
Description=Autosave cada 5 minutos (las copias automáticas pueden ir cada 5)
[Timer]
OnBootSec=5min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF

cat > /etc/systemd/system/minecraft-metrics.service <<'EOF'
[Unit]
Description=Publicar PlayerCount en CloudWatch
[Service]
Type=oneshot
ExecStart=/opt/spawncloud/publish-players.sh
EOF
cat > /etc/systemd/system/minecraft-metrics.timer <<'EOF'
[Unit]
Description=PlayerCount cada minuto
[Timer]
OnBootSec=2min
OnUnitActiveSec=1min
[Install]
WantedBy=timers.target
EOF

cat > /etc/systemd/system/spawncloud-boot-watch.service <<'EOF'
[Unit]
Description=Vigila que Minecraft termine de arrancar
After=minecraft.service
[Service]
Type=oneshot
EnvironmentFile=/opt/spawncloud/env
ExecStart=/opt/spawncloud/boot-watch.py
TimeoutStartSec=30min
EOF

cat > /etc/systemd/system/spawncloud-alive.service <<'EOF'
[Unit]
Description=Publicar ServerAlive si Minecraft responde
[Service]
Type=oneshot
ExecStart=/opt/spawncloud/alive.sh
EOF
cat > /etc/systemd/system/spawncloud-alive.timer <<'EOF'
[Unit]
Description=ServerAlive cada 5 minutos
[Timer]
OnBootSec=5min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
EOF

cat > /etc/systemd/system/spawncloud-spot-watch.service <<'EOF'
[Unit]
Description=Guardar el mundo si AWS reclama la instancia Spot
[Service]
Type=simple
ExecStart=/opt/spawncloud/spot-watch.sh
EOF

systemctl daemon-reload
if [ "$MARKET" = "spot" ]; then
  systemctl start --no-block spawncloud-spot-watch.service
fi
systemctl enable --now minecraft.service spawncloud-autosave.timer minecraft-metrics.timer spawncloud-alive.timer
systemctl start --no-block spawncloud-lists.service spawncloud-boot-watch.service
echo "Bootstrap terminado"
