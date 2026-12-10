"""Server-to-server callbacks: Dodo Payments webhooks and Meta's data-deletion request.

Both authenticate by signature (no cookie, CSRF-exempt) and read the raw body.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
from typing import Any
from urllib.parse import parse_qs

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import db_session, public_router
from app.core.config import get_settings
from app.core.database import execute
from app.core.errors import error_body
from app.services import billing_dodo

log = logging.getLogger("venxr.webhooks")
router = public_router(policy="webhook", tags=["webhooks"])
MAX_BODY = 1024 * 1024


async def _raw_body(request: Request) -> bytes | None:
    body = await request.body()
    return None if len(body) > MAX_BODY else body


@router.post("/webhooks/dodo", include_in_schema=False)
async def dodo_webhook(request: Request, db: AsyncSession = Depends(db_session)) -> JSONResponse:
    """401 bad signature, 400 unreadable body, 200 processed or duplicate, 500 on our failure (Dodo retries)."""
    raw = await _raw_body(request)
    h = request.headers
    webhook_id = h.get("webhook-id")
    if raw is None or not billing_dodo.verify_webhook(
        raw, webhook_id, h.get("webhook-timestamp"), h.get("webhook-signature")
    ):
        return JSONResponse(error_body("bad_signature", "bad signature"), status_code=401)
    try:
        evt = json.loads(raw)
        if not isinstance(evt, dict):
            raise ValueError("not an object")
    except ValueError:
        return JSONResponse(error_body("bad_payload", "invalid JSON"), status_code=400)
    try:
        fresh = await billing_dodo.handle_event(db, str(webhook_id)[:200], evt)
    except Exception:
        log.exception("dodo webhook %s failed", webhook_id)
        return JSONResponse(error_body("processing_failed", "processing failed"), status_code=500)
    log.info("dodo %s %s%s", evt.get("type"), webhook_id, "" if fresh else " (duplicate)")
    return JSONResponse({"ok": True})


def parse_signed_request(signed: str) -> dict[str, Any] | None:
    """Meta signed_request: "<base64url sig>.<base64url json>", HMAC-SHA256 with the app secret."""
    secret = get_settings().meta_app_secret
    sig, _, payload = signed.partition(".")
    if not sig or not payload or not secret:
        return None
    expected = base64.urlsafe_b64encode(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expected.rstrip(b"="), sig.rstrip("=").encode()):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


@router.post("/meta/data-deletion", include_in_schema=False)
async def meta_data_deletion(request: Request, db: AsyncSession = Depends(db_session)) -> JSONResponse:
    """Deletes the Meta connections of that Facebook user and returns a status URL and confirmation code."""
    raw = await _raw_body(request) or b""
    fields = parse_qs(raw.decode("utf-8", errors="replace"), max_num_fields=20)
    data = parse_signed_request((fields.get("signed_request") or [""])[0][:8192])
    if not data or not data.get("user_id"):
        return JSONResponse(error_body("invalid_signed_request", "invalid signed_request"), status_code=400)
    fb_user = str(data["user_id"])[:100]
    await execute(db, "delete from connections where platform = 'meta' and external_account_id = :x", {"x": fb_user})
    code = secrets.token_hex(9)
    await execute(
        db,
        "insert into deletion_requests(confirmation_code, platform, external_user_id) values (:c, 'meta', :x)",
        {"c": code, "x": fb_user},
    )
    return JSONResponse({"url": f"{get_settings().base_url}/data-deletion?code={code}", "confirmation_code": code})
