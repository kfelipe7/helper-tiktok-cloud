#!/usr/bin/env python3
"""Official TikTok Content Posting API v2 uploader for `out/fila-tiktok/`.

Supports:
- `TIKTOK_MODE=inbox` (default): uploads to TikTok Drafts/Inbox (works immediately after app setup).
  NOTE: TikTok's inbox/draft endpoint does NOT accept caption/title text, so we record
  `INBOX_MANUAL_PASTE_REQUIRED` with the validated `ready_caption` for manual paste in the app.
- `TIKTOK_MODE=direct`: publishes directly to profile (requires TikTok Direct Post audit approval).
  Uses `TIKTOK_PRIVACY_LEVEL` (default: `PUBLIC_TO_EVERYONE`) and verifies published hashtags via
  `POST /v2/video/query/` (requires `video.list` scope) after `PUBLISH_COMPLETE`.

Never prints secret tokens or keys. Logs every upload result to `out/_logs/tiktok_post_log.jsonl`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import secrets
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from caption_validator import validate_and_format_caption, verify_published_hashtags  # noqa: E402

WORKSPACE_ROOT = Path(os.environ.get("TIKTOK_WORKSPACE_ROOT") or r"e:\Videosexplicativos")
ENV_PATH = Path(os.environ.get("TIKTOK_ENV_PATH") or (WORKSPACE_ROOT / ".env"))
QUEUE_DIR = Path(os.environ.get("TIKTOK_QUEUE_DIR") or (WORKSPACE_ROOT / "out" / "fila-tiktok"))
POSTED_DIR = Path(os.environ.get("TIKTOK_POSTED_DIR") or (WORKSPACE_ROOT / "out" / "postados"))
LOG_FILE = Path(os.environ.get("TIKTOK_LOG_FILE") or (WORKSPACE_ROOT / "out" / "_logs" / "tiktok_post_log.jsonl"))

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
CREATOR_INFO_URL = "https://open.tiktokapis.com/v2/post/publish/creator_info/query/"
INBOX_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
DIRECT_INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
STATUS_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"
VIDEO_QUERY_URL = (
    "https://open.tiktokapis.com/v2/video/query/?fields=id,title,video_description,share_url"
)

CHUNK_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
SINGLE_UPLOAD_LIMIT = 64 * 1024 * 1024  # 64 MB
VALID_PRIVACY_LEVELS = {
    "PUBLIC_TO_EVERYONE",
    "MUTUAL_FOLLOW_FRIENDS",
    "FOLLOWER_OF_CREATOR",
    "SELF_ONLY",
}
OAUTH_SCOPES = "user.info.basic,video.upload,video.publish,video.list"


def _configure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    for key in (
        "TIKTOK_CLIENT_KEY",
        "TIKTOK_CLIENT_SECRET",
        "TIKTOK_REDIRECT_URI",
        "TIKTOK_ACCESS_TOKEN",
        "TIKTOK_REFRESH_TOKEN",
        "TIKTOK_MODE",
        "TIKTOK_PRIVACY_LEVEL",
        "TIKTOK_PKCE_VERIFIER",
    ):
        val = os.environ.get(key)
        if val and not env.get(key):
            env[key] = val.strip()
    return env


def generate_pkce_pair() -> tuple[str, str]:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    verifier = "".join(secrets.choice(alphabet) for _ in range(64))
    # TikTok OAuth v2 Desktop/Sandbox PKCE requires SHA-256 hex encoding (not base64url).
    challenge = hashlib.sha256(verifier.encode("utf-8")).hexdigest()
    return verifier, challenge


def extract_auth_code(raw: str) -> str:
    cleaned = raw.strip()
    if "code=" in cleaned:
        parsed = urllib.parse.urlparse(cleaned)
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("code"):
            return qs["code"][0].strip()
    return urllib.parse.unquote(cleaned)


def upsert_env_keys(updates: dict[str, str]) -> None:
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    remaining = dict(updates)
    out_lines: list[str] = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in remaining:
                out_lines.append(f"{k}={remaining.pop(k)}")
                continue
        out_lines.append(line)
    for k, v in remaining.items():
        out_lines.append(f"{k}={v}")
    ENV_PATH.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


def list_queue() -> list[Path]:
    if not QUEUE_DIR.exists():
        return []
    files = [p for p in QUEUE_DIR.glob("*.mp4") if p.is_file()]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name.lower()))
    return files


def read_caption_info(video_path: Path) -> dict:
    txt_path = video_path.with_suffix(".txt")
    topic_hint = video_path.stem.replace("-", " ").replace("_", " ").capitalize()
    raw = txt_path.read_text(encoding="utf-8").strip() if txt_path.exists() else topic_hint
    info = validate_and_format_caption(raw, topic_hint=topic_hint)
    info["caption_file_exists"] = txt_path.exists()
    return info


def append_log(record: dict) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def http_json_post(url: str, payload: dict, headers: dict[str, str] | None = None) -> dict:
    hdrs = {"Content-Type": "application/json; charset=UTF-8"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=hdrs,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_form_post(url: str, fields: dict[str, str]) -> dict:
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def refresh_access_token(env: dict[str, str]) -> str | None:
    ck = env.get("TIKTOK_CLIENT_KEY", "")
    cs = env.get("TIKTOK_CLIENT_SECRET", "")
    rt = env.get("TIKTOK_REFRESH_TOKEN", "")
    if not (ck and cs and rt):
        return None
    resp = http_form_post(
        TOKEN_URL,
        {
            "client_key": ck,
            "client_secret": cs,
            "grant_type": "refresh_token",
            "refresh_token": rt,
        },
    )
    new_at = resp.get("access_token")
    new_rt = resp.get("refresh_token")
    if not new_at:
        return None
    updates = {"TIKTOK_ACCESS_TOKEN": new_at}
    if new_rt:
        updates["TIKTOK_REFRESH_TOKEN"] = new_rt
    token_out_json = os.environ.get("TIKTOK_TOKEN_OUT_JSON", "").strip()
    if token_out_json:
        Path(token_out_json).write_text(json.dumps(updates, indent=2), encoding="utf-8")
    if ENV_PATH.exists() or not token_out_json:
        upsert_env_keys(updates)
    return new_at


def query_creator_info(token: str) -> dict:
    """Query `/v2/post/publish/creator_info/query/` required by TikTok Direct Post UX guidelines."""
    resp = http_json_post(
        CREATOR_INFO_URL,
        {},
        headers={"Authorization": f"Bearer {token}"},
    )
    err = resp.get("error") or {}
    if err.get("code") not in (None, "ok"):
        raise RuntimeError(f"creator_info error ({err.get('code')}): {err.get('message')}")
    return resp.get("data") or {}


def upload_video_chunks(upload_url: str, video_path: Path, video_size: int, chunk_size: int) -> None:
    with video_path.open("rb") as fh:
        offset = 0
        while offset < video_size:
            to_read = min(chunk_size, video_size - offset)
            if 0 < (video_size - (offset + to_read)) < chunk_size and video_size > chunk_size:
                to_read = video_size - offset
            data = fh.read(to_read)
            end_byte = offset + len(data) - 1
            req = urllib.request.Request(
                upload_url,
                data=data,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {offset}-{end_byte}/{video_size}",
                },
                method="PUT",
            )
            with urllib.request.urlopen(req, timeout=180) as resp:
                _ = resp.read()
            offset += len(data)


def verify_direct_post_hashtags(
    token: str,
    post_ids: list[str],
    expected_tags: list[str],
) -> dict:
    """Query `/v2/video/query/` after direct publish to confirm hashtags appear in TikTok."""
    clean_ids = [str(pid) for pid in (post_ids or []) if str(pid).strip()]
    if not clean_ids:
        return {
            "status": "PENDING_POST_ID",
            "note": "A API ainda não retornou publicaly_available_post_id; confira manualmente no app do TikTok.",
            "expected": expected_tags,
            "found": [],
            "missing": expected_tags,
            "all_present": False,
        }

    headers = {"Authorization": f"Bearer {token}"}
    last_error = ""
    for attempt in range(3):
        if attempt > 0:
            time.sleep(5.0)
        try:
            q_resp = http_json_post(
                VIDEO_QUERY_URL,
                {"filters": {"video_ids": clean_ids}},
                headers=headers,
            )
            err = q_resp.get("error") or {}
            if err.get("code") not in (None, "ok"):
                last_error = f"{err.get('code')}: {err.get('message')}"
                continue
            videos = (q_resp.get("data") or {}).get("videos") or []
            if not videos:
                last_error = "Vídeo ainda não indexado em /v2/video/query/"
                continue
            vid = videos[0]
            published_text = "\n".join(
                str(vid.get(k) or "") for k in ("title", "video_description")
            ).strip()
            check = verify_published_hashtags(expected_tags, published_text)
            return {
                "status": "VERIFIED" if check["all_present"] else "MISSING_HASHTAGS",
                "video_id": vid.get("id"),
                "share_url": vid.get("share_url"),
                "published_text_preview": published_text[:280],
                **check,
            }
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)

    return {
        "status": "QUERY_FAILED",
        "note": (
            "Não foi possível consultar /v2/video/query/ (confirme o escopo `video.list` "
            "ao reautorizar no TikTok Developers)."
        ),
        "error": last_error,
        "expected": expected_tags,
        "all_present": False,
    }


def init_and_publish(
    token: str,
    mode: str,
    video_path: Path,
    caption: str,
    privacy_level: str,
    expected_tags: list[str],
) -> dict:
    video_size = video_path.stat().st_size
    if video_size <= SINGLE_UPLOAD_LIMIT:
        chunk_size = video_size
        total_chunk_count = 1
    else:
        chunk_size = CHUNK_SIZE_BYTES
        total_chunk_count = max(1, math.floor(video_size / chunk_size))

    source_info = {
        "source": "FILE_UPLOAD",
        "video_size": video_size,
        "chunk_size": chunk_size,
        "total_chunk_count": total_chunk_count,
    }

    creator_info_summary: dict | None = None
    if mode == "direct":
        init_url = DIRECT_INIT_URL
        disable_duet = False
        disable_comment = False
        disable_stitch = False
        try:
            cinfo = query_creator_info(token)
            if cinfo:
                creator_info_summary = {
                    "creator_username": cinfo.get("creator_username"),
                    "creator_nickname": cinfo.get("creator_nickname"),
                    "privacy_level_options": cinfo.get("privacy_level_options"),
                    "max_video_post_duration_sec": cinfo.get("max_video_post_duration_sec"),
                    "comment_disabled": bool(cinfo.get("comment_disabled", False)),
                    "duet_disabled": bool(cinfo.get("duet_disabled", False)),
                    "stitch_disabled": bool(cinfo.get("stitch_disabled", False)),
                }
                opts = cinfo.get("privacy_level_options") or []
                if opts and privacy_level not in opts:
                    raise RuntimeError(
                        f"TIKTOK_PRIVACY_LEVEL='{privacy_level}' not permitted by creator_info_options={opts}"
                    )
                disable_comment = bool(cinfo.get("comment_disabled", False))
                disable_duet = bool(cinfo.get("duet_disabled", False))
                disable_stitch = bool(cinfo.get("stitch_disabled", False))
        except RuntimeError:
            raise
        except Exception as exc:  # noqa: BLE001
            creator_info_summary = {"warning": f"creator_info unavailable: {exc}"}

        body = {
            "post_info": {
                "title": caption,
                "privacy_level": privacy_level,
                "disable_duet": disable_duet,
                "disable_comment": disable_comment,
                "disable_stitch": disable_stitch,
            },
            "source_info": source_info,
        }
    else:
        init_url = INBOX_INIT_URL
        body = {"source_info": source_info}

    headers = {"Authorization": f"Bearer {token}"}
    init_resp = http_json_post(init_url, body, headers=headers)
    err = init_resp.get("error") or {}
    if err.get("code") not in (None, "ok"):
        raise RuntimeError(f"TikTok init error ({err.get('code')}): {err.get('message')}")

    data = init_resp.get("data") or {}
    publish_id = data.get("publish_id")
    upload_url = data.get("upload_url")
    if not publish_id or not upload_url:
        raise RuntimeError(f"Missing publish_id/upload_url in TikTok response: {init_resp}")

    upload_video_chunks(upload_url, video_path, video_size, chunk_size)

    last_status = "PROCESSING_UPLOAD"
    post_ids: list[str] = []
    for _ in range(18):
        time.sleep(5.0)
        st_resp = http_json_post(STATUS_URL, {"publish_id": publish_id}, headers=headers)
        st_data = st_resp.get("data") or {}
        last_status = st_data.get("status", last_status)
        if st_data.get("publicaly_available_post_id"):
            post_ids = [str(x) for x in st_data["publicaly_available_post_id"]]
        if last_status in ("SEND_TO_USER_INBOX", "PUBLISH_COMPLETE", "FAILED"):
            if last_status == "FAILED":
                raise RuntimeError(f"TikTok publish failed: {st_data.get('fail_reason', 'unknown')}")
            break

    if mode == "direct":
        if last_status == "PUBLISH_COMPLETE":
            hashtags_verification = verify_direct_post_hashtags(token, post_ids, expected_tags)
        else:
            hashtags_verification = {
                "status": "PENDING_PUBLISH_COMPLETE",
                "tiktok_status": last_status,
                "expected": expected_tags,
                "all_present": False,
            }
    else:
        hashtags_verification = {
            "status": "INBOX_MANUAL_PASTE_REQUIRED",
            "note": (
                "O endpoint inbox/drafts da API oficial do TikTok não envia legenda nem hashtags. "
                "Abra o rascunho no app do TikTok, cole `ready_caption` abaixo e confirme que as "
                "hashtags ficaram azuis/clicáveis antes de clicar em Publicar."
            ),
            "ready_caption": caption,
            "hashtags": expected_tags,
        }

    result = {
        "publish_id": publish_id,
        "tiktok_status": last_status,
        "mode": mode,
        "hashtags_verification": hashtags_verification,
    }
    if mode == "direct":
        result["privacy_level"] = privacy_level
        if creator_info_summary:
            result["creator_info"] = creator_info_summary
        if post_ids:
            result["publicaly_available_post_id"] = post_ids
    return result


def main() -> None:
    _configure_utf8_stdout()
    parser = argparse.ArgumentParser(description="TikTok Content Posting API v2 queue uploader.")
    parser.add_argument(
        "--dry-run",
        "--status",
        dest="dry_run",
        action="store_true",
        help="Inspect token state, caption/hashtag validation, and queue without uploading.",
    )
    parser.add_argument("--auth-url", action="store_true", help="Print the official TikTok OAuth2 authorization URL.")
    parser.add_argument("--exchange-code", type=str, default=None, help="Exchange an OAuth2 authorization code for tokens.")
    parser.add_argument("--save-env", action="store_true", help="Save exchanged tokens directly into .env.")
    parser.add_argument(
        "--creator-info",
        action="store_true",
        help="Call /v2/post/publish/creator_info/query/ and print permitted privacy/interaction options.",
    )
    args = parser.parse_args()

    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    POSTED_DIR.mkdir(parents=True, exist_ok=True)

    env = load_env()
    mode = (env.get("TIKTOK_MODE") or "inbox").strip().lower()
    if mode not in ("inbox", "direct"):
        mode = "inbox"

    privacy_level = (env.get("TIKTOK_PRIVACY_LEVEL") or "PUBLIC_TO_EVERYONE").strip().upper()
    if privacy_level not in VALID_PRIVACY_LEVELS:
        privacy_level = "PUBLIC_TO_EVERYONE"

    if args.auth_url:
        ck = env.get("TIKTOK_CLIENT_KEY", "")
        ru = env.get("TIKTOK_REDIRECT_URI", "")
        if not ck or not ru:
            print(json.dumps({
                "status": "MISSING_APP_KEYS",
                "message": "Adicione TIKTOK_CLIENT_KEY e TIKTOK_REDIRECT_URI no arquivo .env primeiro.",
            }, indent=2, ensure_ascii=False))
            return
        verifier, challenge = generate_pkce_pair()
        upsert_env_keys({"TIKTOK_PKCE_VERIFIER": verifier})
        params = {
            "client_key": ck,
            "scope": OAUTH_SCOPES,
            "response_type": "code",
            "redirect_uri": ru,
            "state": "videosexplicativos",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        print(f"{AUTH_URL}?{urllib.parse.urlencode(params)}")
        return

    if args.exchange_code:
        ck = env.get("TIKTOK_CLIENT_KEY", "")
        cs = env.get("TIKTOK_CLIENT_SECRET", "")
        ru = env.get("TIKTOK_REDIRECT_URI", "")
        if not (ck and cs and ru):
            raise RuntimeError("Missing TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET, or TIKTOK_REDIRECT_URI in .env")
        code = extract_auth_code(args.exchange_code)
        fields = {
            "client_key": ck,
            "client_secret": cs,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": ru,
        }
        pkce_verifier = env.get("TIKTOK_PKCE_VERIFIER", "").strip()
        if pkce_verifier:
            fields["code_verifier"] = pkce_verifier
        try:
            resp = http_form_post(TOKEN_URL, fields)
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"OAuth token HTTP {exc.code}: {err_body}") from exc
        at = resp.get("access_token")
        rt = resp.get("refresh_token")
        if not at:
            raise RuntimeError(f"OAuth exchange failed: {resp.get('error_description', resp.get('error', 'unknown'))}")
        if args.save_env:
            updates = {"TIKTOK_ACCESS_TOKEN": at}
            if rt:
                updates["TIKTOK_REFRESH_TOKEN"] = rt
            upsert_env_keys(updates)
            print(json.dumps({
                "status": "TOKENS_SAVED_TO_ENV",
                "expires_in": resp.get("expires_in"),
                "refresh_expires_in": resp.get("refresh_expires_in"),
                "open_id_set": bool(resp.get("open_id")),
            }, indent=2, ensure_ascii=False))
        else:
            print(json.dumps({
                "status": "TOKEN_EXCHANGE_OK",
                "keys_to_save_in_env": ["TIKTOK_ACCESS_TOKEN"] + (["TIKTOK_REFRESH_TOKEN"] if rt else []),
                "hint": "Execute novamente com --save-env para gravar com segurança no .env sem expor os tokens no log.",
                "expires_in": resp.get("expires_in"),
            }, indent=2, ensure_ascii=False))
        return

    queue = list_queue()
    has_token = bool(env.get("TIKTOK_ACCESS_TOKEN"))
    has_refresh = bool(env.get("TIKTOK_REFRESH_TOKEN") and env.get("TIKTOK_CLIENT_KEY") and env.get("TIKTOK_CLIENT_SECRET"))

    if args.creator_info:
        if not has_token and not has_refresh:
            raise RuntimeError("Missing TIKTOK_ACCESS_TOKEN (or refresh credentials) in .env")
        token = env.get("TIKTOK_ACCESS_TOKEN", "")
        if not token and has_refresh:
            token = refresh_access_token(env) or ""
        try:
            info = query_creator_info(token)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and has_refresh:
                new_tok = refresh_access_token(env)
                if not new_tok:
                    raise
                info = query_creator_info(new_tok)
            else:
                raise
        print(json.dumps({"status": "CREATOR_INFO_OK", "data": info}, indent=2, ensure_ascii=False))
        return

    if args.dry_run:
        nxt = queue[0] if queue else None
        cap_info = read_caption_info(nxt) if nxt else None
        print(json.dumps({
            "status": "DRY_RUN",
            "mode": mode,
            "privacy_level": privacy_level if mode == "direct" else "N/A (inbox drafts)",
            "oauth_scopes": OAUTH_SCOPES,
            "hashtag_check_strategy": (
                "api_video_query_after_publish" if mode == "direct" else "inbox_manual_paste_required"
            ),
            "token_configured": has_token,
            "refresh_configured": has_refresh,
            "queue_dir": str(QUEUE_DIR),
            "queue_count": len(queue),
            "queue_files": [p.name for p in queue],
            "next_video": nxt.name if nxt else None,
            "next_caption_preview": (cap_info["caption"][:180] if cap_info else None),
            "next_caption_validation": (
                {
                    "valid": cap_info["valid"],
                    "hashtag_count": cap_info["hashtag_count"],
                    "hashtags": cap_info["hashtags"],
                    "char_count": cap_info["char_count"],
                    "warnings": cap_info["warnings"],
                    "caption_file_exists": cap_info["caption_file_exists"],
                }
                if cap_info
                else None
            ),
        }, indent=2, ensure_ascii=False))
        return

    if not queue:
        res = {
            "status": "QUEUE_EMPTY",
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "queue_dir": str(QUEUE_DIR),
            "message": "Nenhum vídeo .mp4 aguardando em out/fila-tiktok/.",
        }
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    if not has_token and not has_refresh:
        res = {
            "status": "AUTH_REQUIRED",
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "queue_count": len(queue),
            "next_video": queue[0].name,
            "missing_env_keys": ["TIKTOK_ACCESS_TOKEN"],
            "optional_refresh_keys": ["TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_REFRESH_TOKEN", "TIKTOK_REDIRECT_URI"],
            "hint": "Consulte e:\\Videosexplicativos\\out\\fila-tiktok\\README.md para conectar sua conta TikTok Developers.",
        }
        append_log(res)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    target = queue[0]
    cap_info = read_caption_info(target)
    caption = cap_info["caption"]
    expected_tags = cap_info["hashtags"]

    token = env.get("TIKTOK_ACCESS_TOKEN", "")
    if not token and has_refresh:
        token = refresh_access_token(env) or ""

    try:
        try:
            pub = init_and_publish(token, mode, target, caption, privacy_level, expected_tags)
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and has_refresh:
                new_tok = refresh_access_token(env)
                if not new_tok:
                    raise
                pub = init_and_publish(new_tok, mode, target, caption, privacy_level, expected_tags)
            else:
                raise
    except Exception as exc:  # noqa: BLE001
        err_rec = {
            "status": "ERROR",
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "video": target.name,
            "mode": mode,
            "error": str(exc),
        }
        append_log(err_rec)
        print(json.dumps(err_rec, indent=2, ensure_ascii=False))
        raise SystemExit(1)

    dest_mp4 = POSTED_DIR / target.name
    shutil.move(str(target), str(dest_mp4))
    src_txt = target.with_suffix(".txt")
    if src_txt.exists():
        shutil.move(str(src_txt), str(POSTED_DIR / src_txt.name))

    ok_rec = {
        "status": "POSTED",
        "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
        "video": target.name,
        "moved_to": str(dest_mp4),
        "caption_used": caption[:200],
        "caption_validation": {
            "valid": cap_info["valid"],
            "hashtag_count": cap_info["hashtag_count"],
            "hashtags": cap_info["hashtags"],
            "char_count": cap_info["char_count"],
            "warnings": cap_info["warnings"],
        },
        **pub,
    }
    append_log(ok_rec)
    print(json.dumps(ok_rec, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
