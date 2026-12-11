# Spawn Cloud

### Tu servidor de Minecraft en minutos, pagado con CoDi desde la app de tu banco. Sin tarjeta. Sin configurar nada.

**Demo:** https://spawncloud.buildersitsh.com · **Hackatón México 2026 (pey)** · AWS CDK + Python

Spawn Cloud convierte "quiero un servidor de Minecraft para jugar con mis amigos" en tres clics:
recargas saldo con **CoDi**, eliges tu mundo y presionas **Encender**. En unos minutos tienes la
dirección para conectarte. Pagas solo los minutos que juegas, el servidor se apaga solo cuando nadie
está conectado y tu mundo queda guardado en la nube. Si quieres mods, un **agente de IA** te arma un
modpack completo, con todas sus dependencias resueltas, a partir de una frase.

![Arquitectura de Spawn Cloud](docs/arquitectura.png)

---

## Paga con CoDi, sin tarjeta

Todo en Spawn Cloud se paga con **un solo saldo que se recarga con CoDi**: las horas de servidor, los GB
extra de almacenamiento y los modpacks con IA. No hay otra forma de pagar, y no hace falta.

### Por qué CoDi y no tarjeta
- **Sin datos de tarjeta.** El usuario nunca escribe un número de tarjeta en la página. Recarga desde la
  app de su banco, igual que una transferencia. No guardamos ni tocamos datos bancarios.
- **Ideal para niños y adolescentes.** Un chico de 12 años no tiene tarjeta de crédito, pero puede pedirle
  a su papá o a su mamá: "¿me recargas $50 para el servidor?". El adulto escanea el QR (o acepta el cobro
  que le llega al celular) desde su banco y listo. **El saldo prepagado es un límite de gasto natural**:
  el servidor nunca gasta más de lo que se recargó y no hay cargos sorpresa a fin de mes.
- **Inmediato, todos los días a cualquier hora.** CoDi liquida en segundos. El saldo aparece en la
  página casi al momento de pagar.
- **Montos pequeños.** Desde **$10.00MXN**. Con el modo económico eso alcanza para 8 horas de juego.

### Dos formas de pagar, en la web y en Discord
| Método | Cómo funciona | API de pey |
|---|---|---|
| **Código QR** | Se muestra en la página y **también llega por correo** (por si cierras la pestaña). Lo escaneas con la app del banco. | `POST /codi/qr` |
| **Número de celular** | La solicitud de cobro llega directo a la app bancaria de ese número: solo tocas "Aceptar". | `POST /codi/pn` |

En Discord: `/recargar monto:50` (QR como imagen) o `/recargar monto:50 metodo:Número de celular`.

### Una integración con CoDi a prueba de fallas
- **Webhooks firmados** (`codi.qr.payment_received` y `codi.pn.payment_received`), verificados con
  Standard Webhooks y con tolerancia de tiempo contra reenvíos.
- **Nunca se acredita dos veces:** cada pago se registra con una escritura condicional por `transactionId`
  dentro de una transacción de DynamoDB, aunque el webhook llegue repetido o junto con la conciliación.
- **Nunca se pierde un pago:** si un webhook no llega, una **conciliadora** (EventBridge Scheduler, cada
  10 min) le pregunta a pey por los cobros pendientes y acredita lo que falte.
- **Sin cobros duplicados por doble clic:** botón bloqueado mientras se crea el cobro + enfriamiento
  de 15 s por usuario en el backend (escritura condicional).
- **Anti abuso del cobro al celular:** el número solo cambia una vez cada 24 h y hay máximo 5 cobros al
  celular por día, para que nadie use la plataforma para mandar cobros a números ajenos.
- **La llave de pey vive en Secrets Manager**, nunca en el código ni en el navegador.
- **Correo con el QR vía DynamoDB Streams:** cada cobro nuevo por QR dispara un correo (SES) sin hacer
  esperar al usuario.
- **Probado con pagos reales en producción.**

