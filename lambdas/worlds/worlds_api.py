"""/mundos y /almacenamiento: mundos, copias de seguridad y tope de espacio.

  GET    /mundos                                        lista mundos, copias y espacio usado
  POST   /mundos                                        crea un mundo   {"name": "Survival"}
  PATCH  /mundos/{worldId}                              configura       {"name", "backupIntervalMinutes"}
  DELETE /mundos/{worldId}                              borra el mundo y sus copias
  POST   /mundos/{worldId}/copias                       copia manual    {"label": "antes del dragón"}
  DELETE /mundos/{worldId}/copias/{backupId}            borra una copia
  POST   /mundos/{worldId}/copias/{backupId}/restaurar  restaura una copia
  POST   /mundos/{worldId}/recuperar                    usa el slot de seguridad (partida que terminó mal)
  DELETE /mundos/{worldId}/recuperar                    descarta el slot de seguridad
  POST   /almacenamiento/reservar                       compra GB       {"gb": 2}
  GET    /mods/versiones                                versiones de Minecraft con Forge
  GET    /mods/buscar?worldId=&q=                       busca mods en Modrinth para ese mundo
  POST   /mundos/{worldId}/mods                         agrega un mod  {"projectId"} (+ dependencias)
  DELETE /mundos/{worldId}/mods/{projectId}             quita un mod
  GET    /mundos/{worldId}/modpack                      mods del mundo como .mrpack (para los jugadores)
  PUT    /almacenamiento/renovacion                     GB para renovar {"renewGb": 1}

Almacenamiento prepagado: 1 GB gratis + GB reservados por 30 días. Todas las
compras de un periodo vencen en la fecha de la primera; las que se hacen a la
mitad se cobran proporcionales. La renovación la hace storage_renewal.

Una Lambda para todas las rutas: se enruta por routeKey.
"""

import json
import re
import time

from botocore.exceptions import ClientError

from common import (TABLE_NAME, cents_to_pesos, claims, mxn_cents, dynamodb, get_user_id, is_ulid, new_ulid,
                    response, route_key)
import modding
from modpacks_common import get_modpack, modpack_mods
from worlds_common import (
    AUTO_BACKUPS_KEPT,
    BACKUP_INTERVALS_MINUTES,
    BACKUP_SHARD,
    FREE_BYTES,
    GB,
    MAX_EXTRA_GB,
    MAX_WORLDS,
    PERIOD_SECONDS,
    PRICE_CENTS_PER_GB_MONTH,
    STORAGE_SHARD,
    WORLDS_BUCKET,
    bytes_to_gb,
    check_backup_fits,
    create_backup,
    delete_backup,
    delete_world_data,
    freshest_source,
    gb_needed,
    get_profile,
    get_world,
    list_backups,
    list_worlds,
    live_s3_key,
    num,
    period_active,
    profile_key,
    remember_email,
    renew_gb,
    reserve_price_cents,
    s3,
    storage_limit,
    storage_used,
    txt,
    world_key,
    world_object_head,
    backup_interval_minutes,
    world_quota,
    world_loader,
    world_mods,
    world_s3_key,
)
from servers_common import get_server
from minecraft_versions import VersionError, release_id

NAME_RE = re.compile(r"^[\w áéíóúÁÉÍÓÚñÑüÜ'.,()-]{1,40}$")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _body(event) -> dict:
    try:
        data = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError as err:
        raise ApiError(400, "JSON inválido") from err
    if not isinstance(data, dict):
        raise ApiError(400, "JSON inválido")
    return data


def _world_or_404(user_id: str, world_id: str) -> dict:
    if not is_ulid(world_id):
        raise ApiError(404, "Mundo no encontrado")
    world = get_world(user_id, world_id)
    if not world:
        raise ApiError(404, "Mundo no encontrado")
    return world


def _world_in_use(user_id: str, world_id: str) -> bool:
    # STARTING/RUNNING/STOPPING cuentan: la instancia todavía puede subir el mundo
    srv = get_server(user_id, consistent=True)
    return bool(srv and txt(srv, "worldId") == world_id and txt(srv, "status") != "STOPPED")


def _world_running(user_id: str, world_id: str) -> bool:
    """El servidor está encendido (RUNNING) con este mundo: requisito de las copias manuales."""
    srv = get_server(user_id, consistent=True)
    return bool(srv and txt(srv, "worldId") == world_id and txt(srv, "status") == "RUNNING")


