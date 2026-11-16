"""Compact scrape payloads before LLM calls to cut tokens, latency, and free-tier failures."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


def _clip(text: str | None, limit: int) -> str | None:
    if text is None:
        return None
    value = str(text).strip()
    if not value:
        return None
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


def text_was_clipped(value):
    if isinstance(value, dict):
        return any(
            value.get(key) is True for key in ("caption_truncated", "transcript_truncated")
        ) or any(text_was_clipped(item) for item in value.values())
    if isinstance(value, list):
        return any(text_was_clipped(item) for item in value)
    return False


def compact_reel(
    reel: dict[str, Any],
    *,
    transcript_chars: int = 1600,
    caption_chars: int = 500,
    max_comments: int = 5,
) -> dict[str, Any]:
    comments = []
    for item in (reel.get("latest_comments") or [])[:max_comments]:
        if isinstance(item, dict):
            comments.append(
                {
                    "text": _clip(item.get("text"), 180) or "",
                    "likes_count": item.get("likes_count"),
                }
            )
    return {
        "shortcode": reel.get("shortcode"),
        "url": reel.get("url"),
        "title": _clip(reel.get("title"), 180) or "",
        "caption": _clip(reel.get("caption"), caption_chars) or "",
        "caption_truncated": len(str(reel.get("caption") or "")) > caption_chars,
        "hashtags": list(reel.get("hashtags") or [])[:12],
        "mentions": list(reel.get("mentions") or [])[:8],
        "likes_count": reel.get("likes_count"),
        "comments_count": reel.get("comments_count"),
        "play_count": reel.get("play_count"),
        "view_count": reel.get("view_count"),
        "shares_count": reel.get("shares_count"),
        "duration": reel.get("duration"),
        "timestamp": reel.get("timestamp"),
        "music": reel.get("music"),
        "transcript": _clip(reel.get("transcript"), transcript_chars),
        "transcript_truncated": len(str(reel.get("transcript") or "")) > transcript_chars,
        "first_comment": _clip(reel.get("first_comment"), 180),
        "latest_comments": comments,
    }


def compact_metrics(metrics: dict[str, Any] | None) -> dict[str, Any]:
    if not metrics:
        return {}
    out = deepcopy(metrics)
    hooks = []
    for hook in out.get("hooks") or []:
        if not isinstance(hook, dict):
            continue
        hooks.append(
            {
                "shortcode": hook.get("shortcode"),
                "text": _clip(hook.get("text"), 220),
            }
        )
    out["hooks"] = hooks
    return out


def compact_creator_context(
    creator: dict[str, Any] | None,
    *,
    transcript_chars: int = 1600,
) -> dict[str, Any]:
    """Influencer comparison only needs creator metrics + prior analysis, not raw reels."""
    if not creator:
        return {}
    return {
        "metrics": compact_metrics(creator.get("metrics") or {}),
        "analysis": creator.get("analysis") or {},
        "reels_count": len(creator.get("reels") or []),
        # Tiny sample of top reels for transfer learning without full dump.
        "sample_reels": [
            compact_reel(r, transcript_chars=min(800, transcript_chars), max_comments=2)
            for r in (creator.get("reels") or [])[:3]
            if isinstance(r, dict)
        ],
    }


def compact_analysis_payload(
    data: dict[str, Any],
    *,
    transcript_chars: int = 1600,
) -> dict[str, Any]:
    out = deepcopy(data)
    if isinstance(out.get("reels"), list):
        out["reels"] = [
            compact_reel(r, transcript_chars=transcript_chars)
            for r in out["reels"]
            if isinstance(r, dict)
        ]
    if isinstance(out.get("metrics"), dict):
        out["metrics"] = compact_metrics(out["metrics"])
    if isinstance(out.get("influencers"), list):
        compacted = []
        for row in out["influencers"]:
            if not isinstance(row, dict):
                continue
            compacted.append(
                {
                    "profile": row.get("profile") or {},
                    "metrics": compact_metrics(row.get("metrics") or {}),
                    "reels": [
                        compact_reel(r, transcript_chars=transcript_chars)
                        for r in (row.get("reels") or [])
                        if isinstance(r, dict)
                    ],
                }
            )
        out["influencers"] = compacted
    if "creator" in out:
        out["creator"] = compact_creator_context(
            out.get("creator") if isinstance(out.get("creator"), dict) else {},
            transcript_chars=transcript_chars,
        )
    return out


def compact_deep_dive_payload(
    data: dict[str, Any],
    *,
    transcript_chars: int = 2000,
) -> dict[str, Any]:
    out = deepcopy(data)
    if isinstance(out.get("reels"), list):
        out["reels"] = [
            compact_reel(r, transcript_chars=transcript_chars, caption_chars=600, max_comments=3)
            for r in out["reels"]
            if isinstance(r, dict)
        ]
    return out