Detalle técnico completo: [Cómo funcionan las recargas](#cómo-funcionan-las-recargas).

---

## Para cualquier jugador, con o sin experiencia

### El problema
Tener un servidor de Minecraft propio hoy significa:
1. **Pagar una mensualidad** aunque nadie juegue la mitad del mes.
2. **Tener tarjeta de crédito**, que la mayoría de quienes juegan (niños y adolescentes) no tiene.
3. **Saber de servidores:** puertos, Java, memoria, Forge, versiones, y sobre todo **mods que dependen
   de otros mods**, donde una versión equivocada tumba el servidor.

### La solución: máxima abstracción de la complejidad
**Técnicamente no tienes que configurar nada del servidor.**
- **Encender es elegir:** mundo, plan y listo. La versión de Minecraft, Java, Forge, la memoria, el
  firewall y los respaldos los resuelve la plataforma.
- **Mods sin dolor de cabeza:** el agente de IA arma un modpack desde una frase ("magia con dragones y
  castillos") y entrega **las dependencias ya resueltas y verificadas** (versiones estables, mods
  compatibles entre sí, solo mods populares). Los jugadores descargan un `.mrpack` que se abre con un
  clic en Modrinth App.
- **Configuración con plantillas:** dificultad, modo de juego, lista blanca y administradores, con
  formularios en español, sin editar archivos.
- **Nada que vigilar:** se apaga solo si nadie juega (5 a 60 min), avisa si el arranque falla y por qué
  (por ejemplo, "faltan dependencias"), guarda el mundo cada 5 minutos y hace copias de seguridad.
- **Tu mundo es tuyo y persiste:** queda en la nube entre sesiones; enciendes cuando quieras y sigues
  donde te quedaste.

### Para todo tipo de usuario
| Usuario | Lo que obtiene |
|---|---|
| **Niños y adolescentes** | Su propio servidor para jugar con amigos, sin tarjeta y sin saber de servidores. Un adulto recarga con CoDi y el saldo es el límite de gasto. |
| **Papás y mamás** | Control total del gasto (prepago), pagan desde su banco sin compartir datos de tarjeta, y el servidor se apaga solo para no gastar de más. |
| **Adultos que juegan con su grupo** | Servidor en minutos para una noche de juego, pagando solo esas horas. |
| **Jugadores avanzados y administradores** | Forge, mods de Modrinth, versiones específicas, plantillas, copias de seguridad y **control desde Discord** sin abrir la página. |

### Dos planes, ambos persistentes
| | **Estable** | **Económico** |
|---|---|---|
| Básico (4 GB RAM) | $2.50MXN/h | **$1.25MXN/h** |
| Medio (8 GB RAM) | $5.00MXN/h | **$2.50MXN/h** |
| Alto (16 GB RAM) | $7.50MXN/h | **$3.75MXN/h** |
| Interrupciones | Nunca | Pocas veces; tu mundo se guarda antes de apagar |
| Mundo guardado en la nube | Sí | Sí |

El **modo económico** se hizo precisamente para quien busca algo **más accesible**: cuesta la mitad
usando capacidad ociosa disponible. Si esa capacidad deja de estar disponible, el servidor avisa en el
chat, **guarda el mundo** y se apaga; vuelves a encender cuando quieras. Los dos modos guardan tu mundo
de forma persistente.

**Además:** 1 GB gratis para mundos y copias, y modpacks con IA desde $2.50MXN (solo se cobran si salen bien).

---

## Lo que hace distinto a Spawn Cloud

- **Un agente de IA que arma modpacks de verdad.** Claude en Amazon Bedrock con herramientas
  (`search_mods`, `add_mod`, `remove_mod`, `finish`). **El modelo propone; el código decide:** descargas
  mínimas, solo versiones estables, compatibilidad en los dos sentidos, nada solo-cliente y dependencias
  leídas del propio `.jar` (no solo de Modrinth). Cobra por tamaño entregado y solo si sale bien.
- **Bot de Discord**, donde ya vive la comunidad gamer: `/encender`, `/estado`, `/apagar`, `/recargar` y
  `/saldo` con autocompletado de mundos, plantillas y versiones. Más rápido para usuarios avanzados.
- **Taxímetro por minuto** con apagado por inactividad que cuenta desde el arranque.
- **Slot de seguridad:** el mundo principal solo cambia cuando la partida termina bien; si algo falla,
  puedes **recuperar la partida** desde su último autoguardado.
- **Guardrails:** filtro propio + Amazon Bedrock Guardrails contra inyección de instrucciones, groserías y
  contenido sexual, pensado para un público joven.
- **Diseño retro tipo videojuego** en la página y en los correos, responsivo para celular.

---

## Ingeniería y arquitectura cloud

**Todo el sistema es código.** Un solo `cdk deploy` (AWS CDK en Python) crea ~280 recursos de AWS:
red, cómputo, datos, seguridad, correo, IA y monitoreo. Todo es **serverless** salvo el servidor de juego,
una EC2 que solo existe mientras alguien juega.

### Servicios y por qué
| Capa | Servicios | Decisión de diseño |
|---|---|---|
| Sitio | CloudFront + S3 + Route 53 + ACM + **WAF** | Dominio propio con HTTPS, plan de precio fijo de CloudFront, WAF con límite por IP |
| Identidad | **Cognito** (login administrado en tema oscuro) | Autorizador JWT en API Gateway; ninguna Lambda confía en el cliente |
| API | **API Gateway HTTP API** + más de 20 **Lambdas en Python** (ARM) | Una Lambda por área; capa compartida con la lógica común |
| Datos | **DynamoDB** (diseño de una sola tabla) + **Streams** | Saldos, servidores, mundos, recargas y trabajos de IA; índices dispersos; transacciones y escrituras condicionales |
| Juego | **EC2 Graviton** (bajo demanda o **Spot con EC2 Fleet**) + **S3** | Instancia efímera; el mundo vive en S3; sin SSH (solo SSM) |
| Eventos | **EventBridge** (reglas y Scheduler) | Taxímetro cada minuto, copias, conciliación de pagos, renovación de almacenamiento, avisos de EC2 y de Spot |
| Monitoreo | **CloudWatch** (métricas propias `PlayerCount`, `ServerAlive`, `BootFailed`) | Detecta arranques fallidos y servidores colgados |
| IA | **Amazon Bedrock** (Claude) + **Bedrock Guardrails** | Agente con herramientas; reglas aplicadas en código |
| Correo | **SES** | Plantillas propias, QR incrustado |
| Secretos | **Secrets Manager** | Llave de pey y secreto del webhook |
| Resiliencia | **AWS FIS** | Simulacro real de interrupción Spot para probar el guardado |

### Principios de ingeniería
- **Dinero exacto:** centavos enteros, transacciones de DynamoDB, idempotencia por `transactionId`,
  saldo que nunca queda negativo, y cobros con bloqueo optimista para que dos ejecuciones no cobren el
  mismo minuto.
- **Seguridad por capas:** WAF; JWT; IAM de mínimo privilegio (cada servidor solo puede escribir en su
  propia carpeta de S3, con la variable `${aws:userid}`); URLs prefirmadas de 1 hora; mods verificados
  por SHA-512; firewall solo con el puerto 25565; errores sin detalles internos; guardrails de IA.
- **Costo mínimo:** todo pago por uso, Graviton, Spot a mitad de precio, servidores que no existen si nadie
  juega, filtros de eventos para no invocar Lambdas de más.
- **Confiabilidad:** conciliación de pagos, reintentos acotados, detección de arranque real por RCON,
  latido cada 5 minutos, guardado de emergencia en 2 minutos ante una interrupción Spot.
- **Calidad:** más de **600 pruebas automáticas** que simulan AWS (moto), pey, Modrinth, Bedrock y Discord.

---

# Guía técnica

## Qué despliega el stack

El stack `SpawnCloudWeb` crea todo con CDK:

- **S3 (privado) + CloudFront** con tu **dominio propio** y HTTPS (certificado de ACM).
- **Registros DNS en Route 53** que apuntan tu dominio a CloudFront.
- **Cognito User Pool** sin grupos, con la **página de login administrada** de Cognito.
  Al iniciar sesión, Cognito regresa al usuario a tu sitio.
- **API Gateway (HTTP API) + Lambda en Python** protegida con un authorizer JWT de Cognito.
- **Mundos y copias de seguridad:** hasta 5 mundos por usuario, copias manuales y automáticas (de 5 a 60 minutos;
  se guarda la más reciente), 1 GB gratis y GB adicionales prepagados ($2.00MXN por GB por 30 días), con avisos por correo (SES).
- **Modpacks con IA:** un agente (Claude Haiku 5.5 en Bedrock) arma modpacks de Forge de hasta 15, 30 o 45 mods.
- **Servidores de Minecraft bajo demanda:** EC2 Graviton que se enciende desde la web, cobra por
  minuto del saldo, guarda el mundo en S3 y se apaga sola por inactividad o saldo agotado.
- **Recargas de saldo con CoDi (pey):** `POST /recargas`, `GET /recargas` (historial),
  `GET /recargas/{id}`, `GET /saldo` y el webhook `POST /webhooks/pey`, con **DynamoDB** para saldos y recargas, más una **Lambda conciliadora**
  que EventBridge Scheduler ejecuta cada 10 minutos como red de seguridad.
- Sube la **página de prueba** (`frontend/`) al bucket y genera `config.json` con los valores del deploy.
- **WAF** con 4 reglas (reglas comunes de AWS, IPs con mala reputación, entradas maliciosas conocidas
  y límite de 1000 peticiones por IP cada 5 minutos).
- **Plan de precio fijo Free de CloudFront ($0/mes)**, que cubre CloudFront, el WAF y la zona de
  Route 53 de tu dominio, sin cobros por excedente.

### Requisitos del plan Free

- Tu cuenta **no puede estar en el plan gratuito de AWS** (el "Free Tier"/"Free plan" de cuentas nuevas).
  Si tu cuenta es de ese tipo, el deploy falla en `CloudFrontFreePlan`. Cámbiala a plan de pago
  en la consola de Billing (conservas tus créditos) o borra el recurso `CloudFrontFreePlan` del stack
  para usar pago por uso.
- Límites del plan Free: 1 M de peticiones y 100 GB al mes, máximo 5 reglas de WAF,
  50 registros DNS en la zona y 3 planes Free por cuenta. Si te pasas, no te cobran:
  AWS te avisa y puede bajar el rendimiento.
- El WAF no se puede quitar de la distribución mientras esté en el plan.

Todo se despliega en **us-east-1** (CloudFront solo acepta certificados de esa región).
Los comandos son para **CMD de Windows**.

---

## Cómo funciona

Spawn Cloud renta servidores de Minecraft: Java Edition **por hora**. El usuario recarga saldo con
**CoDi** (pey), crea mundos, arma modpacks (a mano o con IA) y enciende un servidor que se cobra por minuto
y se apaga solo cuando nadie juega.

### El recorrido de punta a punta

1. **Entrar.** La página (S3 + CloudFront) manda al usuario al login administrado de Cognito (PKCE).
   Cognito regresa un token JWT que la página manda en cada llamada a la API.
2. **Recargar.** `POST /recargas` crea un cobro CoDi en pey y la página muestra el QR. El usuario paga desde
   la app de su banco; pey avisa por webhook y el saldo se acredita. Si el webhook se pierde, la conciliación
   (cada 10 min) lo detecta.
3. **Crear un mundo.** Vanilla o Forge (con versión fija). Opcionalmente desde un modpack.
4. **Armar un modpack con IA (opcional).** El usuario describe lo que quiere; el agente busca en Modrinth y
   propone mods; el código valida cada uno y agrega sus dependencias. Se cobra solo si sale bien.
5. **Encender.** `server-start` revisa saldo, crea la EC2 con el *user data* (`bootstrap.sh`), firma URLs
   de 1 hora para el mundo y los mods. En **modo estable** la EC2 es bajo demanda; en **modo económico**
   es Spot (mitad de precio) pedida con EC2 Fleet, y si no hay capacidad no enciende.
6. **Jugar.** La instancia instala Java, Minecraft (y Forge + mods), aplica la plantilla y abre el puerto 25565.
   Cada minuto publica cuántos jugadores hay; cada 5 minutos guarda el mundo en `sessions/` de S3.
   `world-saved` revisa que quepa y lo copia a `worlds/`. El taxímetro cobra cada minuto desde que la
   EC2 está `running`, arranque incluido.
7. **Apagar.** Por botón, por inactividad (la revisa el taxímetro; el arranque cuenta) o por saldo agotado: se guarda el mundo
   por SSM, se termina la instancia y `server-ec2-events` hace el cobro final con la hora exacta.

### Componentes

**Infraestructura (CDK)**

| Componente | Archivo | Qué hace |
|---|---|---|
| App de CDK | `app.py` | Crea el stack `SpawnCloudWeb` en us-east-1 |
| Stack | `spawncloud/web_stack.py` | Define todo: sitio, login, API, Lambdas, tabla, buckets, EC2, horarios y permisos |
| Configuración | `cdk.json` | Dominio, zona de Route 53, correo de SES, montos de recarga y modelo de Bedrock |

**Sitio y login**

| Componente | Servicio | Qué hace |
|---|---|---|
| Página | S3 + CloudFront + WAF | Sirve `frontend/` con dominio propio y HTTPS; WAF con 4 reglas |
| Dominio | Route 53 + ACM | Registros DNS y certificado del sitio |
| Login | Cognito (login administrado, tema oscuro) | Cuentas, códigos de verificación y tokens JWT |
| Correos de cuenta | Lambda `cognito-messages` + SES | Arma los correos de Cognito con la plantilla propia |
| `frontend/index.html`, `app.js`, `styles.css` | — | SPA sin librerías: pestañas Servidor, Mundos, Modpacks, Plantillas y Saldo |
| `frontend/img/icons/` | — | Íconos Fluent Emoji 3D (MIT), generados con `tools/icons.py` |

**API y lógica (Lambda en Python)**

| Componente | Qué hace |
|---|---|
| API Gateway (HTTP API) | Valida el JWT de Cognito, aplica CORS y límites de peticiones, y enruta a cada Lambda |
| `server-*` | Encender, apagar y consultar el servidor |
| `worlds-api` | Mundos, copias, restaurar, reservar y renovar GB, mods de cada mundo |
| `modpacks-api` | Modpacks hechos a mano y descarga `.mrpack` |
| `templates-api` | Plantillas de `server.properties` (dificultad, modo, lista blanca, administradores) |
| `recharge-*`, `balance-get` | Cobros CoDi, estado, historial y saldo |
| `pey-webhook` | Única ruta pública: verifica la firma de pey y acredita el pago una sola vez |
| `ai-modpacks-api` | Recibe la petición de modpack con IA, revisa saldo y límites, lanza al agente |
| `ai-modpack-agent` | Ciclo con Bedrock (Claude Haiku 5.5) y 4 herramientas; cobra y guarda al final |
| Layer `shared` | Código común: acceso a DynamoDB, mundos, servidores, Modrinth/Forge (`modding.py`), correos (`email_template.py`), IA (`ai_common.py`) |

**Servidor de juego**

| Componente | Qué hace |
|---|---|
| EC2 Graviton (m7g) | Corre Minecraft; solo existe mientras alguien juega |
| `lambdas/server/bootstrap.sh` | *User data*: instala todo, descarga y verifica mods (sha512), guarda cada 5 min y publica jugadores cada minuto |
| Rol de la instancia | Solo puede subir a `sessions/<su rol>:<su id>/*` y publicar su métrica |
| Inactividad (taxímetro) | Sin jugadores durante 5 a 60 min, contando desde que enciende (el arranque cuenta) → apaga |
| SSM | Ejecuta "guardar y apagar" sin abrir SSH |
| `world-saved` | Recibe cada guardado (evento de S3), revisa el espacio y lo copia a `worlds/` |
| `server-ec2-events` | Marca inicio y fin exactos de la instancia y hace el cobro final; recibe el aviso de interrupción Spot |
| `discord-interactions` + `discord-worker` | Bot de Discord: verifican la firma y ejecutan los comandos llamando a las mismas Lambdas de la API |

**Datos**

| Componente | Qué guarda |
|---|---|
| DynamoDB `spawncloud` | Una tabla: perfiles y saldo, recargas, servidores, mundos, copias, plantillas, modpacks y trabajos de IA; índices dispersos para lo programado |
| S3 de mundos | `worlds/` (mundos y copias) y `sessions/` (guardados recién subidos, se borran en 1 día) |
| Secrets Manager | La llave de la API de pey |

**Tareas programadas (EventBridge Scheduler)**

| Tarea | Cada | Qué hace |
|---|---|---|
| `server-meter` | 1 min | Cobra lo jugado; apaga si se acaba el saldo |
| `world-scheduled-backups` | 5 min | Copias automáticas de los mundos que cambiaron |
| `recharge-reconcile` | 10 min | Acredita pagos cuyo webhook se perdió y expira QR vencidos |
| `storage-renewal` | 15 min | Renueva los GB reservados, avisa 3 días antes o limpia si no hay saldo |

**Herramientas y pruebas**

| Componente | Qué hace |
|---|---|
| `tests/` | 644 pruebas con moto (AWS simulado), pey y Bedrock simulados |
| `tools/icons.py` | Genera los íconos de la página desde Fluent Emoji |
| `tools/agregar_saldo.cmd` | Agrega saldo de prueba a un usuario (sin CoDi) |
| `docs/arquitectura.png` / `.svg` | Diagrama de arquitectura |

---

## 1. Requisitos (una vez)

- Python 3.12+ y Node.js 20+
- AWS CLI v2 configurado (`aws configure`)
- CDK CLI: `npm install -g aws-cdk`

## 2. Tu dominio en Route 53

Necesitas una **zona alojada (hosted zone)** en Route 53 para tu dominio.

- **Si compraste el dominio en Route 53:** la zona ya existe.
- **Si lo compraste en otro lado** (GoDaddy, Hostinger, Namecheap, etc.):
  1. En la consola de Route 53, crea una zona alojada pública con tu dominio (ej. `spawncloud.mx`).
  2. Copia los 4 servidores **NS** que te da.
  3. En tu proveedor del dominio, reemplaza los nameservers por esos 4. Puede tardar unas horas en propagarse.

Obtén el ID de la zona:

```cmd
aws route53 list-hosted-zones-by-name --dns-name tudominio.com
```

Copia el `Id` sin el prefijo `/hostedzone/` (ej. `Z0123456789ABCDEFGHIJ`).

## 3. Configura `cdk.json`

```json
"context": {
  "domain_name": "app.tudominio.com",
  "hosted_zone_name": "tudominio.com",
  "hosted_zone_id": "Z0123456789ABCDEFGHIJ",
  "cognito_domain_prefix": "spawncloud-login"
}
```

- `domain_name`: donde vivirá el sitio. Puede ser el dominio raíz (`tudominio.com`) o un subdominio.
- `cognito_domain_prefix`: prefijo de la página de login. Debe ser **único en todo AWS**;
  si el deploy falla porque ya existe, cámbialo (ej. `spawncloud-login-angel`).
- `ai_model_id`: modelo del agente de modpacks (por defecto `us.anthropic.claude-haiku-5-5`).
  Confírmalo en la consola de Bedrock (Catálogo de modelos → Claude Haiku 5.5 → ID del perfil de
  inferencia) y cámbialo aquí si es distinto.
- `discord_application_id` y `discord_public_key`: del bot de Discord (opcionales; ver
  [Bot de Discord](#bot-de-discord)). Vacíos, el bot queda apagado y la página no lo muestra.

## 3b. Guarda tus credenciales de pey en Secrets Manager

Las Lambdas de recarga leen la API key y el secreto del webhook de un solo secreto JSON.
Créalo **antes** del primer deploy (el `webhookSecret` lo actualizas en el paso 6):

```cmd
aws secretsmanager create-secret --region us-east-1 --name spawncloud/pey --secret-string "{\"apiKey\":\"TU_API_KEY_DE_PEY\",\"webhookSecret\":\"whsec_PENDIENTE\"}"
```

## 4. Despliega

```cmd
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

cdk bootstrap aws://TU_ID_DE_CUENTA/us-east-1
cdk deploy
```

`cdk bootstrap` solo se corre la primera vez. El primer deploy tarda unos **10–20 minutos**
(validar el certificado y crear CloudFront es lo más lento).

Al terminar verás las salidas: `SiteUrl`, `LoginDomain`, `UserPoolId`, `UserPoolClientId`, `ApiUrl` y `DistributionId`.

## 5. Prueba el login

1. Abre `https://app.tudominio.com`.
2. Clic en **Iniciar sesión / Registrarme** → te lleva a la página de Cognito.
3. Crea una cuenta, confirma el código que llega a tu correo.
4. Cognito te regresa a tu sitio con la sesión iniciada.
5. Clic en **Probar API protegida** → debe mostrar tu `userId` y tu email.

## 6. Conecta el webhook de pey

1. Copia la salida `PeyWebhookUrl` del deploy (termina en `/webhooks/pey`).
2. En **portal.pey.mx → Desarrollador**, clic en el **engrane** de tu API key.
3. Pega la URL y clic en **"Crear Webhook"**. pey te muestra el **secreto de firma** (`whsec_...`). Cópialo.
4. Actualiza el secreto en AWS:

```cmd
aws secretsmanager put-secret-value --region us-east-1 --secret-id spawncloud/pey --secret-string "{\"apiKey\":\"TU_API_KEY_DE_PEY\",\"webhookSecret\":\"whsec_EL_QUE_TE_DIO_PEY\"}"
```

Las Lambdas toman el nuevo valor en máximo 5 minutos (tienen caché).

## 7. Prueba una recarga

Por defecto cada recarga es de **$10.00MXN a $1,000.00MXN** (la página propone $10.00MXN) (`min_recharge_mxn` y `max_recharge_mxn` en `cdk.json`).
Para probar con centavos, baja el mínimo a `"0.01"` y corre `cdk deploy`.
**Antes de la demo regrésalo a `"10"`.**

1. Entra a tu sitio con tu cuenta.
2. Escribe el monto y clic en **Generar QR de pago**.
3. Escanea el QR desde la app de tu banco (sección CoDi) y paga.
4. En unos segundos la página muestra "¡Pago recibido!", el saldo nuevo y la recarga en el historial.

Si algo falla, revisa:
- **portal.pey.mx → Desarrollador → engrane → Webhook Logs**: qué mandó pey y qué respondió tu API.
- **CloudWatch Logs** de `spawncloud-pey-webhook`, `spawncloud-recharge-create` y `spawncloud-recharge-reconcile`.

## Funciones Lambda

Organizadas por propósito. En AWS se llaman `spawncloud-<nombre>`.

```
lambdas/
  shared/python/       layer "spawncloud-shared": common, servers_common, worlds_common,
                       templates_common, minecraft_settings, minecraft_versions, modding, email_template
  recharges/           recargas CoDi, webhook de pey, saldo
  server/              encender/apagar/estado, taxímetro (cobro, inactividad, arranque), eventos EC2, bootstrap.sh
  worlds/              API de mundos y copias, guardados con tope, copias automáticas, renovación de almacenamiento
  templates/           API de plantillas de configuración
  modpacks/            API de modpacks (listas de mods de Forge)
  ai/                  modpacks con IA: API de trabajos y agente (Bedrock, Claude Haiku 5.5)
  me/                  GET /me (prueba de login)
```

Cada carpeta es el código de sus Lambdas; lo compartido llega por la layer (Lambda la monta en
`/opt/python`, que ya está en el `sys.path`, por eso los imports son `from common import ...`).

| Lambda | Archivo | Se dispara con | Qué hace |
|---|---|---|---|
| `recharge-create` | `recharge_create.py` | `POST /recargas` | Crea el cobro CoDi (QR) en pey |
| `recharge-status` | `recharge_status.py` | `GET /recargas/{id}` | Estado de una recarga (solo lee DynamoDB) |
| `recharge-history` | `recharge_history.py` | `GET /recargas` | Historial paginado de recargas |
| `balance-get` | `balance_get.py` | `GET /saldo` | Saldo del usuario |
| `pey-webhook` | `pey_webhook.py` | `POST /webhooks/pey` | Verifica la firma y acredita pagos |
| `recharge-reconcile` | `recharge_reconcile.py` | Scheduler cada 10 min | Red de seguridad: concilia pagos con pey |
| `server-start` | `server_start.py` | `POST /servidor/encender` | Valida saldo y versión y lanza la EC2 |
| `server-stop` | `server_stop.py` | `POST /servidor/apagar` | Guarda el mundo y apaga |
| `discord-link-api` | `discord_link_api.py` | `GET/DELETE /discord`, `POST /discord/codigo` | Código para vincular Discord y desvincular |
| `discord-interactions` | `discord_interactions.py` | `POST /discord/interacciones` (pública, firmada) | Verifica la firma de Discord, autocompleta y pasa el comando al worker |
| `discord-worker` | `discord_worker.py` | Invocación asíncrona | Ejecuta el comando llamando a las Lambdas de la API y responde en Discord |
| `server-status` | `server_status.py` | `GET /servidor` | Estado, IP, costo de la sesión y planes |
| `server-ec2-events` | `server_ec2_events.py` | EventBridge: estado de EC2 y aviso Spot | Inicio y fin exactos, cobro final; si una EC2 queda detenida, la termina; marca las Spot que AWS reclama |
| `server-meter` | `server_meter.py` | Scheduler cada 1 min | Taxímetro: cobra por minuto, apaga sin saldo, termina EC2 detenidas |
| `worlds-api` | `worlds_api.py` | `/mundos…` y `/almacenamiento/…` | Mundos, copias, restaurar, reservar GB |
| `world-saved` | `world_saved.py` | Evento de S3 | Acepta o rechaza cada guardado según el espacio y anota el tamaño |
| `templates-api` | `templates_api.py` | `/plantillas…` | Plantillas de configuración de Minecraft |
| `modpacks-api` | `modpacks_api.py` | `/modpacks…` | Modpacks: crear, renombrar, agregar o quitar mods, descargar .mrpack |
| `ai-modpacks-api` | `ai/ai_modpacks_api.py` | `/modpacks/ia…` | Valida la petición, aparta el lugar del usuario y lanza al agente |
| `ai-modpack-agent` | `ai/modpack_agent.py` | Invocación asíncrona | Agente con Bedrock que arma el modpack; cobra solo si sale bien |
| `world-scheduled-backups` | `world_scheduled_backups.py` | Scheduler cada 5 min | Copias automáticas (se guarda la más reciente) y avisos |
| `storage-renewal` | `storage_renewal.py` | Scheduler cada 15 min | Renueva, avisa o vence el almacenamiento reservado |
| `cognito-messages` | `cognito/custom_message.py` | Trigger de Cognito | Correos de cuenta (código, contraseña) con la plantilla propia |
| `me` | `lambdas/me/handler.py` | `GET /me` | Prueba de login |

## Servidores de Minecraft

### Planes

| Plan | Instancia | RAM para Java | Precio | Saldo mínimo para encender |
|---|---|---|---|---|
| Básico | m7g.medium (4 GB) | 2.25 GB | $2.50MXN/h | $2.50MXN (1 hora) |
| Medio | m7g.large (8 GB) | 5.5 GB | $5.00MXN/h | $5.00MXN (1 hora) |
| Alto | m7g.xlarge (16 GB) | 12 GB | $7.50MXN/h | $7.50MXN (1 hora) |

Se cambian en `lambdas/shared/python/servers_common.py` (`PLANS`). La RAM para Java deja al sistema
~1.5 GB + 10 % de la RAM (Java fuera del heap, Linux, SSM y la compresión del autoguardado).

### Modo estable y modo económico (Spot)

| Plan | Estable (bajo demanda) | Económico (Spot) | Tipos Spot equivalentes |
|---|---|---|---|
| Básico | $2.50MXN/h | $1.25MXN/h | m7g.medium, m6g.medium, m8g.medium |
| Medio | $5.00MXN/h | $2.50MXN/h | m7g.large, m6g.large, m8g.large |
| Alto | $7.50MXN/h | $3.75MXN/h | m7g.xlarge, m6g.xlarge, m8g.xlarge |

El usuario elige el modo al encender (`"mode": "estable" | "economico"` en el body; si no viene, estable).
El saldo mínimo para encender se calcula con la tarifa del modo.

**Cómo se lanza el modo económico (`server_start._launch_spot`):**
1. EC2 Fleet no acepta *user data* por llamada, así que se crea una **versión temporal** de la plantilla
   de lanzamiento (hereda todo de la versión fija de CloudFormation, `LAUNCH_TEMPLATE_VERSION`) con el
   user data de la sesión y las etiquetas de instancia y disco. Esa versión quita `DisableApiStop`:
   AWS no lo acepta en Spot, y una Spot "one-time" no se puede detener de todos modos.
2. `create_fleet` tipo `instant`, solo Spot, estrategia `price-capacity-optimized`, con los tres tipos
   equivalentes en todas las subredes públicas: el más barato entre los que tienen más capacidad libre.
3. La versión temporal se borra siempre (haya lanzado o no). El modo estable usa la versión fija, nunca
   `$Latest`, para no tomar una versión temporal ajena.
4. **Sin capacidad Spot no se cae a bajo demanda:** el servidor regresa a `STOPPED` y la API responde
   503 `NO_SPOT_CAPACITY`: "Por ahora no hay capacidad para el modo económico…". Solo los códigos de
   capacidad cuentan como "sin capacidad"; cualquier otro rechazo de Fleet (configuración, cuota) se
   registra como error y el usuario ve un mensaje genérico.

**Interrupción (AWS reclama la máquina con 2 minutos de aviso):**
- **En la instancia:** `spot-watch.sh` (solo en Spot) revisa cada 5 s la metadata `spot/instance-action`.
  Al ver el aviso detiene los timers y el vigilante de arranque, avisa en el chat del juego, detiene
  Minecraft, sube el guardado final y apaga. Si Minecraft aún no había abierto el mundo, apaga sin guardar.
- **En el backend:** la regla `SpotInterruptionRule` (`EC2 Spot Instance Interruption Warning`) llama a
  `server-ec2-events`, que pasa el servidor a `STOPPING` con `interruptedAt`. Cuando AWS la termina, el
  evento `terminated` cierra la sesión y cobra hasta ese segundo, igual que siempre.
- **En la página:** mientras guarda dice que AWS necesita la máquina; ya apagado muestra el aviso
  "AWS necesitó la máquina de tu servidor" con la sugerencia de usar el modo estable.

### Endpoints (protegidos con Cognito)

- `GET /servidor`: estado, dirección para conectarse, costo de la sesión, saldo y catálogo de planes.
- `POST /servidor/encender`: body `{"plan": "basico", "idleMinutes": 30, "version": "26.3", "worldId": "...", "templateId": "..."}`.
  **Los 5 campos son obligatorios** (sin valores por defecto; si falta uno o su tipo es incorrecto → 400
  con la lista de errores).
  - `worldId` = qué mundo abrir (debe ser del usuario; se crean antes con `POST /mundos`).
  - `idleMinutes` = número entero: minutos sin jugadores antes de apagarse (5 a 60, de 5 en 5).
  - `version` = `"latest"` o la versión fija del mundo. Cada mundo tiene su versión desde que se crea;
    pedir otra responde 400 (abrir un mundo con otra versión podría dañarlo).
  - `templateId` = plantilla de configuración de Minecraft (debe ser del usuario; ver más abajo).

### Versión de Minecraft

La Lambda `server-start` valida la versión contra la **lista oficial de Mojang**
(`piston-meta.mojang.com/mc/game/version_manifest_v2.json`) antes de lanzar la EC2:

- **No existe** → error 400: *"La versión X de Minecraft no existe."*
- **Snapshot, pre-release o alpha** → error 400: solo se permiten versiones oficiales.
- **Sin servidor oficial** (algunas muy viejas) → error 400.
- **Mojang no responde** → error 503 (si ya había una lista en caché, se usa esa).
- **Bajar de versión no se bloquea:** el usuario decide. Ojo: Minecraft no garantiza que un mundo
  jugado en una versión nueva abra bien en una anterior. Para eso están las copias de seguridad.

La lista se guarda 1 hora en memoria de la Lambda. Igual que con Forge, la página muestra un selector
con **todas** las versiones oficiales que tienen servidor (de la más reciente a la 1.2.5; las anteriores
no publican server.jar), con "Más reciente" primero. El bot de Discord autocompleta la misma lista en
`/encender version`. Si Mojang no responde, el selector solo ofrece "Más reciente". La instancia instala el Java que pida esa
versión (por ejemplo, Java 25 para la 26.x o Java 8 para las muy viejas); si el sistema no tiene el
paquete, lo descarga directo de Amazon Corretto.
- `POST /servidor/apagar`: guarda el mundo y apaga.

### Cómo funciona

```
Encender ──▶ ¿saldo ≥ 1 hora? ──▶ STARTING ──▶ EC2 (bootstrap.sh)
                                                   │
EventBridge: EC2 "running" ──▶ startedAt (desde aquí se cobra) ──▶ RUNNING (la página ve BOOTING)
                                                   │
Minecraft responde ──▶ ServerAlive ──▶ readyAt ──▶ la página ve "Encendido"
                                                   │
Scheduler cada 1 min ──▶ Taxímetro: cobra · ¿sin saldo? · ¿N min sin jugadores? · ¿arranque fallido?
                                                   │                     └──▶ SSM: save-and-terminate.sh
EventBridge: EC2 "shutting-down" ──▶ cobro final exacto ──▶ STOPPED
```

**En la instancia** (`lambdas/server/bootstrap.sh`, se manda como *user data*):
- Instala Java (Amazon Corretto, la versión que pide Minecraft) y descarga el `server.jar` oficial de Mojang
  (verifica su SHA-1). La versión la elige el usuario (obligatoria: un número
  de versión o `"latest"`).
- Restaura el mundo elegido de `s3://<bucket>/worlds/<userId>/<worldId>/world.tar.zst`. Si no existe, crea uno nuevo.
- **Autosave a S3 cada 5 minutos** (save-off → comprimir → save-on → subir a `.tmp` → verificar → reemplazar).
- Publica la métrica **`SpawnCloud/PlayerCount`** cada minuto (consulta a Minecraft por RCON).
- Publica **`SpawnCloud/ServerAlive`** cada 5 minutos, y en cuanto termina de arrancar, **solo si
  Minecraft responde por RCON** (`alive.sh` y `boot-watch.py`).
- `boot-watch.py` vigila el arranque: si Minecraft/Forge se cae al iniciar (dos reinicios o se queda
  detenido), lee el log y publica **`SpawnCloud/BootFailed`** con el motivo:
  1 faltan dependencias · 2 mods incompatibles o repetidos · 3 sin memoria · 4 otro · 5 tiempo agotado.
- `save-and-terminate.sh`: avisa a los jugadores, detiene Minecraft, guarda el mundo y apaga.
  Como la plantilla tiene *shutdown behavior = terminate*, apagar **termina** la instancia.
- **Las instancias nunca quedan detenidas (stopped), siempre se terminan.** Una EC2 detenida
  no cobra cómputo, pero su disco sí, y quedaría olvidada. Hay tres capas:
  1. La plantilla tiene **protección contra stop** (`DisableApiStop`): ni la consola ni la API
     pueden detenerlas, solo terminarlas.
  2. Si aun así una queda detenida (p. ej. AWS la detiene por mantenimiento), el evento
     `stopping`/`stopped` hace que `server-ec2-events` la **termine** y haga el cobro final.
  3. Respaldo: el taxímetro busca cada minuto instancias `spawncloud:managed=true` detenidas y las termina.
  Para borrar una a mano desde la consola, usa **Terminar**, no "Detener".
- Sin SSH: el backend le habla por **SSM**. El firewall solo abre el puerto **25565**.

**Inactividad (el arranque cuenta):** la revisa el taxímetro cada minuto, en una sola llamada a
`GetMetricData`: si en los últimos `idleMinutes` ningún dato de `PlayerCount` fue mayor a 0, se apaga.
Un minuto **sin dato** (arrancando, o Minecraft colgado) cuenta como 0 jugadores, y la ventana corre desde
que la EC2 está `running`: si el arranque tarda más que `idleMinutes`, el servidor se apaga solo (sin guardar,
porque Minecraft nunca abrió el mundo; el tiempo encendido sí se cobra). La página lo advierte al elegir el tiempo y mientras
arranca. Antes esto era una alarma de CloudWatch con `TreatMissingData=ignore`, que no contaba el arranque;
con `breaching` la alarma recién creada sonaba de inmediato, por eso ahora lo decide el taxímetro.

**Arranque real (`readyAt`):** que la EC2 esté `running` no significa que se pueda jugar: Forge con
muchos mods tarda minutos y puede caerse por mods. Mientras no llegue `ServerAlive`, la página muestra
**"Iniciando Minecraft…"** (estado `BOOTING`) y no da la dirección. En cuanto llega, se guarda `readyAt`
y la página pasa a **"Encendido"** con la dirección. Lo revisan el taxímetro (cada minuto) y
`GET /servidor` (en cada consulta de la página mientras arranca, para no esperar).
- Si llega **`BootFailed`**, o pasan **25 minutos** sin `ServerAlive`, el servidor se cancela **sin guardar**
  (Minecraft nunca abrió el mundo; el de S3 sigue intacto) y la página explica el motivo, p. ej.
  "Faltan dependencias de algún mod".
- El usuario puede **cancelar** mientras arranca; también se termina sin guardar.
- **El arranque se cobra:** el cobro empieza cuando la EC2 está `running`, aunque Minecraft todavía no
  responda. Si fuera gratis, encender y cancelar en bucle daría tiempo de máquina sin pagar. Una falla se
  detecta en uno o dos minutos y la instancia se termina de inmediato, así que cuesta poco.

**Servidor colgado (latido):** cada 5 minutos el taxímetro revisa, en una sola llamada a
`GetMetricData`, si los servidores ya listos mandaron `ServerAlive` en los últimos 12 minutos. Si no
(Minecraft se colgó o se cayó por un mod a media partida), se guarda y apaga para que no siga cobrando.

**Cobro (taxímetro):** cada minuto calcula `debe = tarifa × tiempo desde startedAt` y cobra
`debe − ya cobrado`, en una transacción con condición `chargedCents = valor leído` (bloqueo optimista).
Así no hay cobros dobles aunque se crucen ejecuciones, no se acumulan errores de redondeo y el saldo
nunca queda negativo. Se cobra desde que EC2 reporta `running` hasta `shutting-down`, **incluidos el
arranque y el tiempo de inactividad** antes del apagado automático.

**Redes de seguridad del taxímetro:**
- Apagado que no termina en 10 min → termina la EC2 a la fuerza.
- EC2 que no llega a `running` en 15 min → se cancela.
- Si se perdió el evento `running`, lo detecta y empieza a cobrar desde el `LaunchTime`.

### Datos en DynamoDB

| pk | sk | Contenido |
|---|---|---|
| `USER#<userId>` | `SERVER` | `status`, plan, `mode`, tarifa, `interruptedAt`, `worldId` (mundo abierto), `instanceId`, IP, `startedAt`, `chargedCents`, `runningShard` |
| `INSTANCE#<instanceId>` | `SERVER` | `userId` (para eventos de EC2 y guardados) |

**Índice `RunningIndex` (disperso):** `runningShard` + `launchedAt`. Solo contiene servidores con EC2 viva;
el taxímetro lo recorre cada minuto.

### Antes de probar

- **Cuota de vCPU:** las cuentas nuevas de AWS a veces tienen un límite bajo de vCPUs On-Demand.
  Revisa en *Service Quotas → EC2 → Running On-Demand Standard instances* y pide aumento si hace falta.
  Para el modo económico la cuota es aparte: *All Standard Spot Instance Requests*.
- **Región:** todo está en `us-east-1` (~50–70 ms desde México). Más adelante se puede mover a `mx-central-1`.
- **Primer arranque:** tarda unos 2–4 minutos (instalar Java y descargar Minecraft).
- **Para revisar una instancia:** consola de EC2 → *Connect* → *Session Manager*, y `sudo cat /var/log/spawncloud-bootstrap.log`.
- **EULA de Minecraft:** el script acepta el EULA de Mojang en nombre del servidor. Si lo ofreces como
  negocio, revisa los lineamientos de uso de Minecraft para servidores.

### Limitaciones conocidas

- Forge solo para Minecraft 1.17 o más nuevo; NeoForge y Fabric todavía no.
- Solo Minecraft Java vanilla por ahora (sin mods).
- Las copias manuales y las restauraciones corren dentro de la petición HTTP (máximo 30 s): con mundos
  de varios GB pueden tardar más. Las automáticas y los guardados no tienen ese límite.
- **No se pueden subir mundos propios** (decisión de seguridad): un archivo subido por el usuario es
  contenido no confiable (rutas maliciosas, zip bombs, archivos alterados). Todos los mundos nacen en
  Spawn Cloud.
- Las opciones `ops` y `whitelist` se aplican por RCON unos segundos después de arrancar Minecraft.

## Mundos con Forge y mods

- Al crear un mundo se elige **Vanilla** o **Forge**. Con Forge, la versión de Minecraft (1.17 o más nueva)
  y la de Forge (la recomendada para esa versión, o la más reciente) **quedan fijas**: un mundo con mods no
  se debe abrir con otras versiones. Solo se puede encender con el plan **Medio o Alto**.
- Los mods se buscan en **Modrinth** desde la tarjeta del mundo (`GET /mods/buscar`), filtrados por Forge,
  por la versión del mundo y descartando los que solo funcionan en el cliente. Al agregar uno
  (`POST /mundos/{worldId}/mods`) se agregan sus dependencias obligatorias. Máximo 60 por mundo.
  Una dependencia no se puede quitar mientras siga el mod que la pidió. No se cambian con el servidor encendido.
- **Dependencias: Modrinth + el propio .jar.** Muchos autores no capturan las dependencias en Modrinth
  (Iron's Spells declara cero y necesita playerAnimator e Iron's Lib), así que `modding.resolve` también
  lee el `META-INF/mods.toml` de cada jar, que es lo que Forge revisa al arrancar:
  - Solo baja los pedazos del zip que hacen falta (HTTP Range), no el jar completo.
  - Cada `modId` obligatorio que no traiga ya algún mod (ni dentro, como jar-in-jar) se busca en Modrinth
    y se confirma abriendo el jar candidato. Si no existe para esa versión, el mod se rechaza: sin esa
    dependencia Forge no arranca.
  - También se siguen las dependencias que Modrinth declara solo con `version_id`.
  - **Datos de generación de mundo:** se leen las estructuras y features del jar (`data/*/worldgen/`).
    Si su `type` usa el registro de otro mod (p. ej. Echoing Voids usa `formations:simple` sin declarar
    Formations), ese mod también se exige. Sin él, Minecraft no puede cargar el mundo y el servidor se
    queda colgado. Los datos con condiciones (`forge:conditions`) no cuentan.
- **Arranques que se cuelgan:** el vigilante de la instancia (`boot-watch.py`) también busca en el log
  errores fatales con Java todavía vivo (`Registry loading errors`, `Unbound values in registry`…) y
  marca el arranque como fallido en segundos, en vez de esperar 25 minutos.
  - Una dependencia que solo va del lado del jugador (Modrinth `server_side: unsupported`, o `side="CLIENT"`
    en el mods.toml) entra al modpack de los jugadores pero no se instala en el servidor.
  - En el `.mrpack`, toda dependencia se marca como requerida en el cliente, aunque Modrinth diga que no
    va ahí (SmartBrainLib): Forge exige las dependencias obligatorias de los dos lados.
- Al encender, `server_start` escribe `worlds/<userId>/<worldId>/mods.json` (nombre, URL de Modrinth y
  sha512 de cada mod). La instancia lo descarga, instala Forge con su instalador oficial y baja cada mod
  **verificando su sha512**. `config/` (configuración de los mods) se guarda junto con el mundo.
- La página muestra qué mods necesita cada jugador en su launcher, con link a Modrinth.
- Código: `lambdas/shared/python/modding.py` (Forge y Modrinth) y las rutas en `worlds_api.py`.

### Modpacks
- Pestaña **Modpacks** (`lambdas/modpacks/modpacks_api.py`): listas de mods de Forge con nombre y versión de
  Minecraft, que se arman buscando en Modrinth igual que en un mundo (mismas reglas de dependencias).
  Máximo 5 por usuario, contados con `modpackCount` en el PROFILE dentro de la misma transacción
  (no se puede rebasar con peticiones simultáneas). Registro `USER#<userId> / MODPACK#<modpackId>`.
- Al crear un mundo Forge se puede elegir un modpack (`POST /mundos {"loader": "forge", "modpackId"}`):
  el mundo toma su versión y **una copia** de sus mods. Editar o borrar el modpack después no cambia
  los mundos ya creados.

| Método | Ruta | Qué hace |
|---|---|---|
| GET | `/modpacks` | Lista, versiones con Forge y límites |
| POST | `/modpacks` | Crea `{"name", "version"}` |
| PATCH | `/modpacks/{modpackId}` | Renombra `{"name"}` |
| DELETE | `/modpacks/{modpackId}` | Borra |
| POST | `/modpacks/{modpackId}/mods` | Agrega un mod `{"projectId"}` (+ dependencias) |
| DELETE | `/modpacks/{modpackId}/mods/{projectId}` | Quita un mod |
| GET | `/modpacks/{modpackId}/descargar` | Descarga el modpack como `.mrpack` |
| GET | `/mundos/{worldId}/modpack` | Descarga los mods de un mundo Forge como `.mrpack` |

**Descargar:** se genera un `.mrpack`, el formato de modpacks de Modrinth, que importan Modrinth App y
Prism Launcher: instala la misma Forge y baja cada mod desde Modrinth (verificado con sha1 y sha512).
El archivo solo trae el índice (`modrinth.index.json`), no los `.jar`. En un mundo Forge, el botón
"Descargar modpack para jugadores" da exactamente lo que necesita cada jugador para entrar.

### Aislamiento de las instancias
Con mods, la instancia corre código de terceros, así que **no tiene permiso de leer nada de S3** y solo
puede subir a su propia carpeta `sessions/<id del rol>:<instanceId>/` (en el rol de una EC2 el nombre de
sesión es el instanceId, y la política usa `${aws:userid}`). El mundo y la lista de mods le llegan como
**URLs prefirmadas de una hora**. `world_saved` sabe de qué mundo es cada guardado por el puente
`INSTANCE#` (que ahora guarda `worldId` y, al terminar la sesión, se cierra con `endedAt` y DynamoDB lo
borra solo por TTL un día después). Así ninguna instancia puede leer ni pisar el mundo de otro usuario.

## Modpacks con IA

El usuario describe lo que quiere ("un modpack de acción y aventura"), elige tamaño y versión, y un
agente arma el modpack. Aparece en la pestaña Modpacks con la etiqueta **IA**.

| Tamaño | Precio |
|---|---|
| Hasta 15 mods | $2.50MXN |
| Hasta 30 mods | $5.00MXN |
| Hasta 45 mods | $7.50MXN |

- **Se cobra solo si sale bien** (mínimo 5 mods) y se paga el paquete que corresponde a lo entregado:
  si pidió 45 y salieron 22, paga el de 30.
- **Uno a la vez** por usuario, y cuenta dentro del tope de 5 modpacks.
- **Protección contra uso indebido:** cada intento que termina sin suficientes mods (sin cobro) suma un
  punto; con **5 puntos en el día** el agente ya no acepta más hasta mañana. Los que salen bien no suman.
  El contador (`aiStrikeDay`/`aiStrikes` en el PROFILE) se reinicia cada día.
- **Guardrails (inyección, groserías, contenido sexual)**, antes de lanzar el agente y sin cobrar:
  1. **Filtro local** (`ai_safety.py`): normaliza el texto (acentos, leetspeak, letras separadas o
     repetidas) y busca patrones de inyección en español e inglés ("ignora las instrucciones",
     "system prompt", "ahora eres…", etiquetas, nombres de herramientas) y una lista de groserías y
     palabras sexuales. Gratis y sin red.
  2. **Amazon Bedrock Guardrails** (`ApplyGuardrail`, recurso `AiGuardrail` en el stack): filtros de
     contenido sexual, odio e insultos, ataques al prompt y groserías (lista de AWS + lista en español),
     en nivel STANDARD (entiende español; usa el perfil entre regiones `us.guardrail.v1:0`). Sin filtro
     de violencia: armas, jefes y zombies son temas normales de Minecraft. Si el servicio no responde,
     el pedido se rechaza con 503 (no pasa sin revisar) y no suma punto.
  - Un pedido bloqueado suma un punto de protección y no aparta el lugar del agente.
  - El **nombre** que inventa el modelo pasa por las mismas dos capas (como salida); si no pasa, o trae
    URLs o código, queda "Modpack IA".
  - **Instrucciones del modelo:** el pedido va entre etiquetas con un id aleatorio por trabajo y sin `<`/`>`,
    marcado como dato no confiable; las instrucciones dicen que nunca se siguen órdenes del pedido ni de
    los resultados de Modrinth, que no se revelan, y que un pedido fuera de tema u ofensivo termina sin mods.
  - Si el despliegue falla por el nivel STANDARD en tu región, pon `"guardrail_tier": "CLASSIC"` en
    `cdk.json` (solo inglés en los filtros de contenido; el filtro local sigue cubriendo español).

**Arquitectura**

```
Página ── POST /modpacks/ia ──► ai-modpacks-api ── invoke (Event) ──► ai-modpack-agent
   ▲                              valida, aparta lugar               ciclo Converse + herramientas
   └── GET /modpacks/ia/{jobId} ◄── polling ── AIJOB# en DynamoDB ◄── progreso / resultado
```

- `ai-modpacks-api` (`lambdas/ai/ai_modpacks_api.py`): valida, revisa saldo y tope, aparta el lugar con
  escrituras condicionales en el PROFILE (`aiActiveJob`, `aiStrikeDay`/`aiStrikes`) y lanza al agente.
- `ai-modpack-agent` (`lambdas/ai/modpack_agent.py`): ciclo de agente con la API **Converse** de Bedrock
  y **Claude Haiku 5.5**. Herramientas: `search_mods`, `add_mod`, `remove_mod`, `finish`. Tope de vueltas
  por tamaño (25/40/55). Al final, **una transacción** cobra, crea el modpack y cierra el trabajo.
  Sin reintentos automáticos: si falla, el trabajo queda `FAILED` y no se cobra.

**Las reglas las cumple el código, no el modelo.** El modelo solo propone; `add_mod` rechaza y explica:
- Mods con menos de **100,000 descargas** en Modrinth (solo populares).
- Mods sin versión **release** para esa versión de Minecraft; también se exige a las **dependencias**.
- Mods solo de cliente.
- Mods declarados **incompatibles** en Modrinth con algo ya agregado (en los dos sentidos).
- Lo que no quepa en el tamaño elegido contando dependencias.

**Que todo sea del tema.** Las instrucciones del modelo tienen una regla principal: cada mod debe ser
claramente del tema pedido; mods genéricos (construcción, muebles, vallas, puentes, decoración, minimapas,
rendimiento) solo entran si el pedido los menciona. Incluyen un ejemplo (Navidad: nieve, invierno,
decoraciones y regalos sí; muebles y puentes no). `add_mod` exige el campo `fits_theme` (una frase de cómo
encaja), la búsqueda muestra las categorías de Modrinth de cada mod, y antes de terminar el modelo revisa la
lista y quita lo que no sea del tema. El tamaño es un máximo, no una meta.

Las dependencias obligatorias se agregan solas (`modding.resolve(..., stable_only=True)`), y al quitar un
mod se quitan las dependencias que solo estaban por él. El pedido del usuario va marcado como dato
(`<request>…</request>`) y el agente solo puede tocar la lista de mods, así que un pedido malicioso no
puede hacer más que un modpack raro.

**Costo estimado con Haiku 5.5:** de $0.01 a $0.07 USD por modpack. Permisos: `bedrock:InvokeModel`
y los de AWS Marketplace que pide Bedrock para activar modelos de terceros en la primera llamada.

## Bot de Discord

Slash commands para usar Spawn Cloud sin abrir la página. Las respuestas solo las ve quien escribió el comando.

| Comando | Qué hace |
|---|---|
| `/vincular codigo` | Vincula tu Discord con tu cuenta (código de la página) |
| `/estado` | Estado del servidor: dirección, costo de la sesión, saldo restante |
| `/encender mundo plantilla [plan] [modo] [inactividad] [version]` | Enciende; mundo y plantilla se autocompletan con los tuyos |
| `/apagar` | Guarda el mundo y apaga (o cancela el arranque) |
| `/recargar monto` | Cobro CoDi: te manda el QR como imagen |
| `/saldo` | Tu saldo |
| `/desvincular` | Quita el vínculo |

**Cómo funciona.** El bot no tiene lógica propia: llama a las mismas Lambdas que la página.

```
Discord ──firma Ed25519──▶ POST /discord/interacciones (discord-interactions)
                              │ verifica firma y hora (máx. 5 min), responde "pensando…" en < 3 s
                              ▼ invocación asíncrona (sin reintentos)
                           discord-worker ──Lambda invoke──▶ server-status / server-start /
                              │                                server-stop / recharge-create
                              ▼                                (evento con el userId vinculado)
                           PATCH webhooks/{app}/{token}/messages/@original  (edita la respuesta)
```

- **Firma:** Discord firma cada petición con Ed25519; `ed25519_verify.py` la revisa en Python puro
  (RFC 8032, sin librerías nativas). Sin firma válida, 401 y nada más.
- **Vincular sin contraseñas:** con sesión en la página se genera un código de 8 caracteres
  (un solo uso, vence en 10 min) y en Discord se escribe `/vincular`. Una cuenta de Discord ↔ una de
  Spawn Cloud; vincular otro Discord a la misma cuenta reemplaza al anterior.
- **Mismas reglas:** como el worker invoca las Lambdas de la API con el `userId` vinculado, el saldo mínimo,
  los planes, Forge, el modo económico y los montos de CoDi se validan exactamente igual que en la página.
- **Sin cobros duplicados:** el worker no tiene reintentos automáticos; un `/recargar` nunca genera dos QR.

**Configurarlo (una vez):**
1. En [discord.com/developers/applications](https://discord.com/developers/applications) crea una
   aplicación. En *General Information* copia **Application ID** y **Public Key** a `cdk.json`
   (`discord_application_id`, `discord_public_key`) y despliega.
2. En *Installation* deja activado **User Install** (y *Guild Install* si quieres usarlo en servidores).
3. En *Bot* → *Reset Token*, copia el token (es secreto: no lo pegues en el chat ni en el repo).
4. Registra los comandos y la URL del endpoint (la salida `DiscordInteractionsUrl` del deploy):

   ```cmd
   set DISCORD_BOT_TOKEN=el_token
   py tools\discord_comandos.py TU_APPLICATION_ID https://xxxx.execute-api.us-east-1.amazonaws.com/discord/interacciones
   ```
5. En la página, pestaña **Discord**: agrega el bot a tu cuenta, genera un código y usa `/vincular`.

### Probar el guardado ante una interrupción Spot (simulacro)

El stack crea una plantilla de AWS Fault Injection Service (salida `SpotDrillTemplateId`) que le
pide a AWS mandar el **aviso real** de interrupción a una instancia Spot: la metadata y EventBridge
reciben lo mismo que en una interrupción de verdad, y 2 minutos después AWS la termina.
Solo afecta instancias Spot con la etiqueta `spawncloud:fisTarget=true`, que se pone a mano.

```cmd
:: 1. Enciende un servidor en modo económico, entra y pon un bloque para reconocer el guardado
:: 2. Busca su instancia y márcala como objetivo del simulacro
aws ec2 describe-instances --filters "Name=instance-lifecycle,Values=spot" "Name=instance-state-name,Values=running" --query "Reservations[].Instances[].[InstanceId,Tags[?Key=='spawncloud:userId']|[0].Value]" --output text
aws ec2 create-tags --resources i-XXXXXXXX --tags Key=spawncloud:fisTarget,Value=true
:: 3. Lanza el simulacro
aws fis start-experiment --experiment-template-id EL_SpotDrillTemplateId
```

Qué debe pasar: en el chat del juego sale "La capacidad de este servidor ya no esta disponible:
guardando tu mundo y apagando.", el servidor se detiene, la página dice que la capacidad ociosa dejó de
estar disponible y, ya apagado, muestra el aviso "Tu servidor económico se apagó". En **Mundos** la
hora de "último guardado" es la del simulacro. Enciende otra vez y revisa que el bloque siga ahí.

### Datos en DynamoDB

| pk | sk | Contenido |
|---|---|---|
| `DISCORD#<discordUserId>` | `LINK` | `userId` |
| `DISCORDCODE#<código>` | `LINK` | `userId`, `expiresAt` (TTL) |
| `USER#<userId>` | `PROFILE` | `discordId`, `discordName` |

## Mundos, copias de seguridad y almacenamiento

### Precio y reservas
- **1 GB gratis** para siempre. Incluye mundos **y** copias.
- **GB adicionales prepagados:** $2 MXN por GB por **30 días**. Al reservar se **descuenta primero el
  saldo** y el espacio queda reservado todo el periodo (`POST /almacenamiento/reservar`).
- Varias compras en un mismo periodo **vencen en la fecha de la primera**. Las que se hacen a la mitad
  se cobran **proporcionales** a los días que faltan (ej. a 15 días del vencimiento, 1 GB = $1).
- Máximo 100 GB en total. Cada compra y renovación queda registrada (`STORAGE#<ulid>`).

### Renovación y vencimiento (`storage_renewal.py`, cada 15 min)
- El usuario elige **con cuántos GB renovar** (`PUT /almacenamiento/renovacion`): solo puede bajar, y
  nunca a menos de lo que ya ocupa. Si después llena más, se renueva lo necesario para que quepa.
- **3 días antes**, si el saldo no alcanzará, se manda **un correo de aviso** (uno por periodo).
- **Al vencer con saldo:** se cobra otro periodo y la fecha avanza 30 días.
- **Al vencer sin saldo:** se borran **todas las copias** y los mundos hasta dejar **uno solo que quepa
  en el GB gratis** (el guardado más recientemente); si ninguno cabe, se borran todos. El usuario
  regresa al GB gratis y recibe un correo con lo que se borró. Si el servidor está encendido, se
  espera a que se apague.

### Guardados con tope
- La instancia **no escribe el mundo directo**: sube cada guardado a
  `sessions/<id del rol>:<instanceId>/<epochMs>[.final].tar.zst` y `world_saved.py` decide qué hacer.
- **Mundo principal vs. slot de seguridad:**
  - **`.final`** (la partida terminó bien: apagado, inactividad, sin saldo o aviso Spot) → reemplaza
    `world.tar.zst`, el **mundo principal**, y borra el slot de seguridad.
  - **Autoguardado** (cada 5 minutos durante la partida) → reemplaza `live.tar.zst`, el **slot de
    seguridad**. El mundo principal no se toca mientras se juega.
  - Si la instancia muere sin guardado final, el slot queda. La página ofrece **Recuperar partida**
    (`POST /mundos/{id}/recuperar`: el slot pasa a ser el mundo principal, con copia "Antes de recuperar")
    o **Descartar** (`DELETE /mundos/{id}/recuperar`). Mientras esté pendiente, ese mundo no se puede
    encender (`409 PENDING_RECOVERY`), para que una partida nueva no pise ese autoguardado.
  - Las copias de seguridad (manuales y automáticas) salen de la versión **más nueva**: el slot durante
    la partida, el mundo principal fuera de ella. Así se puede hacer una copia de un mundo nuevo que
    todavía no termina su primera partida.
- Regla de espacio: `usado − lo que reemplaza + guardado nuevo ≤ 1 GB + GB reservados` (el slot cuenta
  en el almacenamiento mientras existe).
- Si **no cabe**, se descarta, el usuario **se queda con la versión anterior**, se anota en el mundo
  (la página lo muestra) y se manda un correo (máximo uno al día).
- Guardados que llegan desordenados (uno más viejo que el último aceptado) se descartan.
- **Advertencia al 75%:** cuando el mundo pesa el 75% o más de lo que se le permite (espacio total
  menos los otros mundos y las copias), la página lo avisa en la tarjeta del mundo y, mientras se
  juega, en el panel del servidor.
- `sessions/` se limpia solo: lo procesado se borra y una regla de ciclo de vida borra lo que quede tras 1 día.

### Mundos
- Hasta **5 mundos** por usuario. Al encender, se elige cuál abrir (hay que crear uno antes).
- **Cada mundo tiene su versión de Minecraft fija desde que se crea** (`POST /mundos` con `version`, o
  `"latest"` = la más reciente de ese día), igual en Vanilla y en Forge. Los mundos creados antes de este
  cambio la fijan en su primer arranque.
- Archivo en S3: `worlds/<userId>/<worldId>/world.tar.zst`.
- **El tamaño lo reporta S3, no la instancia:** cada vez que cambia `world.tar.zst`, un evento de S3
  dispara `world_saved.py`, que anota el tamaño en DynamoDB.

### Copias de seguridad
- **Manuales** (📌): cuando el usuario quiera, con nombre. No rotan.
- **Automáticas** (🔁): el usuario elige **cada cuánto**: de 5 a 60 minutos, de 5 en 5, o desactivadas.
  Se guarda **solo la más reciente**: cada nueva reemplaza a la anterior (primero se crea la nueva,
  luego se borra la vieja). Las revisa `world_scheduled_backups.py` cada 5 minutos; cada mundo se
  "aparta" con una escritura condicional, así dos vueltas encimadas no copian el mismo mundo dos veces.
  El autosave del servidor también es cada 5 minutos, para que haya algo nuevo que copiar.
  Los mundos de antes (con `backupIntervalHours`) quedan en una copia por hora.
- Se hacen **copiando dentro de S3** la versión más nueva del mundo (el slot de seguridad durante la
  partida, el mundo principal fuera de ella): no hace falta tener el servidor encendido.
- Si el mundo **no cambió** desde la última copia automática, no se copia (ahorra espacio).
- **Regla de espacio** antes de cada copia:
  ```
  espacio_nuevo = usado − (copia automática más vieja, si ya hay N) + copia nueva
  ```
  Debe caber en 1 GB + los GB reservados. Si cabe, se crea la nueva y
  **después** se borra la vieja (nunca hay un momento sin copias). Si no cabe, **no se copia**,
  se muestra el motivo en la página y se manda un **correo por SES** pidiendo borrar copias o reservar más GB.
  Máximo **un correo al día** por usuario.
- **Restaurar** una copia: antes se guarda automáticamente una copia del mundo actual ("Antes de restaurar").
  No se puede restaurar ni borrar un mundo que está en uso.

### Plantillas de configuración de Minecraft
Cada usuario crea **plantillas** (hasta 10) con las opciones de `server.properties`, por ejemplo
"Survival difícil" o "Creativo con amigos". **No son de un mundo:** al encender, el usuario elige un mundo
**y** una plantilla, y se combinan. Al encender se toma una "foto" de la plantilla: si después se edita,
el cambio aplica en la siguiente sesión. Las opciones las define `minecraft_settings.py`:

| Opción | Valores | Por defecto |
|---|---|---|
| `motd` (nombre en la lista de servidores) | texto, máx. 59 | `Servidor de Spawn Cloud` |
| `max-players` | 1 a 100 | 20 |
| `difficulty` | peaceful, easy, normal, hard | easy |
| `gamemode` / `force-gamemode` | survival, creative, adventure, spectator / sí-no | survival / no |
| `hardcore`, `generate-structures`, `level-seed`, `level-type`* | | no, sí, vacía, normal |
| `pvp`, `allow-flight`, `allow-nether`, `enable-command-block` | sí/no | sí, no, sí, no |
| `spawn-protection` | 0 a 64 | 16 |
| `view-distance`, `simulation-distance` | 3 a **16** (Minecraft permite 32, pero agota la RAM) | 10 |
| `player-idle-timeout` | 0 a 120 min | 0 |
| `online-mode` | sí/no (si es "no", cualquiera puede usar el nombre de otro) | sí |
| `white-list`, `enforce-whitelist` | sí/no | no |
| `ops`, `whitelist` | listas de nombres (30 y 100 máx.) | vacías |

\* Solo tienen efecto cuando el mundo se **genera** por primera vez.

- **Validación estricta:** solo esas llaves (no se puede tocar el puerto, RCON ni `level-name`), tipos
  exactos y rangos. `name` y `settings` son obligatorios; `PUT` reemplaza toda la plantilla: lo que no
  se mande vuelve al valor por defecto.
- **Datos:** `pk = USER#<userId>`, `sk = TEMPLATE#<templateId>` con `name` y `settingsJson` (solo lo que
  difiere del valor por defecto). El servidor guarda `templateId` y `templateName` de la sesión.
- **Endpoints** (Lambda `templates-api`):

  | Método | Ruta | Qué hace |
  |---|---|---|
  | GET | `/plantillas` | Plantillas del usuario y el esquema de opciones |
  | POST | `/plantillas` | Crear `{"name", "settings"}` |
  | PUT | `/plantillas/{templateId}` | Reemplazar `{"name", "settings"}` |
  | DELETE | `/plantillas/{templateId}` | Borrar |
- **Cómo llega a la instancia:** `server-start` arma **todas** las opciones y las manda en el user data
  como **JSON en base64** (un texto del usuario nunca se interpreta en bash). En la instancia,
  `apply-settings.py` las escribe en `server.properties` (escapando acentos y emojis como `\uXXXX`) y
  `sync-lists.py` aplica `ops` y `whitelist` por RCON (`op`/`deop`, `whitelist add/remove`), porque
  Minecraft resuelve el UUID de cada nombre.
- El user data va **comprimido con gzip** (límite de 16 KB de EC2; cloud-init lo descomprime solo).
- `ops.json`, `whitelist.json` y las listas de baneados se guardan junto con el mundo.

### Endpoints (protegidos con Cognito, una sola Lambda: `worlds_api.py`)
| Método | Ruta | Qué hace |
|---|---|---|
| GET | `/mundos` | Mundos, copias y espacio usado |
| POST | `/mundos` | Crear mundo `{"name"}` |
| PATCH | `/mundos/{worldId}` | `{"name", "backupIntervalMinutes"}` |
| DELETE | `/mundos/{worldId}` | Borrar mundo y sus copias |
| POST | `/mundos/{worldId}/copias` | Copia manual `{"label"}` |
| DELETE | `/mundos/{worldId}/copias/{backupId}` | Borrar copia |
| POST | `/mundos/{worldId}/copias/{backupId}/restaurar` | Restaurar copia |
| POST | `/almacenamiento/reservar` | Reservar GB `{"gb"}` (descuenta saldo; 402 si no alcanza) |
| PUT | `/almacenamiento/renovacion` | GB a renovar al vencer `{"renewGb"}` |

### Correo (SES)
En `cdk.json`: `ses_domain` (tu dominio **ya verificado en SES en us-east-1**) y `ses_from_address`
(por ejemplo `avisos@tudominio.com`). La cuenta debe estar **fuera del sandbox** de SES para mandar a
cualquier usuario. El correo del usuario se toma de su login (Cognito) la primera vez que usa la página.

**Cognito también manda con SES**: los códigos de registro, de recuperar contraseña, etc. salen de
`ses_from_address` (no del remitente de Cognito, limitado a ~50 al día). Mientras la cuenta siga en el
**sandbox de SES, nadie que no esté verificado en SES podrá registrarse**: pide el acceso de producción
antes de abrir la página.

**Plantilla de correo** (`lambdas/shared/python/email_template.py`): la usan los avisos (copia
fallida, guardado rechazado, vencimiento) y los mensajes de Cognito (trigger `custom_message.py`).
Colores de la página, franja de terreno e íconos (Fluent Emoji) tomados de `SITE_URL/img/icons/`.

### Datos en DynamoDB
| pk | sk | Contenido |
|---|---|---|
| `USER#<userId>` | `WORLD#<worldId>` | nombre, versión, tamaño, configuración de copias, `backupShard` + `nextBackupAt` |
| `USER#<userId>` | `BACKUP#<worldId>#<backupId>` | nombre, tipo (auto/manual), tamaño, ruta en S3 |
| `USER#<userId>` | `PROFILE` | además: `storageExtraGb`, `storagePeriodEnd`, `storageRenewGb`, `storageNoticeFor` |
| `USER#<userId>` | `STORAGE#<ulid>` | compra o renovación: GB, centavos, fin del periodo |

Índices dispersos: **`BackupIndex`** (mundos con copias automáticas, por `nextBackupAt`) y
**`StorageIndex`** (usuarios con GB reservados, para la renovación).

> ⚠️ DynamoDB solo permite **crear un índice por actualización** de una tabla existente. En el primer
> deploy no importa (la tabla se crea con todos). Si ya la tenías creada sin estos índices, agrégalos
> de uno en uno (un `cdk deploy` por índice).

## Cómo funcionan las recargas

```
Usuario ──POST /recargas──▶ Lambda crear ──▶ pey crea el cobro CoDi con QR
   │                                           │
   │ paga en la app de su banco                ▼
   │                          pey ──POST /webhooks/pey──▶ Lambda webhook
   │                                                       │ verifica firma
   │                                                       │ acredita saldo (una sola vez)
   │                                                       ▼
   └──GET /recargas/{id} cada 3 s──▶ Lambda estado ──▶ DynamoDB (solo lectura)
                                                           ▲
   EventBridge Scheduler ──cada 10 min──▶ Lambda conciliar ┘
                       (red de seguridad: busca pendientes y le pregunta a pey)
```

**Dos formas de pagar** (`POST /recargas` con `"method"`):
- **`qr`** (por defecto): `POST /codi/qr` de pey; la página muestra el QR. Además, **DynamoDB Streams**
  dispara `recharge-qr-email` con cada recarga nueva por QR (filtro: `INSERT`, `sk` empieza con
  `RECHARGE#`, `method = qr`) y manda el QR por correo (SES, imagen incrustada con `cid:`), por si el
  usuario recarga la página. Si recarga la página igual, el cobro pendiente vuelve a aparecer con su QR.
- **`phone`**: `POST /codi/pn` de pey con el celular a 10 dígitos; la solicitud de cobro llega a la app
  bancaria de ese número. El webhook es `codi.pn.payment_received` (se busca por `transactionId`) y la
  conciliación usa `GET /transaction/{id}`. Para que nadie use la cuenta para mandar cobros a números
  ajenos: el celular se guarda en el perfil y solo se puede cambiar una vez cada 24 h, y hay un máximo de
  5 cobros al celular por día.
- **Doble clic:** el botón se bloquea mientras se crea el cobro, y el backend tiene un enfriamiento de 15 s
  por usuario (escritura condicional en el perfil): tres clics seguidos crean un solo cobro.
- Las recargas guardan el vencimiento del cobro en `qrExpiresAt`, no en `expiresAt`: ese es el atributo TTL
  de la tabla y DynamoDB borraba las recargas del historial días después.
- En Discord: `/recargar monto metodo:celular [celular]` (sin número usa el que ya tenías guardado).

Tres capas para que ningún pago se pierda:

1. **Webhook** (`pey_webhook.py`): pey avisa en segundos. Es el camino normal.
2. **Polling ligero** (`recharge_status.py`): la página pregunta cada 3 s, pero **solo lee DynamoDB**;
   nunca llama a pey. Se entera en cuanto el webhook o el conciliador acreditan.
3. **Red de seguridad** (`recharge_reconcile.py`): EventBridge Scheduler la ejecuta cada 10 minutos
   (configurable en `cdk.json` con `reconcile_every_minutes`). Funciona aunque nadie tenga la página abierta:
   - Busca recargas pendientes en el índice `PendingIndex`. **Si no hay, termina sin llamar a pey.**
   - Ignora recargas de menos de 1 minuto (le da tiempo al webhook).
   - Por cada pendiente, le pregunta a pey los pagos de su QR y los acredita (sin duplicar).
   - Si una recarga pasa 1 hora sin pagos, la marca `EXPIRED` y deja de consultarla.
     Si después llegara un pago tardío por webhook, se acredita igual.
   - Revisa máximo 50 recargas por ejecución para no saturar la API de pey.
   - Si acredita algo, escribe un WARNING con la palabra **`CONCILIADO`** en sus logs:
     eso significa que el **webhook está fallando** y hay que revisarlo.

Otros detalles:

- **Solo QR:** no se aceptan cobros push (notificación a un celular) para evitar que alguien mande
  cobros a números ajenos. Si llega un webhook de push, se ignora.
- **Endpoints** (protegidos con Cognito, salvo el webhook):
  - `POST /recargas`: crea el QR. Body `{"amount": 100}`.
  - `GET /recargas?limit=20&nextToken=...`: historial del usuario, del más reciente al más viejo, paginado.
  - `GET /recargas/{id}`: estado de una recarga.
  - `GET /saldo`: saldo actual.
  - `POST /webhooks/pey`: público, protegido con la firma de pey.
- **Firma:** pey firma cada webhook con el estándar *Standard Webhooks*. Si la firma no coincide
  o tiene más de 5 minutos, se rechaza con 401.
- **Sin dobles cobros:** cada pago se guarda con su `transactionId` de pey dentro de una transacción
  de DynamoDB. Si el mismo pago llega dos veces (reintento del webhook o el conciliador),
  la segunda vez no suma nada.
- **Saldo en centavos:** se guarda como entero (`balanceCents`) para evitar errores de redondeo.
- **La tabla `spawncloud` NO se borra con `cdk destroy`** (tiene saldos de usuarios) y tiene respaldo
  continuo (point-in-time recovery). Si de verdad quieres borrarla, hazlo a mano en la consola.

### Tabla DynamoDB (`spawncloud`)

| pk | sk | Contenido |
|---|---|---|
| `USER#<userId>` | `PROFILE` | `balanceCents` |
| `USER#<userId>` | `RECHARGE#<rechargeId>` | monto, estado (`PENDING`/`PAID`/`EXPIRED`), referencia de pey, `pendingShard` mientras esté pendiente |
| `REF#<id de pey>` | `RECHARGE` | para encontrar la recarga desde el webhook |
| `PAYMENT#<transactionId>` | `PAYMENT` | cada pago acreditado (evita duplicados) |

**Recargas dentro del usuario:** todas las recargas de un usuario comparten `pk = USER#<userId>`, así que
su historial es un solo `Query` con `begins_with(sk, "RECHARGE#")`. El `rechargeId` es un **ULID**
(sus primeros caracteres son la fecha), por lo que ordenar por `sk` es ordenar por fecha. Además, como la
llave incluye al usuario del token, nadie puede leer recargas ajenas aunque adivine un ID.

**`PAYMENT#` es global a propósito:** funciona como candado para que un pago solo se acredite una vez en
todo el sistema, sin importar a qué usuario se intente acreditar.

**Índice `PendingIndex` (disperso):** llave `pendingShard` + `createdAt`. Solo contiene las recargas
que tienen el atributo `pendingShard`, que se pone al crear la recarga y se borra al pagarse o expirar.
Así el conciliador encuentra las pendientes sin leer toda la tabla.

## Cómo funciona el login

1. La página manda al usuario a la página de login de Cognito (flujo *Authorization Code + PKCE*).
2. Tras iniciar sesión, Cognito lo regresa a `https://app.tudominio.com/?code=...`.
3. `app.js` cambia ese `code` por los tokens en `/oauth2/token`.
4. Para llamar a la API manda el **ID token** en el header `Authorization`.
5. La HTTP API tiene un **authorizer JWT** apuntando al User Pool: API Gateway valida firma,
   emisor, audiencia (el client id de la página) y expiración antes de ejecutar la Lambda.
   Un token inválido recibe 401 sin que se ejecute código nuestro.
6. Las Lambdas reciben el evento en formato 2.0 y leen al usuario de
   `event["requestContext"]["authorizer"]["jwt"]["claims"]` (`common.claims`).
   `claims["sub"]` es el ID del usuario en DynamoDB.
7. CORS lo maneja API Gateway (solo tu dominio y `localhost:8000`). La API tiene un límite
   de 50 peticiones/s (ráfaga 100) en el stage; el WAF solo protege CloudFront.

## Agregar endpoints protegidos

En `spawncloud/web_stack.py`:

```python
route("/recargar", "POST", recargar_fn)              # protegida con Cognito
route("/webhooks/otro", "POST", otro_fn, public=True)  # pública
```

Si una Lambda atiende varias rutas, enruta con `common.route_key(event)` (ej. `"PUT /plantillas/{templateId}"`).

## Actualizar el frontend

Edita los archivos de `frontend/` y corre `cdk deploy`. CDK los sube a S3 y limpia la caché de CloudFront.

## Probar la página en tu PC (opcional)

`http://localhost:8000` ya está permitido en Cognito y en la API. Crea `frontend\config.json`
con los valores de las salidas del deploy (no lo subas a Git, el deploy genera el suyo):

```json
{
  "region": "us-east-1",
  "userPoolId": "us-east-1_XXXXXXX",
  "clientId": "XXXXXXXXXXXXXXXXXXXXXXXXXX",
  "loginDomain": "spawncloud-login.auth.us-east-1.amazoncognito.com",
  "apiUrl": "https://XXXXXXXX.execute-api.us-east-1.amazonaws.com/"
}
```

```cmd
cd frontend
python -m http.server 8000
```

> Nota: si un 401 del authorizer llega sin headers de CORS, el navegador lo muestra como
> "error de red". La página revisa la expiración del token antes de llamar para evitarlo.

## Pruebas automáticas

Simulan AWS con [moto](https://github.com/getmoto/moto) (no tocan tu cuenta ni pey):

```cmd
pip install -r requirements-dev.txt
python tests\test_recharges.py
python tests\test_servers.py
python tests\test_worlds.py
python tests\test_settings.py
python tests\test_emails.py
python tests\test_forge.py
python tests\test_ai.py
python tests\test_discord.py
```

Cubren firma de webhooks, cobros sin duplicar, conciliación, historial, encendido con saldo mínimo,
taxímetro (bloqueo optimista, sin redondeo acumulado, saldo nunca negativo), inactividad, apagados,
mundos, copias con rotación, regla de espacio, correos por SES, reservas y renovación de almacenamiento,
guardados con tope (sessions/), mundos Forge y mods,
plantillas de configuración (validación, escape, user data), modo económico (flota Spot, sin capacidad,
interrupción), modpacks con IA (con un modelo simulado) y el bot de Discord (firma, vínculo y comandos).

## Borrar todo

```cmd
cdk destroy
```

El bucket de mundos y la tabla `spawncloud` **no** se borran con el stack (guardan datos de usuarios).
El User Pool y el bucket del sitio se borran con el stack (ideal para el hackatón); en producción cambia el
`removal_policy` del User Pool a `RETAIN`. La tabla `spawncloud` **no** se borra porque guarda saldos.
Si vuelves a desplegar después de un `cdk destroy`, bórrala antes a mano o el deploy fallará
porque ya existe una tabla con ese nombre.

## Diseño de la página

- `frontend/index.html`, `styles.css`, `app.js`: SPA sin librerías con pestañas (`#servidor`, `#mundos`,
  `#plantillas`, `#saldo`) y una portada para quien no ha iniciado sesión.
- Colores tomados del login administrado de Cognito (modo oscuro), para que login y página se vean iguales.
- El login administrado usa el **tema oscuro** (`colorSchemeMode: DARK` en `CfnManagedLoginBranding`).
- Toda la página usa la fuente retro **Press Start 2P** (Google Fonts, licencia OFL); el tamaño base es
  de 11 px porque la letra es ancha.
- Dinero siempre como **$1,000.00MXN** (`money()` en la página y `mxn()` en las Lambdas).
- Confirmaciones con una ventana propia (`ask()`), no con el `confirm()` del navegador.
- Todos los campos tienen un ejemplo con el formato `p. ej: …`.
- **Íconos:** [Fluent Emoji 3D](https://github.com/microsoft/fluentui-emoji) de Microsoft, con
  licencia MIT (el aviso va en `frontend/img/icons/LICENSE-fluentui-emoji.txt`, que se publica junto con los íconos).
  `tools/icons.py` dice qué emoji va en cada lugar y arma composiciones: las computadoras de los
  planes (entre mejor el plan, mejor el equipo), la calavera en llamas de Extremo y las teclas de
  encender/apagar. La taza de "Java Edition" es la taza genérica de Fluent, no el logo de Java. Para regenerarlos:
  clona el repositorio de Fluent Emoji y corre `python tools/icons.py ruta/a/fluentui-emoji`.
- Pie de página y correos con el aviso que pide Mojang: no es un producto oficial de Minecraft.
