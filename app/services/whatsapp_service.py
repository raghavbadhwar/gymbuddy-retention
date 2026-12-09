"""
WhatsApp Service - Handle all WhatsApp Business API interactions
"""
import httpx
import logging
from typing import Optional, List, Dict, Any

from app.config import settings

logger = logging.getLogger(__name__)


class WhatsAppService:
    """
    Service for sending and receiving WhatsApp messages
    via Meta Cloud API.
    """
    
    def __init__(self):
        self.api_url = settings.whatsapp_api_url
        self.phone_number_id = settings.whatsapp_phone_number_id
        self.access_token = settings.whatsapp_access_token
        self.headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json"
        }
    
    @property
    def messages_url(self) -> str:
        return f"{self.api_url}/{self.phone_number_id}/messages"
    
    async def send_text(self, to: str, text: str) -> dict:
        """
        Send a simple text message.
        
        Args:
            to: Recipient phone number (with country code, no +)
            text: Message text
        
        Returns:
            API response
        """
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"body": text}
        }
        return await self._send(payload)
    
    async def send_buttons(
        self,
        to: str,
        body: str,
        buttons: List[Dict[str, str]],
        header: Optional[str] = None,
        footer: Optional[str] = None
    ) -> dict:
        """
        Send an interactive message with buttons.
        Max 3 buttons.
        
        Args:
            to: Recipient phone number
            body: Message body text
            buttons: List of {"id": "btn_id", "title": "Button Text"}
            header: Optional header text
            footer: Optional footer text
        
        Returns:
            API response
        """
        interactive = {
            "type": "button",
            "body": {"text": body},
            "action": {
                "buttons": [
                    {
                        "type": "reply",
                        "reply": {"id": btn["id"], "title": btn["title"][:20]}  # Max 20 chars
                    }
                    for btn in buttons[:3]  # Max 3 buttons
                ]
            }
        }
        
        if header:
            interactive["header"] = {"type": "text", "text": header}
        if footer:
            interactive["footer"] = {"text": footer}
        
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "interactive",
            "interactive": interactive
        }
        return await self._send(payload)
    
    async def send_list(
        self,
        to: str,
        body: str,
        button_text: str,
        sections: List[Dict],
        header: Optional[str] = None,
        footer: Optional[str] = None
    ) -> dict:
        """
        Send an interactive list message.
        
        Args:
            to: Recipient phone number
            body: Message body text
            button_text: Text on the list button
            sections: List of sections with rows
                [
                    {
                        "title": "Section 1",
                        "rows": [
                            {"id": "row_1", "title": "Row 1", "description": "..."}
                        ]
                    }
                ]
            header: Optional header
            footer: Optional footer
        
        Returns:
            API response
        """
        interactive = {
            "type": "list",
            "body": {"text": body},
            "action": {
                "button": button_text[:20],
                "sections": sections
            }
        }
        
        if header:
            interactive["header"] = {"type": "text", "text": header}
        if footer:
            interactive["footer"] = {"text": footer}
        
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "interactive",
            "interactive": interactive
        }
        return await self._send(payload)
    
    async def send_template(
        self,
        to: str,
        template_name: str,
        language_code: str = "en",
        components: Optional[List[Dict]] = None
    ) -> dict:
        """
        Send a pre-approved template message.
        
        Args:
            to: Recipient phone number
            template_name: Name of approved template
            language_code: Language code (default: en)
            components: Template components (header, body, button params)
        
        Returns:
            API response
        """
        template = {
            "name": template_name,
            "language": {"code": language_code}
        }
        
        if components:
            template["components"] = components
        
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "template",
            "template": template
        }
        return await self._send(payload)
    
    async def send_image(
        self,
        to: str,
        image_url: str,
        caption: Optional[str] = None
    ) -> dict:
        """
        Send an image message.
        
        Args:
            to: Recipient phone number
            image_url: Public URL of the image
            caption: Optional caption text
        
        Returns:
            API response
        """
        image = {"link": image_url}
        if caption:
            image["caption"] = caption
        
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "image",
            "image": image
        }
        return await self._send(payload)
    
    async def send_video(
        self,
        to: str,
        video_url: str,
        caption: Optional[str] = None
    ) -> dict:
        """
        Send a video message (for tutorials).
        
        Args:
            to: Recipient phone number
            video_url: Public URL of the video (max 16MB)
            caption: Optional caption text
        
        Returns:
            API response
        """
        video = {"link": video_url}
        if caption:
            video["caption"] = caption
        
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "video",
            "video": video
        }
        return await self._send(payload)
    
    async def mark_as_read(self, message_id: str) -> dict:
        """
        Mark a message as read (shows blue ticks).
        
        Args:
            message_id: WhatsApp message ID
        """
        payload = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id
        }
        return await self._send(payload)
    
    async def _send(self, payload: dict) -> dict:
        """
        Internal method to send API request.
        """
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    self.messages_url,
                    json=payload,
                    headers=self.headers,
                    timeout=30.0
                )
                response.raise_for_status()
                result = response.json()
                logger.debug("WhatsApp accepted an outbound request")
                return result
        except httpx.HTTPStatusError as e:
            logger.warning("WhatsApp API returned HTTP {}", e.response.status_code)
            raise
        except Exception as e:
            logger.warning("WhatsApp delivery failed: {}", type(e).__name__)
            raise
    
    def parse_webhook_messages(self, data: dict):
        """Yield each inbound message in a Meta delivery, ignoring status-only changes."""
        if data.get("object") != "whatsapp_business_account":
            return
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                if change.get("field") != "messages":
                    continue
                value = change.get("value", {})
                phone_number_id = value.get("metadata", {}).get("phone_number_id")
                if settings.whatsapp_phone_number_id and phone_number_id != settings.whatsapp_phone_number_id:
                    continue
                names = {
                    contact.get("wa_id"): contact.get("profile", {}).get("name")
                    for contact in value.get("contacts", [])
                }
                for message in value.get("messages", []):
                    sender = message.get("from")
                    message_id = message.get("id")
                    kind = message.get("type")
                    if not isinstance(sender, str) or not sender.isascii() or not sender.isdecimal():
                        continue
                    if not 7 <= len(sender) <= 15 or not isinstance(message_id, str) or not 1 <= len(message_id) <= 255:
                        continue
                    if not isinstance(kind, str):
                        continue

                    content = ""
                    if kind == "text":
                        content = message.get("text", {}).get("body", "")
                    elif kind == "interactive":
                        interactive = message.get("interactive", {})
                        reply_type = interactive.get("type")
                        if reply_type in {"button_reply", "list_reply"}:
                            content = interactive.get(reply_type, {}).get("id", "")
                    elif kind == "button":
                        content = message.get("button", {}).get("payload", "")
                    yield {
                        "from": sender,
                        "name": names.get(sender) or "Unknown",
                        "message_id": message_id,
                        "type": kind,
                        "content": content if isinstance(content, str) else "",
                    }

    def parse_webhook_message(self, data: dict):
        """Return the first inbound message for existing callers."""
        return next(self.parse_webhook_messages(data), None)


whatsapp_service = WhatsAppService()
