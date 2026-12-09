"""Access guard for operator-facing HTTP APIs."""
import hmac

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings

bearer = HTTPBearer(auto_error=False)
local_hosts = {"localhost", "127.0.0.1", "::1"}


def require_admin(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> None:
    key = settings.admin_api_key
    if not key:
        if settings.app_env == "test":
            return
        if (
            settings.app_env == "development"
            and request.client
            and request.client.host in local_hosts
            and request.url.hostname in local_hosts
            and not any(header in request.headers for header in ("forwarded", "x-forwarded-host", "x-forwarded-for"))
        ):
            return
        raise HTTPException(status_code=503, detail="Operator API access is not configured")
    if not credentials or not hmac.compare_digest(credentials.credentials.encode(), key.encode()):
        raise HTTPException(status_code=401, detail="Operator credentials required", headers={"WWW-Authenticate": "Bearer"})
