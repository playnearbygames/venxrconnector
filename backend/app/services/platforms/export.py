"""Writes the platform list the frontend pre-renders with (frontend/src/lib/platforms.json).

The home page lists every platform. Its pre-rendered HTML is built without a server, so the build reads this file;
the live list (with tool counts and which platforms this server can connect) replaces it once the page loads.
tests/test_connectors.py fails when the file is out of date. Regenerate it after adding or renaming a platform:

    .venv/bin/python -m app.services.platforms.export
"""

import json
from pathlib import Path
from typing import Any

from app.services.platforms.registry import KIND_TITLES, SPECS

OUT = Path(__file__).resolve().parents[4] / "frontend" / "src" / "lib" / "platforms.json"


def public_info(key: str) -> dict[str, Any]:
    """A platform as the public site shows it (camelCase, like the API)."""
    sp = SPECS[key]
    return {
        "key": key,
        "name": sp.name,
        "kind": sp.kind,
        "kindTitle": KIND_TITLES[sp.kind],
        "about": sp.about,
        "color": sp.color,
        "short": sp.short,
    }


def render() -> str:
    return json.dumps([public_info(k) for k in SPECS], indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    OUT.write_text(render(), encoding="utf-8")
    print(f"wrote {len(SPECS)} platforms to {OUT}")
