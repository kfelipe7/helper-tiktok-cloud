#!/usr/bin/env python3
"""24/7 Cloud Daily TikTok Poster (runs inside GitHub Actions on Ubuntu).

Workflow:
1. Reads GitHub Release tag `fila-tiktok` for queued `.mp4` (and matching `.txt`) assets.
2. Downloads the oldest `.mp4` + `.txt` into `/tmp/fila-tiktok/`.
3. Invokes `scripts/tiktok_poster.py` using Secrets passed via environment variables.
4. If TikTok rotates OAuth tokens (`TIKTOK_TOKEN_OUT_JSON`), encrypts and updates
   `TIKTOK_ACCESS_TOKEN` / `TIKTOK_REFRESH_TOKEN` in GitHub Actions Secrets via `GH_PAT`.
5. On `POSTED` success, removes the uploaded `.mp4` and `.txt` assets from the Release so
   they are never posted twice, and writes a Markdown report to `$GITHUB_STEP_SUMMARY`.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

RELEASE_TAG = "fila-tiktok"
GITHUB_API = "https://api.github.com"


def _gh_request(url: str, token: str, method: str = "GET", data: bytes | None = None, content_type: str = "application/json") -> bytes:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "videosexplicativos-cloud-poster",
    }
    if data is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=180) as resp:
        return resp.read()


def _write_summary(markdown: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")
    print(markdown)


def _update_github_secret(repo: str, pat: str, name: str, value: str) -> None:
    from nacl import encoding, public

    pk_data = json.loads(_gh_request(f"{GITHUB_API}/repos/{repo}/actions/secrets/public-key", pat).decode("utf-8"))
    pub_key = public.PublicKey(pk_data["key"].encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(pub_key)
    encrypted = base64.b64encode(sealed_box.encrypt(value.encode("utf-8"))).decode("utf-8")
    payload = json.dumps({"encrypted_value": encrypted, "key_id": pk_data["key_id"]}).encode("utf-8")
    _gh_request(f"{GITHUB_API}/repos/{repo}/actions/secrets/{name}", pat, method="PUT", data=payload)


def main() -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    read_token = (os.environ.get("GH_PAT") or os.environ.get("GITHUB_TOKEN") or "").strip()
    pat = os.environ.get("GH_PAT", "").strip()
    if not repo or not read_token:
        raise RuntimeError("Missing GITHUB_REPOSITORY or GITHUB_TOKEN/GH_PAT environment variables.")

    # 1. Fetch `fila-tiktok` release
    try:
        rel = json.loads(_gh_request(f"{GITHUB_API}/repos/{repo}/releases/tags/{RELEASE_TAG}", read_token).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            _write_summary("## TikTok Cloud Queue\n- Status: `QUEUE_EMPTY` (release `fila-tiktok` ainda não existe).")
            return
        raise

    assets = rel.get("assets") or []
    mp4s = [a for a in assets if str(a.get("name", "")).lower().endswith(".mp4")]
    mp4s.sort(key=lambda a: (a.get("created_at", ""), a.get("name", "").lower()))

    if not mp4s:
        _write_summary("## TikTok Cloud Queue\n- Status: `QUEUE_EMPTY` — nenhum `.mp4` aguardando na release `fila-tiktok`.")
        return

    target = mp4s[0]
    mp4_name = target["name"]
    stem = mp4_name[:-4]
    txt_asset = next((a for a in assets if a.get("name") == f"{stem}.txt"), None)

    queue_dir = Path("/tmp/fila-tiktok")
    posted_dir = Path("/tmp/postados")
    token_out_json = Path("/tmp/refreshed_tokens.json")
    log_file = Path("/tmp/tiktok_post_log.jsonl")
    queue_dir.mkdir(parents=True, exist_ok=True)
    posted_dir.mkdir(parents=True, exist_ok=True)
    if token_out_json.exists():
        token_out_json.unlink()

    # 2. Download oldest .mp4 + matching .txt
    dl_headers = {
        "Authorization": f"Bearer {read_token}",
        "Accept": "application/octet-stream",
        "User-Agent": "videosexplicativos-cloud-poster",
    }
    for asset in ([target] + ([txt_asset] if txt_asset else [])):
        req = urllib.request.Request(asset["url"], headers=dl_headers)
        with urllib.request.urlopen(req, timeout=300) as resp:
            (queue_dir / asset["name"]).write_bytes(resp.read())

    # 3. Invoke tiktok_poster.py
    script_path = Path(__file__).resolve().parent / "tiktok_poster.py"
    sub_env = os.environ.copy()
    sub_env["TIKTOK_QUEUE_DIR"] = str(queue_dir)
    sub_env["TIKTOK_POSTED_DIR"] = str(posted_dir)
    sub_env["TIKTOK_LOG_FILE"] = str(log_file)
    sub_env["TIKTOK_ENV_PATH"] = "/tmp/nonexistent.env"
    sub_env["TIKTOK_TOKEN_OUT_JSON"] = str(token_out_json)

    proc = subprocess.run([sys.executable, str(script_path)], env=sub_env, capture_output=True, text=True)
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()

    # 4. Persist rotated OAuth tokens back to GitHub Secrets (never print token values!)
    rotated_keys: list[str] = []
    if token_out_json.exists():
        if pat:
            new_tokens = json.loads(token_out_json.read_text(encoding="utf-8"))
            for k, v in new_tokens.items():
                if v:
                    _update_github_secret(repo, pat, k, v)
                    rotated_keys.append(k)
        else:
            print("[WARN] TikTok rotated tokens but GH_PAT secret is missing — add GH_PAT to persist new tokens!")

    if proc.returncode != 0:
        _write_summary(
            f"## TikTok Cloud Poster — ERROR\n"
            f"- Video: `{mp4_name}`\n"
            f"- Exit code: `{proc.returncode}`\n"
            f"- Output:\n```\n{stdout[-1200:]}\n{stderr[-800:]}\n```"
        )
        raise SystemExit(proc.returncode)

    result = json.loads(stdout) if stdout.startswith("{") else {"raw": stdout}
    status = result.get("status")

    # 5. Remove uploaded assets from Release only on confirmed POSTED
    removed: list[str] = []
    if status == "POSTED":
        for asset in ([target] + ([txt_asset] if txt_asset else [])):
            _gh_request(f"{GITHUB_API}/repos/{repo}/releases/assets/{asset['id']}", read_token, method="DELETE")
            removed.append(asset["name"])

    hv = result.get("hashtags_verification") or {}
    lines = [
        "## TikTok Cloud Poster",
        f"- **Status:** `{status}`",
        f"- **Video:** `{mp4_name}`",
        f"- **Mode:** `{result.get('mode', 'inbox')}`",
        f"- **TikTok Status:** `{result.get('tiktok_status', '-')}`",
        f"- **Publish ID:** `{result.get('publish_id', '-')}`",
        f"- **Remaining in cloud queue:** `{max(0, len(mp4s) - (1 if status == 'POSTED' else 0))}`",
    ]
    if rotated_keys:
        lines.append(f"- **Rotated secrets persisted:** `{', '.join(rotated_keys)}`")
    if removed:
        lines.append(f"- **Removed from release:** `{', '.join(removed)}`")
    if hv.get("status"):
        lines.append(f"- **Hashtag Verification:** `{hv['status']}`")
    if hv.get("ready_caption"):
        lines.append("\n### Ready Caption (Inbox Manual Paste)\n```text\n" + hv["ready_caption"] + "\n```")
    if hv.get("share_url"):
        lines.append(f"- **Share URL:** {hv['share_url']}")

    _write_summary("\n".join(lines))


if __name__ == "__main__":
    main()
