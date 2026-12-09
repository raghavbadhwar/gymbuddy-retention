"""WhatsApp callback verification and retryable inbound message processing."""
import hmac
import json
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from loguru import logger
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import require_admin
from app.config import settings
from app.database import get_db
from app.flows.handlers import MessageHandler
from app.models.message import WebhookReceipt
from app.services.ai_engine import ai_engine
from app.services.member_service import MemberService
from app.services.whatsapp_service import whatsapp_service

router = APIRouter(prefix="/api/v1/webhooks", tags=["Webhooks"])
media_types = {"image", "audio", "video", "document", "sticker"}


@router.get("/whatsapp", response_class=PlainTextResponse)
async def verify_webhook(
    hub_mode: Annotated[str, Query(alias="hub.mode")],
    hub_verify_token: Annotated[str, Query(alias="hub.verify_token")],
    hub_challenge: Annotated[str, Query(alias="hub.challenge", min_length=1, max_length=255)],
):
    token = settings.whatsapp_verify_token
    if hub_mode != "subscribe" or not token or not hmac.compare_digest(
        hub_verify_token.encode(), token.encode()
    ):
        raise HTTPException(status_code=403, detail="Verification failed")
    return hub_challenge


@router.post("/whatsapp")
async def receive_message(request: Request, db: Session = Depends(get_db)):
    secret = settings.whatsapp_app_secret
    if not secret:
        raise HTTPException(status_code=503, detail="WhatsApp callback is not configured")

    body = await request.body()
    expected = "sha256=" + hmac.digest(secret.encode(), body, "sha256").hex()
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Invalid callback signature")
    try:
        payload = json.loads(body)
        messages = list(whatsapp_service.parse_webhook_messages(payload))
    except (AttributeError, ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid callback payload") from None

    for message in messages:
        try:
            await _process_delivery(db, message)
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning("WhatsApp message processing failed: {}", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Message processing will be retried") from None

    return {"status": "ok"}


def _claim_delivery(db: Session, message_id: str) -> WebhookReceipt | None:
    now = datetime.utcnow()
    receipt = WebhookReceipt(message_id=message_id, state="processing", updated_at=now)
    db.add(receipt)
    try:
        db.commit()
        return receipt
    except IntegrityError:
        db.rollback()

    receipt = db.get(WebhookReceipt, message_id)
    if receipt is None:
        raise HTTPException(status_code=503, detail="Message processing will be retried")
    if receipt.state == "delivered":
        return None

    updated = db.execute(
        update(WebhookReceipt)
        .where(
            WebhookReceipt.message_id == message_id,
            WebhookReceipt.state == receipt.state,
            WebhookReceipt.updated_at == receipt.updated_at,
        )
        .where(
            WebhookReceipt.state.in_(["retry", "ready"])
            | (WebhookReceipt.updated_at < now - timedelta(minutes=10))
        )
        .values(state="processing", updated_at=now)
    )
    db.commit()
    if not updated.rowcount:
        raise HTTPException(status_code=503, detail="Message is already being processed")
    return receipt


async def _process_delivery(db: Session, message: dict) -> None:
    receipt = _claim_delivery(db, message["message_id"])
    if receipt is None:
        return

    try:
        if receipt.response is None:
            response = await _build_response(db, message)
            receipt.response = {"reply": response}
            db.commit()
        await _send_response(message["from"], receipt.response["reply"])
    except Exception:
        db.rollback()
        receipt.state = "ready" if receipt.response is not None else "retry"
        receipt.updated_at = datetime.utcnow()
        db.commit()
        raise

    receipt.state = "delivered"
    receipt.updated_at = datetime.utcnow()
    receipt.response = None
    db.commit()


async def _build_response(db: Session, message: dict):
    phone = message["from"]
    content = message["content"]
    if message["type"] in media_types:
        return ai_engine.get_media_response(message["type"])
    if not content.strip():
        return None

    members = MemberService(db)
    member = members.get_by_phone(phone)
    conversation = members.get_conversation_state(member.phone if member else phone)
    intent_result = None
    if conversation and conversation.current_flow:
        # Menu choices and short answers belong to the active conversation.
        requires_escalation = ai_engine.escalation_reason(content)
    else:
        intent_result = await ai_engine.classify_intent(content, is_new_user=member is None)
        requires_escalation = intent_result.get("escalation_reason")

    if requires_escalation:
        members.mark_for_escalation(phone, requires_escalation)
        if settings.manager_phone:
            try:
                await whatsapp_service.send_text(
                    settings.manager_phone,
                    f"GymBuddy support request\nMember: {phone}\nReason: {requires_escalation}",
                )
                return "I've shared your request with the gym team. They can follow up with you directly."
            except Exception as exc:
                logger.warning("Manager notification failed: {}", type(exc).__name__)
        return ai_engine.get_escalation_response()

    return await MessageHandler(db).handle(message, intent_result)


async def _send_response(phone: str, response) -> None:
    if isinstance(response, str):
        await whatsapp_service.send_text(phone, response)
    elif response and response["type"] == "buttons":
        await whatsapp_service.send_buttons(
            to=phone, body=response["body"], buttons=response["buttons"],
            header=response.get("header"), footer=response.get("footer"),
        )
    elif response and response["type"] == "list":
        await whatsapp_service.send_list(
            to=phone, body=response["body"], button_text=response["button_text"],
            sections=response["sections"], header=response.get("header"), footer=response.get("footer"),
        )
    elif response and response["type"] == "text":
        await whatsapp_service.send_text(phone, response["text"])


@router.post("/test/send", dependencies=[Depends(require_admin)])
async def test_send_message(phone: str, message: str):
    """Send a live provider test only from an explicitly configured operator setup."""
    if settings.app_env != "development" or not settings.admin_api_key:
        raise HTTPException(status_code=403, detail="Requires a development operator key")
    if not settings.whatsapp_access_token or not settings.whatsapp_phone_number_id:
        raise HTTPException(status_code=503, detail="WhatsApp sending is not configured")
    try:
        result = await whatsapp_service.send_text(phone, message)
    except Exception as exc:
        logger.warning("WhatsApp test delivery failed: {}", type(exc).__name__)
        raise HTTPException(status_code=502, detail="WhatsApp delivery failed") from None
    return {"success": True, "result": result}


@router.get("/health")
async def webhook_health():
    return {
        "webhook_status": "active" if settings.whatsapp_app_secret and settings.whatsapp_verify_token else "not_configured",
        "verify_token_set": bool(settings.whatsapp_verify_token),
        "whatsapp_configured": bool(settings.whatsapp_access_token and settings.whatsapp_phone_number_id),
        "ai_configured": ai_engine.available,
    }
