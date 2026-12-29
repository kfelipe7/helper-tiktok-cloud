#!/usr/bin/env python3
"""Caption & hashtag validator for TikTok uploads (`out/fila-tiktok/<slug>.txt`).

Ensures captions fit within TikTok's 2200-char limit, deduplicates hashtags
case-insensitively, removes glued trailing punctuation, flags malformed tags,
and verifies published hashtags returned by the TikTok API.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

MAX_CAPTION_CHARS = 2200
MIN_RECOMMENDED_TAGS = 5
MAX_RECOMMENDED_TAGS = 7
VALID_HASHTAG_RE = re.compile(r"^#[0-9A-Za-zÀ-ÿ_]{2,40}$")
EXTRACT_HASHTAG_RE = re.compile(r"#[0-9A-Za-zÀ-ÿ_]{2,40}")
TRAILING_PUNCT_RE = re.compile(r"[.,;!?:\)\]\}\"'»”’…]+$")
TOKEN_HASH_RE = re.compile(r"#\S+")


def _configure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _clean_hash_token(token: str) -> str:
    return TRAILING_PUNCT_RE.sub("", token.strip())


def validate_and_format_caption(raw_text: str, topic_hint: str = "") -> dict:
    """Validate and normalize a TikTok caption with clean separated hashtags."""
    text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    # Handle literal "\n" passed via CLI args on shells where it isn't expanded
    if "\n" not in text and "\\n" in text:
        text = text.replace("\\n", "\n").strip()

    warnings: list[str] = []
    invalid_hashtags: list[str] = []
    valid_tags: list[str] = []
    seen_lower: set[str] = set()

    body_lines: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            body_lines.append("")
            continue

        tokens = line.split()
        hash_tokens = [t for t in tokens if t.startswith("#")]
        # Extract hashtags embedded anywhere in the line too
        inline_hashes = TOKEN_HASH_RE.findall(line)
        for tok in inline_hashes:
            cleaned = _clean_hash_token(tok)
            if not cleaned or cleaned == "#":
                invalid_hashtags.append(tok)
                continue
            if VALID_HASHTAG_RE.match(cleaned):
                low = cleaned.lower()
                if low not in seen_lower:
                    seen_lower.add(low)
                    valid_tags.append(cleaned)
            else:
                invalid_hashtags.append(tok)

        # If the entire line consists of hashtags, omit it from body (re-added cleanly at bottom)
        if hash_tokens and len(hash_tokens) == len(tokens):
            continue

        # Otherwise strip hashtags from the line while keeping non-tag copy clean
        if inline_hashes:
            cleaned_line = TOKEN_HASH_RE.sub("", line)
            cleaned_line = re.sub(r"[ \t]{2,}", " ", cleaned_line).strip()
            if cleaned_line:
                body_lines.append(cleaned_line)
        else:
            body_lines.append(line)

    # Collapse excessive blank lines in body
    normalized_body_lines: list[str] = []
    prev_blank = True
    for ln in body_lines:
        if ln == "":
            if not prev_blank:
                normalized_body_lines.append("")
            prev_blank = True
        else:
            normalized_body_lines.append(ln)
            prev_blank = False
    while normalized_body_lines and normalized_body_lines[-1] == "":
        normalized_body_lines.pop()

    body = "\n".join(normalized_body_lines).strip()
    if not body and topic_hint:
        body = topic_hint.strip()

    tags_line = " ".join(valid_tags)
    if invalid_hashtags:
        warnings.append(
            f"Hashtags inválidas removidas/ignoradas: {', '.join(invalid_hashtags)}"
        )

    if len(valid_tags) == 0:
        warnings.append(
            f"Nenhuma hashtag válida encontrada (recomendado: {MIN_RECOMMENDED_TAGS}–{MAX_RECOMMENDED_TAGS})."
        )
    elif len(valid_tags) < MIN_RECOMMENDED_TAGS:
        warnings.append(
            f"Poucas hashtags ({len(valid_tags)}). Recomendado: {MIN_RECOMMENDED_TAGS}–{MAX_RECOMMENDED_TAGS}."
        )
    elif len(valid_tags) > MAX_RECOMMENDED_TAGS:
        warnings.append(
            f"Muitas hashtags ({len(valid_tags)}). Recomendado: {MIN_RECOMMENDED_TAGS}–{MAX_RECOMMENDED_TAGS} para evitar dispersão."
        )

    # Assemble final caption
    if body and tags_line:
        caption = f"{body}\n\n{tags_line}"
    elif body:
        caption = body
    else:
        caption = tags_line

    # Enforce TikTok 2200-char limit by trimming body first (preserving hashtags if possible)
    if len(caption) > MAX_CAPTION_CHARS:
        warnings.append(
            f"Legenda excedia {MAX_CAPTION_CHARS} caracteres ({len(caption)}); texto truncado preservando hashtags."
        )
        if tags_line and len(tags_line) + 3 < MAX_CAPTION_CHARS:
            allowed_body = MAX_CAPTION_CHARS - len(tags_line) - 3
            body = body[:allowed_body].rstrip() + "…"
            caption = f"{body}\n\n{tags_line}"
        else:
            caption = caption[: MAX_CAPTION_CHARS - 1].rstrip() + "…"

    valid = (
        len(caption) <= MAX_CAPTION_CHARS
        and len(valid_tags) >= 1
        and len(invalid_hashtags) == 0
    )

    result = {
        "caption": caption,
        "body": body,
        "hashtags": valid_tags,
        "hashtag_count": len(valid_tags),
        "char_count": len(caption),
        "valid": valid,
        "warnings": warnings,
    }
    if invalid_hashtags:
        result["invalid_hashtags"] = invalid_hashtags
    return result


def verify_published_hashtags(expected_tags: list[str], published_text: str) -> dict:
    """Verify whether expected hashtags appear cleanly in published TikTok text."""
    extracted = EXTRACT_HASHTAG_RE.findall(published_text or "")
    published_lower = {t.lower() for t in extracted}

    clean_expected: list[str] = []
    seen: set[str] = set()
    for tag in expected_tags:
        cleaned = _clean_hash_token(tag)
        if cleaned and not cleaned.startswith("#"):
            cleaned = f"#{cleaned}"
        low = cleaned.lower()
        if cleaned and low not in seen:
            seen.add(low)
            clean_expected.append(cleaned)

    found = [t for t in clean_expected if t.lower() in published_lower]
    missing = [t for t in clean_expected if t.lower() not in published_lower]
    return {
        "expected": clean_expected,
        "found": found,
        "missing": missing,
        "all_present": len(missing) == 0 and len(clean_expected) > 0,
    }


def main() -> None:
    _configure_utf8_stdout()
    parser = argparse.ArgumentParser(description="Validate and format TikTok captions and hashtags.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--file", type=str, help="Path to a .txt caption file.")
    group.add_argument("--text", type=str, help="Raw caption text to validate.")
    parser.add_argument("--topic", type=str, default="", help="Fallback topic hint if caption body is empty.")
    parser.add_argument(
        "--verify-published",
        type=str,
        default=None,
        help="Optional published TikTok text to compare expected hashtags against.",
    )
    args = parser.parse_args()

    if args.file:
        path = Path(args.file)
        if not path.exists():
            print(json.dumps({"valid": False, "error": f"Arquivo não encontrado: {path}"}, ensure_ascii=False))
            raise SystemExit(1)
        raw = path.read_text(encoding="utf-8")
        topic_hint = args.topic or path.stem.replace("-", " ").replace("_", " ").capitalize()
    else:
        raw = args.text
        topic_hint = args.topic

    result = validate_and_format_caption(raw, topic_hint=topic_hint)
    if args.verify_published is not None:
        result["published_verification"] = verify_published_hashtags(
            result["hashtags"], args.verify_published
        )

    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
