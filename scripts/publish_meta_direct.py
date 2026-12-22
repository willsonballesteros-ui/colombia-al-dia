#!/usr/bin/env python3
"""ORBIUNO: publicador directo de un Reel mediante rutas oficiales de Meta para Instagram.

Credenciales únicamente desde GitHub Actions Secrets. Nunca imprime tokens.
La edición se identifica con edition_key para prevenir publicaciones repetidas.
"""
import argparse
import json
from pathlib import Path
import os
import re
import sys
import time
from datetime import datetime, date
from zoneinfo import ZoneInfo
import urllib.error
import urllib.parse
import urllib.request

HOST = "https://graph.facebook.com/v27.0"
INSTAGRAM_HOST = "https://graph.instagram.com/v27.0"
EXPECTED_IG_ID = "17841438062554418"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward a Meta bearer credential to a redirected request."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MetaCredentialRejected(RuntimeError):
    """Confirmed invalid/expired OAuth credential, not a transport failure."""


def api(method, path, token, values=None, *, host=HOST):
    if host not in (HOST, INSTAGRAM_HOST):
        raise RuntimeError("Host Meta no permitido")
    url = host + path
    payload = None
    if method == "GET":
        if values:
            url += "?" + urllib.parse.urlencode(values)
    else:
        payload = urllib.parse.urlencode(values or {}).encode()
    request = urllib.request.Request(
        url, data=payload, method=method,
        headers={"Authorization": "Bearer " + token}
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=35) as response:
            result = json.load(response)
            if not isinstance(result, dict) or "error" in result:
                raise RuntimeError("Respuesta Meta inválida; no repetir POST")
            return result
    except urllib.error.HTTPError as err:
        # Meta error details may help diagnosis, but must never expose credentials.
        details = {}
        try:
            details = json.loads(err.read(8192).decode("utf-8")).get("error", {})
        except (ValueError, UnicodeDecodeError, AttributeError):
            pass
        code = details.get("code")
        subcode = details.get("error_subcode")
        message = str(details.get("message", ""))[:400]
        # Redact access tokens and credential-like query strings from Meta messages.
        message = message.replace(token, "[REDACTED]")
        message = re.sub(r"(?i)(access_token|client_secret|appsecret_proof)\s*[=:]\s*[^\s&,]+", r"\1=[REDACTED]", message)
        message = re.sub(r"https?://\S+", "[URL_REDACTED]", message)
        summary = "Meta HTTP " + str(err.code) + " on " + path
        if code is not None:
            summary += " code=" + str(code)
        if subcode is not None:
            summary += " subcode=" + str(subcode)
        if message:
            summary += " message=" + message
        if method == 'GET' and err.code in (400, 401) and code in (102, 190):
            raise MetaCredentialRejected(summary) from None
        raise RuntimeError(summary) from None

def valid_reel(row):
    if not isinstance(row, dict):
        return False
    link = row.get("permalink") or ""
    return (str(row.get("id", "")).isascii() and str(row.get("id", "")).isdigit()
            and row.get("media_product_type") == "REELS"
            and bool(re.fullmatch(r"https://(?:www\.)?instagram\.com/(?:reel|p)/[\w-]+/?", link)))


def existing_media(user_id, token, marker, *, host=HOST):
    url = "/" + user_id + "/media"
    query = {"fields": "id,caption,permalink,media_product_type", "limit": "50"}
    seen = set()
    for _ in range(20):
        result = api("GET", url, token, query, host=host)
        rows = result.get("data")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise RuntimeError("No se pudo comprobar duplicados en Meta")
        for item in rows:
            if marker in (item.get("caption") or "") or marker[:-1] + "-V1]" in (item.get("caption") or ""):
                if not valid_reel(item):
                    media_id = str(item.get("id", ""))
                    if not media_id.isascii() or not media_id.isdigit():
                        raise RuntimeError("Posible duplicado sin ID válido")
                    item = api("GET", "/" + media_id, token, {"fields": "id,permalink,media_product_type"}, host=host)
                    if str(item.get("id")) != media_id or not valid_reel(item):
                        raise RuntimeError("Posible duplicado sin enlace Reel confirmado")
                return item
        paging = result.get("paging") or {}
        if not isinstance(paging, dict):
            raise RuntimeError("Paginación Meta inválida")
        nxt = paging.get("next")
        if not nxt:
            return None
        parsed = urllib.parse.urlparse(nxt)
        if parsed.scheme != "https" or parsed.netloc != urllib.parse.urlparse(host).netloc:
            raise RuntimeError("Host de paginación no permitido")
        next_path = re.sub(r"^/v\d+(?:\.\d+)?(?=/)", "", parsed.path)
        if next_path != url:
            raise RuntimeError("Ruta de paginación no permitida")
        cursors = paging.get("cursors") or {}
        cursor = cursors.get("after") if isinstance(cursors, dict) else None
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise RuntimeError("Paginación incompleta; publicación bloqueada")
        seen.add(cursor)
        query["after"] = cursor
    raise RuntimeError("No fue posible completar la comprobación de duplicados")


