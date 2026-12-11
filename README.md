# Spawn Cloud

### Tu servidor de Minecraft en minutos, pagado con CoDi y sin configurar nada

## Resumen

Spawn Cloud le da a cualquier persona en México su propio servidor de Minecraft: Java Edition en minutos, pagado por hora con saldo que recarga por CoDi desde la app de su banco, sin tarjeta. No hay nada que configurar: el servidor se enciende con un clic o un comando de Discord, y un agente de IA arma modpacks de Forge con todas sus dependencias resueltas, listos para jugar.

**Pruébalo en [spawncloud.buildersitsh.com](https://spawncloud.buildersitsh.com)**

Los servidores rentados cobran mensualidad aunque nadie entre, piden tarjeta de crédito y configurarlos con mods toma horas. Eso deja fuera justo a quien más juega: niños y adolescentes sin tarjeta propia. Spawn Cloud cobra por minuto solo mientras el servidor está encendido, se apaga solo cuando nadie juega, guarda el mundo en la nube y se paga con CoDi, que funciona con cualquier cuenta bancaria en México.

## Paga con CoDi, sin tarjeta

CoDi es la única forma de pagar en Spawn Cloud, y es lo que hace que el producto sirva para quien no tiene tarjeta. Se recarga saldo y con ese mismo saldo se pagan las horas de servidor, los GB extra y los modpacks con IA.

- **Sin datos de tarjeta:** el pago se autoriza en la app del banco. Spawn Cloud nunca ve ni guarda datos bancarios, y no hay cargos recurrentes.
- **Pensado para familias:** un adolescente le pide a su mamá o papá que escanee el QR o acepte el cobro en su celular. El saldo prepagado funciona como tope de gasto.
- **Montos pequeños:** desde $10.00MXN, que en modo económico alcanzan para 8 horas con el plan de 4 GB.
- **Dos formas de pagar, en la web y en Discord:** QR para escanear, o cobro directo al número de celular registrado en CoDi.
- **Probado con pagos reales:** las recargas por QR ya se acreditan en producción con la API de pey.

El saldo nunca se acredita dos veces ni queda negativo, aunque el webhook llegue repetido, tarde o nunca.

- **Recarga:** `recharge-create` pide a pey un cobro CoDi, por QR o al celular, con el monto y un ID propio, y lo guarda como pendiente en DynamoDB.
- **QR por correo:** un DynamoDB Stream detecta cada recarga nueva por QR y una Lambda manda el código por SES como imagen incrustada, por si el usuario recarga la página o paga desde otro dispositivo.
- **Sin QR duplicados:** un candado de 15 segundos por usuario en DynamoDB y el botón bloqueado mientras se crea el cobro. Al celular se permiten 5 cobros al día y el número solo cambia una vez cada 24 horas.
- **Webhook:** `pey-webhook` es la única ruta pública. Verifica la firma (Standard Webhooks) y acredita el saldo con una escritura condicional: un reintento del mismo pago no suma otra vez. Acepta los eventos de QR y de cobro al celular.
- **Conciliación:** cada 10 minutos `recharge-reconcile` pregunta a pey por los cobros pendientes. Si un pago llegó pero el webhook se perdió, lo acredita; si el cobro venció sin pago, lo marca como expirado.
- **Taxímetro:** cada minuto `server-meter` cobra lo jugado a cada servidor encendido, con bloqueo optimista para que dos ejecuciones no cobren el mismo minuto. Si el saldo se acaba, guarda el mundo y apaga el servidor.
- **Cobros desde el saldo:** los GB adicionales ($2.00MXN por GB por 30 días) y los modpacks con IA se descuentan del mismo saldo, siempre en transacciones de DynamoDB.

La llave de la API de pey vive en Secrets Manager; no está en el código ni en el navegador.

## Para cualquier jugador, con o sin experiencia

Spawn Cloud quita las tres barreras que dejan fuera a la mayoría: la mensualidad, la tarjeta y el conocimiento técnico. Sirve igual a quien nunca ha montado un servidor que a quien ya lo hace a mano.

| Usuario | Qué gana |
| --- | --- |
| Niños y adolescentes | Su propio servidor sin tarjeta: piden la recarga a sus papás por CoDi |
| Padres | Pagan desde la app de su banco, con un tope de gasto prepagado y sin suscripción |
| Jugadores sin experiencia técnica | Nada que configurar: Forge, mods, dependencias, puertos y copias los maneja la plataforma |
| Jugadores avanzados | Modpacks propios de Modrinth, plantillas de configuración y control rápido desde Discord |

### Cómo se usa

Un jugador pasa de crear su cuenta a jugar con sus amigos en unos minutos:

1. **Crea su cuenta** con el login administrado de Cognito y confirma su correo con un código.
2. **Recarga saldo con CoDi** desde $10.00MXN hasta $1,000.00MXN: escanea un QR con la app de su banco o acepta el cobro en su celular, y el saldo se acredita en segundos.
3. **Crea un mundo** Vanilla o Forge y elige su versión de Minecraft, que queda fija para ese mundo. Cada usuario tiene 1 GB gratis para mundos y copias de seguridad, y puede reservar más GB por 30 días.
4. **Elige o arma un modpack.** Puede agregar mods de Modrinth uno por uno, o pedirle a la IA un modpack de hasta 15, 30 o 45 mods ($2.50MXN, $5.00MXN o $7.50MXN).
5. **Enciende el servidor:** elige plan (4, 8 o 16 GB de RAM), modo (estable, o económico a mitad de precio), mundo y una plantilla de configuración (dificultad, modo de juego, lista blanca, administradores). En unos minutos recibe la dirección para conectarse.
6. **Juega.** El taxímetro cobra por minuto mientras el servidor está encendido, y la página dice "Encendido" en cuanto Minecraft ya acepta jugadores. Si nadie juega durante el tiempo elegido (5 a 60 minutos), el servidor guarda el mundo y se apaga solo.

### Dos planes, los dos persistentes

El modo económico se creó para quien busca lo más accesible: cuesta la mitad porque usa capacidad ociosa. Si en ese momento no hay capacidad, no enciende y la página lo avisa; el modo estable siempre está disponible.

| RAM | Estable (por hora) | Económico (por hora) |
| --- | --- | --- |
| 4 GB | $2.50MXN | $1.25MXN |
| 8 GB | $5.00MXN | $2.50MXN |
| 16 GB | $7.50MXN | $3.75MXN |

En los dos modos el mundo se guarda en la nube al apagar y cada 5 minutos en un slot de seguridad, así que nunca se empieza de cero. Para entrar a un mundo con mods, cada jugador descarga el modpack como archivo .mrpack y lo abre en Modrinth App, Prism Launcher o CurseForge.

## Lo que hace distinto a Spawn Cloud

Tres ideas hacen que Spawn Cloud se sienta distinto a rentar un servidor: un agente que arma modpacks completos a partir de una frase, un bot que vive donde ya está la comunidad gamer y un sistema que no deja perder partidas.

### Agente IA de modpacks

El modelo solo propone mods; el código decide cuáles entran. Por eso un modpack de la IA no trae mods abandonados, en beta o que rompan el servidor.

El usuario escribe lo que quiere, elige tamaño y versión de Minecraft. `ai-modpacks-api` valida la petición, revisa saldo y límites, y lanza a `ai-modpack-agent` en segundo plano. El agente es un ciclo con la API Converse de Bedrock y Claude Haiku 5.5, con cuatro herramientas: buscar mods, agregar, quitar y terminar. La página muestra el avance ("Armando tu modpack · 12/30 mods").

Cada vez que el modelo intenta agregar un mod, el código lo rechaza y le explica por qué si:

- tiene menos de 100,000 descargas en Modrinth;
- él o alguna de sus dependencias no tiene versión estable para esa versión de Minecraft;
- solo funciona en el cliente;
- Modrinth lo declara incompatible con algo ya agregado (en los dos sentidos);
- no cabe en el tamaño elegido contando dependencias.

**Dependencias resueltas de verdad.** Modrinth no siempre declara todas las dependencias de un mod. Por eso el código abre el .jar de cada mod con peticiones HTTP Range (lee solo el índice y `META-INF/mods.toml`, no el archivo completo), obtiene las dependencias que Forge exigirá al arrancar, incluidas las empaquetadas dentro del jar, y busca y verifica en Modrinth el proyecto que las provee. También revisa los datos de generación de mundo del jar: si una estructura usa el registro de otro mod, ese mod también entra. El usuario recibe un modpack que arranca a la primera.

**Filtros de seguridad para un público joven.** Antes de llegar al modelo, cada pedido pasa por dos capas:

- un filtro local que normaliza el texto (acentos, leetspeak, letras separadas) y detecta groserías, contenido sexual e intentos de manipular al agente;
- Amazon Bedrock Guardrails, con filtros de contenido sexual, odio, insultos y ataques de prompt, más una lista de groserías en español.

Un pedido bloqueado no se cobra y suma un punto al límite diario. Además, el pedido llega al modelo dentro de un delimitador aleatorio, el agente solo puede tocar la lista de mods y el nombre que propone también se revisa.

| Tamaño | Precio | Costo estimado del modelo |
| --- | --- | --- |
| Hasta 15 mods | $2.50MXN | \~$0.20MXN |
| Hasta 30 mods | $5.00MXN | \~$0.40MXN |
| Hasta 45 mods | $7.50MXN | \~$0.60–1.30MXN |

Se cobra solo si sale bien (mínimo 5 mods) y se paga el paquete que corresponde a lo entregado: si pidió 45 y salieron 22, paga $5.00MXN. El cobro, el modpack y el cierre del trabajo se guardan en una sola transacción. Uno a la vez por usuario. Como protección contra uso indebido, cada intento que termina sin suficientes mods (sin cobro) suma un punto; con 5 puntos en el día el agente ya no acepta más hasta mañana.

### Bot de Discord

Los grupos de amigos ya se organizan en Discord, así que todo lo importante también se hace ahí, sin abrir la página: `/estado`, `/encender`, `/apagar`, `/recargar` (QR de CoDi como imagen o cobro al celular) y `/saldo`. Las respuestas solo las ve quien escribió el comando, y al encender, el mundo y la plantilla se autocompletan con los del usuario.

- **Vincular sin contraseñas:** con sesión en la página se genera un código de 8 caracteres que vence en 10 minutos y sirve una sola vez; en Discord se escribe `/vincular`. Así se prueba que la misma persona controla las dos cuentas.
- **Firma verificada:** Discord firma cada petición con Ed25519. El endpoint la revisa (y que no tenga más de 5 minutos) antes de hacer cualquier cosa; la verificación está escrita en Python puro, sin librerías nativas.
- **Las mismas reglas que la página:** el bot no tiene lógica propia. Responde "pensando…" en menos de 3 segundos y un worker invoca las mismas Lambdas de la API con el usuario vinculado, así que saldo mínimo, planes, Forge, modo económico y montos de CoDi se validan igual.
- **Sin cobros duplicados:** el worker no se reintenta solo, para que un `/recargar` nunca genere dos QR.

### Slot de seguridad

Mientras el servidor está encendido, el mundo se respalda cada 5 minutos en un slot de seguridad aparte; el mundo principal solo se reemplaza cuando el servidor se apaga bien. Si la máquina falla o se pierde la capacidad ociosa antes de terminar, la página ofrece recuperar la partida desde el slot o descartarla, y no deja encender ese mundo hasta decidir. Las copias manuales se hacen con el servidor encendido y toman la versión más reciente.

## Ingeniería y arquitectura cloud

La plataforma está hecha para costar casi nada cuando nadie juega y para que el dinero cuadre siempre. Toda la infraestructura es código: AWS CDK en Python, unos 280 recursos.

### Arquitectura

Todo es serverless salvo el servidor de juego, que es una EC2 Graviton que solo existe mientras alguien juega. El stack completo se despliega con un solo `cdk deploy`.

| Capa | Servicios | Qué hace |
| --- | --- | --- |
| Sitio y login | Route 53, ACM, CloudFront + WAF, S3, Cognito, SES | Sirve la página con dominio propio y HTTPS; login administrado en tema oscuro con correos propios |
| API | API Gateway HTTP API, Lambda (Python) | Autorizador JWT de Cognito; una Lambda por área: servidor, mundos, modpacks, plantillas, recargas y modpacks IA |
| Servidor de juego | EC2 Graviton (bajo demanda, o Spot con EC2 Fleet), CloudWatch, EventBridge, SSM | Minecraft + Forge + mods; avisa cuando de verdad arrancó (o por qué falló); guardar y apagar sin SSH |
| Datos | DynamoDB (con Streams), S3, Secrets Manager | Una sola tabla para todo; mundos y copias en S3; llave de pey en Secrets Manager; el Stream dispara el correo del QR |
| Agente IA | Lambda, Amazon Bedrock (Claude Haiku 5.5), Bedrock Guardrails | Arma modpacks en segundo plano con herramientas que validan cada mod |
| Bot de Discord | API Gateway, Lambda | Slash commands firmados con Ed25519; ejecuta cada comando con las mismas Lambdas de la API |
| Tareas programadas | EventBridge Scheduler | Taxímetro (1 min), copias (5 min), conciliación de pagos (10 min), renovación de almacenamiento (15 min) |

El diagrama de abajo muestra cómo se conectan.

![Diagrama de arquitectura de Spawn Cloud](docs/arquitectura.png)

### Componentes cloud

- **Entrada (Route 53, ACM, CloudFront, WAF, S3):** la página es estática en S3, servida por CloudFront con HTTPS y dominio propio. WAF frena abusos antes de que lleguen a la API.
- **Identidad (Cognito, SES):** login administrado con verificación de correo. SES manda los correos propios: códigos, avisos y el QR de cada recarga.
- **API (API Gateway HTTP API, Lambda):** un autorizador JWT de Cognito protege cada ruta y cada área tiene su propia Lambda con permisos mínimos. Solo el webhook de pey y el endpoint de Discord son públicos, y los dos verifican firmas.
- **Datos (DynamoDB, DynamoDB Streams, S3, Secrets Manager):** saldo, servidores, mundos y recargas viven en una sola tabla, con escrituras condicionales y transacciones para que el dinero siempre cuadre. Streams dispara el correo del QR. S3 guarda mundos, copias y el slot de seguridad. La llave de pey está en Secrets Manager.
- **Servidor de juego (EC2 Graviton, EC2 Fleet, SSM):** cada servidor es una máquina ARM que se crea al encender y se termina al apagar, así que no hay costo con nadie jugando. En modo económico, EC2 Fleet elige entre varios tipos y zonas. SSM guarda y apaga sin abrir SSH.
- **Eventos y monitoreo (EventBridge, EventBridge Scheduler, CloudWatch):** EventBridge recibe los cambios de estado de cada máquina y los avisos de interrupción. Una métrica de CloudWatch confirma que Minecraft ya arrancó y que sigue vivo. Scheduler corre el taxímetro, las copias, la conciliación de pagos y la renovación de espacio.
- **IA (Amazon Bedrock, Bedrock Guardrails):** el agente corre en una Lambda en segundo plano con la API Converse; Guardrails revisa cada pedido antes de que llegue al modelo.
- **Pagos (pey y CoDi):** pey crea los cobros por QR o al celular y avisa por webhook; una conciliación periódica cubre cualquier aviso perdido.
- **Pruebas de resiliencia (AWS FIS):** un experimento simula la interrupción de una máquina del modo económico para comprobar que el mundo se guarda.

### Modo económico con instancias Spot

Al encender, el usuario elige entre dos modos. El **estable** usa una EC2 bajo demanda que nadie interrumpe. El **económico** cuesta la mitad porque usa instancias Spot: capacidad sobrante de AWS que AWS puede reclamar con 2 minutos de aviso.

- **Lanzamiento con EC2 Fleet:** una flota `instant`, solo Spot, con la estrategia `price-capacity-optimized` entre tres tipos Graviton equivalentes (m7g, m6g y m8g del mismo tamaño) en todas las zonas. Así casi siempre hay lugar, y se elige la opción con menos riesgo de interrupción.
- **Sin capacidad, no enciende:** el modo económico nunca se cambia solo a bajo demanda. El servidor regresa a apagado y la página dice que por ahora no hay capacidad para el modo económico.
- **Si AWS reclama la máquina:** la instancia vigila el aviso en su metadata, detiene Minecraft, guarda el mundo y se apaga. En paralelo, EventBridge avisa al backend, que marca el servidor y cobra hasta el segundo en que terminó. La página explica qué pasó y sugiere el modo estable.
- **Mismo cobro por minuto:** el taxímetro no cambia; cada servidor guarda su tarifa al encender.

Para probarlo sin esperar una interrupción real, el stack incluye un experimento de AWS FIS que manda el aviso de 2 minutos a una instancia marcada para pruebas.

### Seguridad y decisiones técnicas

Un servidor con mods ejecuta código de terceros, así que cada instancia está aislada de las demás y de los datos de otros usuarios.

- **Cada instancia solo escribe en su propia carpeta.** La política de IAM limita la subida a `sessions/${aws:userid}/*` (rol + ID de instancia). El mundo y los mods llegan por URLs prefirmadas de 1 hora; la instancia no puede leer ni borrar nada más.
- **El tope de espacio lo aplica el backend, no la instancia.** Cada guardado llega a `sessions/` y `world-saved` decide si cabe antes de copiarlo a `worlds/`. Si no cabe, el usuario conserva la versión anterior y recibe un correo.
- **Mods verificados:** cada archivo se descarga del CDN de Modrinth y se comprueba con su hash sha512 antes de instalarlo; los nombres de archivo se limpian.
- **Sin SSH:** el firewall solo abre el puerto 25565. El backend guarda y apaga por SSM.
- **Escrituras condicionales en todo lo que cuenta dinero o cupos:** saldo, tope de 5 modpacks, límite diario de la IA y copias automáticas. Ni con peticiones simultáneas se pasa de un límite.
- **Errores sin detalles internos:** la página nunca muestra rutas, ARNs ni trazas.
- **Aviso legal:** la página y los correos indican que no es un producto oficial de Minecraft ni está aprobado por Mojang o Microsoft. Los íconos de la página son Fluent Emoji de Microsoft (licencia MIT).

**Despliegue:** `cdk bootstrap` una vez por cuenta y después `npx cdk deploy`. El dominio, la zona de Route 53, el remitente de SES, los montos de recarga y el modelo de Bedrock se configuran en `cdk.json`.

La guía completa de despliegue, el funcionamiento de cada componente y las pruebas automáticas están en [docs/guia-tecnica.md](docs/guia-tecnica.md).

---

Spawn Cloud no es un producto oficial de Minecraft. No está aprobado por Mojang ni Microsoft ni asociado con ellos.
