"""Optional Gemini-backed color suggestion for Color Games.

The API key stays server-side. Gemini produces a suggestion from the saved
history, while the caller keeps the statistical exact-combination ranker as
the fallback and reference baseline.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import Counter, OrderedDict
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

logger = logging.getLogger("supralotto.gemini_color_picker")

_CACHE_TTL_SECONDS = 300
_CACHE_LIMIT = 128
_cache: OrderedDict[tuple[str, str, str], tuple[float, list[str]]] = OrderedDict()
_cache_lock = threading.Lock()


def _generate_gemini_color_pick(
    user_id: str,
    history: list[dict[str, Any]],
    color_ids: tuple[str, ...],
) -> tuple[list[str] | None, str]:
    """Return a validated three-color Gemini suggestion and its availability."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, "not_configured"

    model = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]+", model):
        logger.warning("Invalid GEMINI_MODEL value")
        return None, "unavailable"

    dice_rows = [
        [str(color).strip().upper() for color in row.get("dice", [])]
        for row in history
        if len(row.get("dice", [])) == 3
        and all(str(color).strip().upper() in color_ids for color in row.get("dice", []))
    ]
    if not dice_rows:
        return None, "unavailable"

    color_counts = Counter(color for row in dice_rows for color in row)
    prompt_data = {
        "color_ids": list(color_ids),
        "round_count": len(dice_rows),
        "all_history_color_counts": dict(color_counts),
        "latest_100_rounds_oldest_to_newest": dice_rows[-100:],
    }
    payload_fingerprint = hashlib.sha256(
        json.dumps(prompt_data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    cache_key = (user_id, model, payload_fingerprint)
    now = time.monotonic()

    with _cache_lock:
        cached = _cache.get(cache_key)
        if cached and now - cached[0] < _CACHE_TTL_SECONDS:
            _cache.move_to_end(cache_key)
            return list(cached[1]), "ready"

    request_body = {
        "system_instruction": {
            "parts": [{
                "text": (
                    "You are an independent color-game forecaster. Review the supplied draws in chronological order before proposing the next three colors. "
                    "Consider recent rounds, per-position transitions, frequency, streaks, and gaps alongside the longer-term counts. Explain nothing outside the JSON. Do not copy another picker's output. "
                    "Past results are uncertain evidence and do not guarantee future outcomes; never claim a guaranteed hit rate or probability. "
                    "Return exactly three distinct valid color IDs from color_ids as JSON with the key colors, and no other keys."
                )}
            ]
        },
        "contents": [{
            "role": "user",
            "parts": [{"text": json.dumps(prompt_data, separators=(",", ":"))}],
        }],
        "generationConfig": {
            "temperature": 0.3,
            "responseMimeType": "application/json",
        },
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    request = Request(
        url,
        data=json.dumps(request_body).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )

    try:
        if os.environ.get("SUPRALOTTO_D1") == "1":
            # Python Workers run in Pyodide; urllib sockets cannot reach the
            # network. Use the Workers Fetch API through the JS bridge.
            from js import fetch, Object
            from pyodide.ffi import run_sync, to_js

            options = to_js({
                "method": "POST",
                "headers": {"Content-Type": "application/json", "x-goog-api-key": api_key},
                "body": json.dumps(request_body),
            }, dict_converter=Object.fromEntries)
            response = run_sync(fetch(url, options))
            response_text = str(run_sync(response.text()))
            if not response.ok:
                logger.warning("Gemini API returned HTTP %s", response.status)
                return None, "unavailable"
            result = json.loads(response_text)
        else:
            with urlopen(request, timeout=12) as response:
                result = json.loads(response.read().decode("utf-8"))
        text = result["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        colors = parsed.get("colors") if isinstance(parsed, dict) else None
        if (
            not isinstance(colors, list)
            or len(colors) != 3
            or any(not isinstance(color, str) for color in colors)
        ):
            logger.warning("Gemini returned a malformed color pick")
            return None, "unavailable"

        normalized = [color.strip().upper() for color in colors]
        if len(set(normalized)) != 3 or any(color not in color_ids for color in normalized):
            logger.warning("Gemini returned invalid or duplicate colors")
            return None, "unavailable"

        with _cache_lock:
            _cache[cache_key] = (time.monotonic(), normalized)
            _cache.move_to_end(cache_key)
            while len(_cache) > _CACHE_LIMIT:
                _cache.popitem(last=False)
        return normalized, "ready"
    except Exception as exc:
        logger.warning("Gemini color suggestion unavailable: %s", type(exc).__name__)
        return None, "unavailable"


def generate_gemini_color_pick(user_id, history, color_ids):
    """Use Gemini first, then a separately labelled Groq suggestion."""
    colors, status = _generate_gemini_color_pick(user_id, history, color_ids)
    if status == "ready":
        return colors, "ready"
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        return None, status
    rows = [row.get("dice", []) for row in history[-100:] if len(row.get("dice", [])) == 3]
    if not rows:
        return None, "unavailable"
    body = {"model": os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile"),
            "messages": [{"role": "system", "content": "Review the ordered draw history, including recent rounds, transitions, positions, streaks and frequency, then suggest three distinct valid colors. Return JSON only with a colors array. Past results do not guarantee future outcomes."},
                         {"role": "user", "content": json.dumps({"color_ids": color_ids, "draws": rows})}],
            "temperature": 0.3, "response_format": {"type": "json_object"}}
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    try:
        if os.environ.get("SUPRALOTTO_D1") == "1":
            from js import fetch, Object
            from pyodide.ffi import run_sync, to_js
            response = run_sync(fetch(url, to_js({"method": "POST", "headers": headers, "body": json.dumps(body)}, dict_converter=Object.fromEntries)))
            if not response.ok:
                logger.warning("Groq API returned HTTP %s", response.status)
                return None, "unavailable"
            result = json.loads(str(run_sync(response.text())))
        else:
            req = Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
            with urlopen(req, timeout=12) as response:
                result = json.loads(response.read().decode("utf-8"))
        values = json.loads(result["choices"][0]["message"]["content"]).get("colors")
        if not isinstance(values, list) or len(values) != 3 or not all(isinstance(x, str) for x in values):
            return None, "unavailable"
        colors = [x.strip().upper() for x in values]
        if len(set(colors)) != 3 or any(x not in color_ids for x in colors):
            return None, "unavailable"
        return colors, "groq_ready"
    except Exception as exc:
        logger.warning("Groq suggestion unavailable: %s", type(exc).__name__)
        return None, "unavailable"