def credential(user_id, pinned=None, can_fail_over=False):
    primary = os.getenv("ORBIUNO_IG_ACCESS_TOKEN")
    backup = os.getenv("ORBIUNO_IG_FALLBACK_ACCESS_TOKEN")
    if pinned:
        token = {"primary": primary, "backup": backup}[pinned]
        if not token:
            sys.exit("No hay credencial meta para la ruta verificada")
        verify_account(token, user_id)
        return token, pinned
    if primary:
        try:
            verify_account(primary, user_id)
        except MetaCredentialRejected:
            if not can_fail_over or not backup:
                raise
        else:
            return primary, "primary"
    if backup:
        verify_account(backup, user_id)
        return backup, "backup"
    sys.exit("No hay credencial meta primaria ni de reserva para ORBIUNO")


def verify_account(token, user_id):
    if user_id != EXPECTED_IG_ID:
        sys.exit("La cuenta no coincide con ORBIUNO, se bloquea")
    profile = api("GET", "/" + user_id, token, {"fields": "id,username"})
    if profile.get("username", "").lower().lstrip("@") != "resumen.noticias":
        sys.exit("Cuenta equivocada: se detiene antes de publicar")
    if str(profile.get("id")) != user_id:
        sys.exit("ID de cuenta no coincide con el secret: se detiene")


def verify_instagram_login(token):
    pinned_id = os.getenv("ORBIUNO_IG_LOGIN_USER_ID", "")
    if not re.fullmatch(r"[0-9]+", pinned_id):
        sys.exit("Configure el ID de cuenta autorizado para Instagram Login")
    profile = api("GET", "/me", token, {"fields": "user_id,username"}, host=INSTAGRAM_HOST)
    username = str(profile.get("username") or "").lower().lstrip("@")
    if username != "resumen.noticias" or str(profile.get("user_id") or "") != pinned_id:
        sys.exit("Instagram Login no coincide con la identidad autorizada de ORBIUNO")
    return pinned_id


def verify_unified_login(token):
    pinned_id = os.getenv("ORBIUNO_IG_UNIFIED_USER_ID", "")
    if not re.fullmatch(r"[0-9]+", pinned_id):
        sys.exit("Configure el ID de cuenta autorizado para Unified Login")
    # /me identifies the business integration system user, not Instagram.
    profile = api("GET", "/" + pinned_id, token, {"fields": "id,username"}, host=HOST)
    username = str(profile.get("username") or "").lower().lstrip("@")
    if username != "resumen.noticias" or str(profile.get("id") or "") != pinned_id:
        sys.exit("Unified Login no coincide con la identidad autorizada de ORBIUNO")
    return pinned_id


def verify_instagram_limit(token, user_id, *, host=INSTAGRAM_HOST):
    result = api("GET", "/" + user_id + "/content_publishing_limit", token,
                 {"fields": "quota_usage,config"}, host=host)
    entries = result.get("data")
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        sys.exit("Meta no devolvió una cuota de publicación verificable")
    info = entries[0]
    config = info.get("config")
    limit = config.get("quota_total") if isinstance(config, dict) else None
    used = info.get("quota_usage")
    if type(used) is not int or type(limit) is not int or not (0 <= used < limit):
        sys.exit("Meta no tiene cuota de publicación verificable y disponible")