def _world_public(user_id: str, w: dict, backups: list[dict], used: int, limit: int) -> dict:
    wid = txt(w, "sk").removeprefix("WORLD#")
    mine = [b for b in backups if txt(b, "sk").startswith(f"BACKUP#{wid}#")]
    quota = world_quota(w, used, limit)
    return {
        "worldId": wid,
        "name": txt(w, "name"),
        "version": txt(w, "worldVersion"),
        # Versión fija del mundo (al crearlo, o la de su primer arranque en mundos viejos)
        "gameVersion": txt(w, "gameVersion") or txt(w, "worldVersion") or None,
        "sizeGb": bytes_to_gb(num(w, "sizeBytes")),
        "lastSavedAt": num(w, "lastSavedAt") or None,
        # Slot de seguridad: último autoguardado de la partida en curso, o de una que
        # terminó sin guardado final (la página ofrece recuperarlo)
        "liveSavedAt": num(w, "liveSavedAt") or None,
        "liveSizeGb": bytes_to_gb(num(w, "liveSizeBytes")) if num(w, "liveSizeBytes") else None,
        "backupIntervalMinutes": backup_interval_minutes(w),
        "nextBackupAt": num(w, "nextBackupAt") or None,
        "lastBackupError": txt(w, "lastBackupError"),
        # Lo más que puede pesar este mundo; al 75% la página muestra la advertencia
        "maxSizeGb": bytes_to_gb(quota["maxBytes"]),
        "sizeWarning": quota["warning"],
        "lastSaveRejectedAt": num(w, "lastSaveRejectedAt") or None,
        "lastSaveRejectedGb": bytes_to_gb(num(w, "lastSaveRejectedBytes")) or None,
        "inUse": _world_in_use(user_id, wid),
        "running": _world_running(user_id, wid),
        "loader": world_loader(w),
        "forgeVersion": txt(w, "forgeVersion"),
        "mods": modding.public(world_mods(w)),
        "backups": [{
            "backupId": txt(b, "sk").split("#")[2],
            "label": txt(b, "label"),
            "kind": txt(b, "kind"),
            "sizeGb": bytes_to_gb(num(b, "sizeBytes")),
            "createdAt": num(b, "createdAt"),
        } for b in reversed(mine)],  # la más nueva primero
    }


def _storage_public(profile: dict, used: int, now: int) -> dict:
    active = period_active(profile, now)
    renew = renew_gb(profile, used) if active else 0
    return {
        "usedGb": bytes_to_gb(used),
        "limitGb": bytes_to_gb(storage_limit(profile)),
        "freeGb": bytes_to_gb(FREE_BYTES),
        "extraGb": num(profile, "storageExtraGb") if active else 0,
        "periodEnd": num(profile, "storagePeriodEnd") if active else None,
        "renewGb": renew,  # lo que de verdad se renovará: lo elegido o lo que ocupa, lo mayor
        "renewChosenGb": (num(profile, "storageRenewGb", num(profile, "storageExtraGb")) if active else 0),
        "renewCost": cents_to_pesos(renew * PRICE_CENTS_PER_GB_MONTH),
        "minRenewGb": gb_needed(used),
        "pricePerGbMonth": cents_to_pesos(PRICE_CENTS_PER_GB_MONTH),
        # Precio de 1 GB más en este momento (proporcional si ya hay periodo)
        "priceNextGb": cents_to_pesos(reserve_price_cents(1, profile, now)),
        "maxExtraGb": MAX_EXTRA_GB,
    }


def list_all(user_id: str) -> dict:
    profile = get_profile(user_id)
    worlds = list_worlds(user_id)
    backups = list_backups(user_id)
    # Igual que storage_used: mundo principal + slot de seguridad + copias
    used = (sum(num(w, "sizeBytes") + num(w, "liveSizeBytes") for w in worlds)
            + sum(num(b, "sizeBytes") for b in backups))
    limit = storage_limit(profile)
    return {
        "worlds": [_world_public(user_id, w, backups, used, limit) for w in worlds],
        "storage": _storage_public(profile, used, int(time.time())),
        "options": {"intervalsMinutes": BACKUP_INTERVALS_MINUTES, "maxWorlds": MAX_WORLDS},
    }


