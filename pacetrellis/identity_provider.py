"""Identity Platform transport. No credentials are acquired during import."""

from __future__ import annotations

import atexit
import json
import re
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import google.auth
import requests
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession

from pacetrellis.config import settings
from pacetrellis.membership import MembershipUnavailableError

_API = "https://identitytoolkit.googleapis.com/v1"
_REFRESH = "https://securetoken.googleapis.com/v1/token"
BINDING = "app_membership_id"


@dataclass(frozen=True, repr=False)
class Tokens:
    id_token: str
    refresh_token: str
    expires_in: int


def _response(response, *, login: bool = False) -> dict[str, Any]:
    if login and response.status_code in {400, 401, 403}:
        raise ValueError("sign-in rejected")
    if response.status_code == 200:
        try:
            data = response.json()
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    raise MembershipUnavailableError("identity provider unavailable")


class IdentityPlatform:
    """Exchange credentials separately from account lookup and claim writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: AuthorizedSession | None = None

    def _get_session(self) -> AuthorizedSession:
        with self._lock:
            if self._session is None:
                credentials, _ = google.auth.default(
                    scopes=["https://www.googleapis.com/auth/cloud-platform"]
                )
                session = AuthorizedSession(credentials)
                atexit.register(session.close)
                self._session = session
            return self._session

    def _exchange(self, url: str, **payload: Any) -> Tokens:
        if not settings.identity_platform_web_api_key:
            raise MembershipUnavailableError("sign-in unavailable")
        try:
            response = requests.post(
                url, headers={"X-Goog-Api-Key": settings.identity_platform_web_api_key},
                allow_redirects=False, timeout=(3, 8), **payload,
            )
        except requests.RequestException:
            raise MembershipUnavailableError("sign-in unavailable") from None
        data = _response(response, login=True)
        try:
            if url == _REFRESH:
                result = Tokens(data["id_token"], data["refresh_token"], int(data["expires_in"]))
            else:
                result = Tokens(data["idToken"], data["refreshToken"], int(data["expiresIn"]))
            if 0 < result.expires_in <= 86400 and all(
                isinstance(item, str) and 0 < len(item) <= 8192
                for item in (result.id_token, result.refresh_token)
            ):
                return result
        except (KeyError, ValueError, TypeError, OverflowError):
            pass
        raise MembershipUnavailableError("invalid sign-in response")

    def sign_in(self, email: str, password: str) -> Tokens:
        data: dict[str, Any] = {"email": email, "password": password, "returnSecureToken": True}
        if settings.identity_platform_tenant_id:
            data["tenantId"] = settings.identity_platform_tenant_id
        return self._exchange(f"{_API}/accounts:signInWithPassword", json=data)

    def refresh(self, token: str) -> Tokens:
        payload = {"grant_type": "refresh_token", "refresh_token": token}
        return self._exchange(_REFRESH, data=payload)

    def _admin(self, action: str, **payload: Any) -> dict[str, Any]:
        path = f"{_API}/projects/{quote(settings.identity_platform_project_id, safe='')}"
        if settings.identity_platform_tenant_id:
            path += "/tenants/" + quote(settings.identity_platform_tenant_id, safe="")
        try:
            session = self._get_session()
            return _response(session.post(
                f"{path}/accounts:{action}", json=payload, timeout=(3, 8),
                allow_redirects=False,
            ))
        except (GoogleAuthError, requests.RequestException):
            raise MembershipUnavailableError("account unavailable") from None

    def account(self, uid: str, authenticated_at: int) -> dict[str, Any]:
        users = self._admin("lookup", localId=[uid]).get("users")
        if not isinstance(users, list) or len(users) != 1 or not isinstance(users[0], dict):
            raise ValueError("account unavailable")
        user = users[0]
        valid_since = str(user.get("validSince", ""))
        if (
            user.get("localId") != uid or user.get("disabled", False) is not False
            or user.get("tenantId", "") != settings.identity_platform_tenant_id
            or not re.fullmatch("[0-9]+", valid_since)
            or authenticated_at < int(valid_since)
        ):
            raise ValueError("account disabled or revoked")
        claims = json.loads(user.get("customAttributes", "{}"))
        if not isinstance(claims, dict):
            raise ValueError("invalid account claims")
        return claims

    def set_claims(self, uid: str, claims: dict[str, Any]) -> None:
        if (settings.auth_mode != "identity_platform" or settings.app_mode != "full"
                or not settings.identity_platform_web_api_key):
            raise MembershipUnavailableError("claim updates unavailable")
        encoded = json.dumps(claims, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8")) > 1000:
            raise ValueError("provider claims too large")
        self._admin("update", localId=uid, customAttributes=encoded)


provider = IdentityPlatform()