def publication_session(user_id, pinned=None, can_fail_over=False):
    unified = os.getenv("ORBIUNO_IG_UNIFIED_ACCESS_TOKEN")
    if pinned == "unified" or (pinned is None and unified):
        if not unified:
            sys.exit("No hay credencial para la ruta verificada de Unified Login")
        # Denied or invalid Unified Login must not switch routes.
        authorized_id = verify_unified_login(unified)
        return unified, "unified", HOST, authorized_id
    direct = os.getenv("ORBIUNO_IG_LOGIN_ACCESS_TOKEN")
    if pinned == "instagram_login" or (pinned is None and direct):
        if not direct:
            sys.exit("No hay credencial para la ruta verificada de Instagram Login")
        authorized_id = verify_instagram_login(direct)
        # Never try a different provider after an Instagram Login rejection.
        return direct, "instagram_login", INSTAGRAM_HOST, authorized_id
    token, route = credential(user_id, pinned, can_fail_over=can_fail_over)
    return token, route, HOST, user_id


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video-url")
    parser.add_argument("--caption")
    parser.add_argument("--edition-key")
    parser.add_argument("--credential-route", choices=["primary", "backup", "instagram_login", "unified"])
    parser.add_argument("--check-credential", action="store_true", help="Comprobar cuenta y lectura de medios, nunca publicar")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--allow-archive", action="store_true", help="Autorizar expresamente una edicion de hasta 7 dias de antiguedad")
    args = parser.parse_args()
    user_id = os.getenv("ORBIUNO_IG_USER_ID") or EXPECTED_IG_ID
    if args.check_credential:
        if args.publish:
            parser.error("--check-credential no se puede combinar con --publish")
        token, route, host, user_id = publication_session(user_id, args.credential_route, can_fail_over=True)
        api("GET", "/" + user_id + "/media", token, {"fields": "id", "limit": "1"}, host=host)
        if route in {"instagram_login", "unified"}:
            verify_instagram_limit(token, user_id, host=host)
        print(json.dumps({"state": "ACCOUNT_AND_MEDIA_READ_OK", "route": route,
                          "publishing_limit_checked": route in {"instagram_login", "unified"}, "published": False}))
        return
    if args.video_url is None or args.caption is None or args.edition_key is None:
        parser.error("se requieren --video-url, --caption y --edition-key")
    parsed = urllib.parse.urlparse(args.video_url)
    if parsed.scheme != "https" or not parsed.hostname:
        sys.exit("Se requiere video_url HTTPS publico")
    match = re.fullmatch(r"ORBIUNO-(\d{4}-\d{2}-\d{2})-(0800|1200|1800|1900|2100|2200)", args.edition_key)
    if not match:
        sys.exit("edition_key invalida: ORBIUNO-AAAA-MM-DD-HHMM")
    today = datetime.now(ZoneInfo("America/Bogota")).date()
    edition_day = date.fromisoformat(match.group(1))
    age = (today - edition_day).days
    if age < 0:
        sys.exit("Se bloquea una edicion futura")
    if age > 0 and (not args.allow_archive or age > 7):
        sys.exit("Edicion anterior: requiere --allow-archive y antiguedad maxima de 7 dias")
    # Fail closed: a generated video with source-only news is not editorially approved.
    if match.group(1) == "2026-11-15" and match.group(2) == "1900":
        manifest_path = Path(__file__).resolve().parents[1] / "media/2026-11-15/orbiuno_1900_dora_regenerado_manifest.json"
        if not manifest_path.is_file():
            sys.exit("Falta manifiesto verificable de la edicion")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("sourceOnly") is not False or manifest.get("newsCount") != 6:
            sys.exit("BLOQUEADO: noticias source_only; requieren verificacion editorial y web antes de Meta")
    if not args.caption.strip():
        sys.exit("La descripcion editorial no puede estar vacia")
    if len(args.caption) + 2 + len("[" + args.edition_key + "]") > 2200:
        sys.exit("El pie de foto, incluida la marca de edicion, supera 2200 caracteres")
    if len(re.findall(r"(?<!\w)#[\w]+", args.caption)) > 30:
        sys.exit("El pie de foto supera 30 hashtags")
    token, route, host, user_id = publication_session(user_id, args.credential_route, can_fail_over=not args.publish)
    marker = "[" + args.edition_key + "]"
    caption = args.caption.rstrip() + "\n\n" + marker
    old = existing_media(user_id, token, marker, host=host)
    if old:
        print(json.dumps({"state": "ALREADY_PUBLISHED", "id": old.get("id"), "url": old.get("permalink"), "credential_route": route}))
        return
    if route in {"instagram_login", "unified"}:
        verify_instagram_limit(token, user_id, host=host)
    if not args.publish:
        print(json.dumps({"state": "DRY_RUN_OK", "account": "resumen.noticias", "edition": args.edition_key, "credential_route": route}))
        return
    container = api("POST", "/" + user_id + "/media", token, {
        "media_type": "REELS", "video_url": args.video_url,
        "caption": caption, "share_to_feed": "true"
    }, host=host)["id"]
    for _ in range(40):
        time.sleep(15)
        state = api("GET", "/" + container, token, {"fields": "status_code"}, host=host)
        if state.get("status_code") == "FINISHED":
            break
        if state.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError("Contenedor Meta " + state["status_code"])
    else:
        raise RuntimeError("Meta no termino de procesar; revisar contenedor " + container + " ANTES de reintentar")
    created = api("POST", "/" + user_id + "/media_publish", token, {"creation_id": container}, host=host)
    media_id = str(created.get("id", ""))
    if not media_id.isascii() or not media_id.isdigit():
        raise RuntimeError("Publicación incierta sin ID; no repetir")
    item = api("GET", "/" + media_id, token, {"fields": "id,permalink,media_product_type"}, host=host)
    if str(item.get("id")) != media_id or not valid_reel(item):
        raise RuntimeError("Meta no confirmó el Reel final; reconciliar sin repetir")
    print(json.dumps({"state": "PUBLISHED", "id": item.get("id"), "url": item.get("permalink"), "credential_route": route}))

if __name__ == "__main__":
    main()