def create_world(user_id: str, body: dict) -> dict:
    name = str(body.get("name", "")).strip() or "Mi mundo"
    if not NAME_RE.match(name):
        raise ApiError(400, "Nombre inválido (1 a 40 letras, números o espacios)")
    # Igual que con las plantillas, dos POST simultáneos podrían pasarse por uno
    if len(list_worlds(user_id)) >= MAX_WORLDS:
        raise ApiError(409, f"Máximo {MAX_WORLDS} mundos. Borra uno para crear otro.")
    loader = body.get("loader", "vanilla")
    if loader not in ("vanilla", "forge"):
        raise ApiError(400, "loader debe ser vanilla o forge")
    item = {"name": {"S": name}, "sizeBytes": {"N": "0"}, "backupIntervalMinutes": {"N": "0"},
            "createdAt": {"N": str(int(time.time()))}, "loader": {"S": loader}}
    if loader == "forge":
        # Minecraft y Forge quedan fijos: un mundo con mods no se abre con otras versiones
        version, mods = body.get("version"), []
        if body.get("modpackId"):
            # El mundo recibe una copia: editar el modpack después no cambia este mundo
            pack = get_modpack(user_id, body["modpackId"])
            if not pack:
                raise ApiError(404, "Modpack no encontrado")
            version, mods = txt(pack, "gameVersion"), modpack_mods(pack)
        if not isinstance(version, str) or not version:
            raise ApiError(400, "Para un mundo con Forge elige la versión de Minecraft o un modpack")
        item.update({"gameVersion": {"S": version}, "forgeVersion": {"S": modding.forge_for(version)},
                     "modsJson": {"S": json.dumps(mods, ensure_ascii=False)}})
    else:
        # Vanilla también fija su versión al crearse: abrir un mundo con una versión más
        # vieja que la que lo guardó puede dañarlo. "latest" se resuelve a la de hoy
        requested = str(body.get("version") or "latest").strip()
        try:
            item["gameVersion"] = {"S": release_id(requested)}
        except VersionError as err:
            if err.status < 500:
                raise ApiError(err.status, err.message)
            # Mojang no respondió: el mundo se crea igual. Una versión elegida se revisa al
            # encender; con "Más reciente", queda fija la de su primer arranque
            if requested != "latest":
                item["gameVersion"] = {"S": requested[:32]}
    world_id = new_ulid()
    dynamodb.put_item(TableName=TABLE_NAME, Item={**world_key(user_id, world_id), **item})
    return {"worldId": world_id, "name": name, "loader": loader,
            "gameVersion": item.get("gameVersion", {}).get("S"),
            "forgeVersion": item.get("forgeVersion", {}).get("S")}


def update_world(user_id: str, world_id: str, body: dict) -> dict:
    world = _world_or_404(user_id, world_id)
    sets, removes, values = [], [], {}

    if "name" in body:
        name = str(body["name"]).strip()
        if not NAME_RE.match(name):
            raise ApiError(400, "Nombre inválido (1 a 40 letras, números o espacios)")
        sets.append("#n = :name"); values[":name"] = {"S": name}

    if "backupIntervalMinutes" in body:
        try:
            interval = int(body["backupIntervalMinutes"])
        except (TypeError, ValueError) as err:
            raise ApiError(400, "backupIntervalMinutes debe ser un número") from err
        if interval not in BACKUP_INTERVALS_MINUTES:
            raise ApiError(400, "Elige un intervalo de 5 a 60 minutos, en múltiplos de 5, o desactívalas")
        if interval == 0 and not backup_interval_minutes(world):
            raise ApiError(400, "Las copias automáticas ya están desactivadas")
        sets.append("backupIntervalMinutes = :int"); values[":int"] = {"N": str(interval)}
        removes.append("backupIntervalHours")  # campo viejo, ya no se usa
        if interval:
            # La primera copia automática sale en la próxima revisión (máx. 5 minutos)
            sets += ["backupShard = :shard", "nextBackupAt = :next"]
            values[":shard"] = {"S": BACKUP_SHARD}
            values[":next"] = {"N": str(int(time.time()))}
        else:
            removes += ["backupShard", "nextBackupAt"]

    if not sets and not removes:
        raise ApiError(400, "Nada que cambiar")

    expr = ("SET " + ", ".join(sets) if sets else "") + (" REMOVE " + ", ".join(removes) if removes else "")
    kwargs = {"TableName": TABLE_NAME, "Key": world_key(user_id, world_id),
              "UpdateExpression": expr.strip(), "ConditionExpression": "attribute_exists(pk)"}
    if values:
        kwargs["ExpressionAttributeValues"] = values
    if "#n" in expr:
        kwargs["ExpressionAttributeNames"] = {"#n": "name"}
    dynamodb.update_item(**kwargs)

    # Mundos de antes guardaban varias automáticas: se dejan solo las permitidas.
    # Las manuales no se tocan.
    autos = [b for b in list_backups(user_id, world_id) if txt(b, "kind") == "auto"]
    for b in autos[:max(0, len(autos) - AUTO_BACKUPS_KEPT)]:
        delete_backup(user_id, b)
    return {"ok": True}


def delete_world(user_id: str, world_id: str) -> dict:
    _world_or_404(user_id, world_id)
    if _world_in_use(user_id, world_id):
        raise ApiError(409, "Ese mundo está en uso. Apaga el servidor primero.")
    delete_world_data(user_id, world_id)
    return {"ok": True}


def manual_backup(user_id: str, world_id: str, body: dict) -> dict:
    world = _world_or_404(user_id, world_id)
    # Solo con la partida en curso: copia el último autoguardado (slot de seguridad). Con el
    # servidor apagado el mundo ya está guardado tal como quedó y las copias automáticas lo cubren.
    if not _world_running(user_id, world_id):
        raise ApiError(409, "Las copias manuales se hacen con el servidor encendido en este mundo.")
    source = freshest_source(user_id, world_id, world)
    if not source:
        raise ApiError(409, "Tu partida todavía no se ha guardado: se guarda cada 5 minutos "
                            "mientras juegas. Intenta en unos minutos.")
    src_key, head = source
    # Las copias manuales no rotan: no se libera nada
    reason = check_backup_fits(user_id, get_profile(user_id), head["ContentLength"], 0)
    if reason:
        raise ApiError(409, reason + " Borra copias o mundos, o sube tu tope de almacenamiento.")
    label = str(body.get("label", "")).strip() or "Copia manual"
    item = create_backup(user_id, world_id, new_ulid(), "manual", label, src=src_key)
    return {"backupId": txt(item, "sk").split("#")[2], "sizeGb": bytes_to_gb(num(item, "sizeBytes"))}


def _backup_or_404(user_id: str, world_id: str, backup_id: str) -> dict:
    if not is_ulid(backup_id):
        raise ApiError(404, "Copia no encontrada")
    res = dynamodb.get_item(TableName=TABLE_NAME, ConsistentRead=True, Key={
        "pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"BACKUP#{world_id}#{backup_id}"}})
    if "Item" not in res:
        raise ApiError(404, "Copia no encontrada")
    return res["Item"]


def remove_backup(user_id: str, world_id: str, backup_id: str) -> dict:
    _world_or_404(user_id, world_id)
    delete_backup(user_id, _backup_or_404(user_id, world_id, backup_id))
    return {"ok": True}


def restore_backup(user_id: str, world_id: str, backup_id: str) -> dict:
    _world_or_404(user_id, world_id)
    backup = _backup_or_404(user_id, world_id, backup_id)
    if _world_in_use(user_id, world_id):
        raise ApiError(409, "Ese mundo está en uso. Apaga el servidor antes de restaurar.")

    # Copia de seguridad del estado actual antes de sobrescribirlo
    head = world_object_head(user_id, world_id)
    safety_id = None
    if head:
        reason = check_backup_fits(user_id, get_profile(user_id), head["ContentLength"], 0)
        if reason:
            raise ApiError(409, "No hay espacio para guardar una copia del mundo actual antes de "
                                f"restaurar. {reason} Borra copias o sube tu tope.")
        safety_id = new_ulid()
        create_backup(user_id, world_id, safety_id, "manual", "Antes de restaurar")

    # Al sobrescribir world.tar.zst, world_saved actualiza sizeBytes solo
    s3.copy({"Bucket": WORLDS_BUCKET, "Key": txt(backup, "s3Key")}, WORLDS_BUCKET,
            world_s3_key(user_id, world_id))
    return {"ok": True, "safetyBackupId": safety_id}


def recover_live(user_id: str, world_id: str) -> dict:
    """La partida terminó sin guardado final: el slot de seguridad pasa a ser el mundo
    principal. Antes se guarda una copia del principal, por si el usuario se arrepiente."""
    world = _world_or_404(user_id, world_id)
    if _world_in_use(user_id, world_id):
        raise ApiError(409, "Ese mundo está en uso. Apaga el servidor primero.")
    if not num(world, "liveSizeBytes"):
        raise ApiError(409, "No hay un guardado pendiente de recuperar.")
    safety_id = None
    head = world_object_head(user_id, world_id)
    if head:
        reason = check_backup_fits(user_id, get_profile(user_id), head["ContentLength"], 0)
        if reason:
            raise ApiError(409, "No hay espacio para guardar una copia del mundo actual antes de "
                                f"recuperar. {reason} Borra copias o sube tu tope.")
        safety_id = new_ulid()
        create_backup(user_id, world_id, safety_id, "manual", "Antes de recuperar")
    # Al sobrescribir world.tar.zst, world_saved actualiza sizeBytes solo
    s3.copy({"Bucket": WORLDS_BUCKET, "Key": live_s3_key(user_id, world_id)}, WORLDS_BUCKET,
            world_s3_key(user_id, world_id))
    _drop_live(user_id, world_id)
    return {"ok": True, "safetyBackupId": safety_id}


def discard_live(user_id: str, world_id: str) -> dict:
    world = _world_or_404(user_id, world_id)
    if _world_in_use(user_id, world_id):
        raise ApiError(409, "Ese mundo está en uso. Apaga el servidor primero.")
    if num(world, "liveSizeBytes"):
        _drop_live(user_id, world_id)
    return {"ok": True}


def _drop_live(user_id: str, world_id: str) -> None:
    s3.delete_object(Bucket=WORLDS_BUCKET, Key=live_s3_key(user_id, world_id))
    dynamodb.update_item(TableName=TABLE_NAME, Key=world_key(user_id, world_id),
                         UpdateExpression="REMOVE liveSizeBytes, liveSavedAt",
                         ConditionExpression="attribute_exists(pk)")


def _int_field(body: dict, field: str) -> int:
    value = body.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(400, f"{field} debe ser un número entero")
    return value


def reserve(user_id: str, body: dict) -> dict:
    """Compra GB: se descuenta el saldo primero y el espacio queda reservado."""
    gb = _int_field(body, "gb")
    now = int(time.time())
    profile = get_profile(user_id)
    extra = num(profile, "storageExtraGb")
    active = period_active(profile, now)
    if extra and not active:
        # Venció y storage_renewal todavía no lo procesa (corre cada 15 min)
        raise ApiError(409, "Tu periodo de almacenamiento acaba de vencer y se está procesando. "
                            "Intenta en unos minutos.")
    if not 1 <= gb <= MAX_EXTRA_GB - extra:
        raise ApiError(400, f"Puedes reservar de 1 a {MAX_EXTRA_GB - extra} GB más")

    price = reserve_price_cents(gb, profile, now)
    if num(profile, "balanceCents") < price:
        raise ApiError(402, f"Saldo insuficiente: reservar {gb} GB cuesta {mxn_cents(price)}. "
                            "Recarga saldo para continuar.")

    period_end = num(profile, "storagePeriodEnd") if active else now + PERIOD_SECONDS
    values = {":new": {"N": str(extra + gb)}, ":end": {"N": str(period_end)},
              ":shard": {"S": STORAGE_SHARD}, ":neg": {"N": str(-price)}, ":price": {"N": str(price)}}
    if active:
        # Si otra petición o la renovación cambiaron la reserva, se cancela
        cond = "balanceCents >= :price AND storageExtraGb = :old AND storagePeriodEnd = :end"
        values[":old"] = {"N": str(extra)}
        update = "SET storageExtraGb = :new, storageShard = :shard ADD balanceCents :neg"
    else:
        cond = "balanceCents >= :price AND (attribute_not_exists(storageExtraGb) OR storageExtraGb = :zero)"
        values[":zero"] = {"N": "0"}
        # Periodo nuevo: la fecha de término es la de esta primera compra
        update = ("SET storageExtraGb = :new, storagePeriodEnd = :end, storageShard = :shard "
                  "ADD balanceCents :neg REMOVE storageRenewGb, storageNoticeFor")
    try:
        dynamodb.transact_write_items(TransactItems=[
            {"Update": {"TableName": TABLE_NAME, "Key": profile_key(user_id),
                        "UpdateExpression": update, "ConditionExpression": cond,
                        "ExpressionAttributeValues": values}},
            {"Put": {"TableName": TABLE_NAME, "Item": {
                "pk": {"S": f"USER#{user_id}"}, "sk": {"S": f"STORAGE#{new_ulid()}"},
                "kind": {"S": "compra"}, "gb": {"N": str(gb)}, "cents": {"N": str(price)},
                "periodEnd": {"N": str(period_end)}, "createdAt": {"N": str(now)},
            }}},
        ])
    except ClientError as err:
        if err.response["Error"]["Code"] == "TransactionCanceledException":
            raise ApiError(409, "Tu saldo o tu reserva cambiaron mientras comprabas. Intenta de nuevo.") from err
        raise
    return {"ok": True, "charged": cents_to_pesos(price), "extraGb": extra + gb, "periodEnd": period_end,
            "limitGb": bytes_to_gb(FREE_BYTES + (extra + gb) * GB)}


def set_renewal(user_id: str, body: dict) -> dict:
    """Con cuántos GB renovar al vencer. Solo baja (para subir se compra)."""
    gb = _int_field(body, "renewGb")
    now = int(time.time())
    profile = get_profile(user_id)
    extra = num(profile, "storageExtraGb")
    if not period_active(profile, now):
        raise ApiError(409, "No tienes GB reservados que renovar")
    if not 0 <= gb <= extra:
        raise ApiError(400, f"renewGb debe ser de 0 a {extra}. Para tener más, reserva más GB.")
    used = storage_used(user_id)
    if gb < gb_needed(used):
        raise ApiError(409, f"Usas {bytes_to_gb(used)} GB: con {gb} GB reservados no cabría. "
                            "Borra copias o mundos antes de bajar.")
    if gb == extra:
        update, values = "REMOVE storageRenewGb", {":end": {"N": str(num(profile, "storagePeriodEnd"))}}
    else:
        update = "SET storageRenewGb = :gb"
        values = {":gb": {"N": str(gb)}, ":end": {"N": str(num(profile, "storagePeriodEnd"))}}
    try:
        dynamodb.update_item(TableName=TABLE_NAME, Key=profile_key(user_id), UpdateExpression=update,
                             ConditionExpression="storagePeriodEnd = :end", ExpressionAttributeValues=values)
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(409, "Tu periodo de almacenamiento acaba de cambiar. Intenta de nuevo.") from err
        raise
    return {"renewGb": gb, "renewCost": cents_to_pesos(gb * PRICE_CENTS_PER_GB_MONTH)}


def _forge_world(user_id: str, world_id: str) -> dict:
    world = _world_or_404(user_id, world_id)
    if world_loader(world) != "forge":
        raise ApiError(409, "Este mundo es Vanilla: los mods solo funcionan en mundos con Forge.")
    return world


def _save_mods(user_id: str, world_id: str, world: dict, mods: list[dict]) -> None:
    # Condición sobre la lista anterior: dos cambios al mismo tiempo no se pisan
    dynamodb.update_item(
        TableName=TABLE_NAME, Key=world_key(user_id, world_id),
        UpdateExpression="SET modsJson = :new",
        ConditionExpression="modsJson = :old",
        ExpressionAttributeValues={":new": {"S": json.dumps(mods, ensure_ascii=False)},
                                   ":old": world["modsJson"]},
    )


def search_mods(user_id: str, params: dict) -> dict:
    if not params.get("worldId") and params.get("version"):
        # Para modpacks: basta la versión; la página marca lo que ya tiene
        version = params["version"]
        if version not in modding.forge_versions():
            raise ApiError(400, "Versión sin Forge disponible")
        return {"results": modding.search(str(params.get("q") or ""), version), "gameVersion": version}
    world = _forge_world(user_id, params.get("worldId", ""))
    installed = {m["projectId"] for m in world_mods(world)}
    try:
        offset = int(params.get("offset") or 0)
    except ValueError:
        offset = 0
    hits = modding.search(str(params.get("q") or ""), txt(world, "gameVersion"), offset)
    for h in hits:
        h["installed"] = h["projectId"] in installed
    return {"results": hits, "gameVersion": txt(world, "gameVersion")}


def add_mod(user_id: str, world_id: str, body: dict) -> dict:
    world = _forge_world(user_id, world_id)
    if _world_in_use(user_id, world_id):
        raise ApiError(409, "Apaga el servidor para cambiar los mods de este mundo.")
    mods = world_mods(world)
    added = modding.resolve(str(body.get("projectId") or ""), txt(world, "gameVersion"),
                            {m["projectId"]: m for m in mods})
    if not added:
        raise ApiError(409, "Ese mod ya está instalado.")
    _save_mods(user_id, world_id, world, mods + added)
    return {"added": [m["title"] for m in added], "count": len(mods) + len(added)}


def remove_mod(user_id: str, world_id: str, project_id: str) -> dict:
    world = _forge_world(user_id, world_id)
    if _world_in_use(user_id, world_id):
        raise ApiError(409, "Apaga el servidor para cambiar los mods de este mundo.")
    _save_mods(user_id, world_id, world, modding.without(world_mods(world), project_id))
    return {"ok": True}


def download_world_pack(user_id: str, world_id: str) -> dict:
    # Lo que cada jugador necesita para entrar: la misma Forge y los mismos mods
    world = _forge_world(user_id, world_id)
    mods = world_mods(world)
    if not mods:
        raise ApiError(409, "Este mundo todavía no tiene mods.")
    data = modding.mrpack(txt(world, "name"), txt(world, "gameVersion"), txt(world, "forgeVersion"), mods,
                          str(num(world, "lastSavedAt") or 1))
    return {"_raw": modding.download_response(txt(world, "name"), data)}


ROUTES = {
    "GET /mundos": lambda u, e, p: list_all(u),
    "POST /mundos": lambda u, e, p: create_world(u, _body(e)),
    "PATCH /mundos/{worldId}": lambda u, e, p: update_world(u, p["worldId"], _body(e)),
    "DELETE /mundos/{worldId}": lambda u, e, p: delete_world(u, p["worldId"]),
    "POST /mundos/{worldId}/copias": lambda u, e, p: manual_backup(u, p["worldId"], _body(e)),
    "DELETE /mundos/{worldId}/copias/{backupId}":
        lambda u, e, p: remove_backup(u, p["worldId"], p["backupId"]),
    "POST /mundos/{worldId}/copias/{backupId}/restaurar":
        lambda u, e, p: restore_backup(u, p["worldId"], p["backupId"]),
    "POST /mundos/{worldId}/recuperar": lambda u, e, p: recover_live(u, p["worldId"]),
    "DELETE /mundos/{worldId}/recuperar": lambda u, e, p: discard_live(u, p["worldId"]),
    "POST /almacenamiento/reservar": lambda u, e, p: reserve(u, _body(e)),
    "PUT /almacenamiento/renovacion": lambda u, e, p: set_renewal(u, _body(e)),
    "GET /mods/versiones": lambda u, e, p: {"versions": modding.forge_versions()},
    "GET /mods/buscar": lambda u, e, p: search_mods(u, e.get("queryStringParameters") or {}),
    "POST /mundos/{worldId}/mods": lambda u, e, p: add_mod(u, p["worldId"], _body(e)),
    "DELETE /mundos/{worldId}/mods/{projectId}": lambda u, e, p: remove_mod(u, p["worldId"], p["projectId"]),
    "GET /mundos/{worldId}/modpack": lambda u, e, p: download_world_pack(u, p["worldId"]),
}


def main(event, context):
    user_id = get_user_id(event)
    remember_email(user_id, claims(event).get("email"))
    handler = ROUTES.get(route_key(event))
    if not handler:
        return response(event, 404, {"error": "Ruta no encontrada"})
    try:
        result = handler(user_id, event, event.get("pathParameters") or {})
        if isinstance(result, dict) and "_raw" in result:  # descarga de archivo, no JSON
            return result["_raw"]
        return response(event, 200, result)
    except (ApiError, modding.ModError) as err:
        return response(event, err.status, {"error": err.message})
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return response(event, 409, {"error": "El mundo cambió mientras guardabas. Intenta de nuevo."})
        raise
