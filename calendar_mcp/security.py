"""Sécurité : validation JWT, scopes par outil, limitation de débit, audit."""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict, deque

import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken

from .service import CalendarError

audit_logger = logging.getLogger("calendar_mcp.audit")

# Scopes : lecture seule, écriture, et suppression (action sensible) séparés.
SCOPE_READ = "calendar:read"
SCOPE_WRITE = "calendar:write"
SCOPE_DELETE = "calendar:delete"


class JWTTokenVerifier:
    """Vérifie les jetons Bearer (implémente le protocole TokenVerifier du SDK MCP).

    Contrôles : signature, algorithme imposé, expiration, émetteur, audience,
    et présence des claims obligatoires (sub, tenant_id, scope).
    """

    def __init__(self, secret: str, issuer: str, audience: str, algorithm: str = "HS256") -> None:
        self.secret = secret
        self.issuer = issuer
        self.audience = audience
        self.algorithm = algorithm

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = jwt.decode(
                token,
                self.secret,
                algorithms=[self.algorithm],  # jamais "none", jamais l'algo choisi par le client
                issuer=self.issuer,
                audience=self.audience,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            audit_logger.warning(json.dumps({"event": "auth_rejected", "reason": type(exc).__name__}))
            return None
        tenant_id = claims.get("tenant_id")
        if not isinstance(tenant_id, str) or not tenant_id:
            audit_logger.warning(json.dumps({"event": "auth_rejected", "reason": "missing_tenant_id"}))
            return None
        return AccessToken(
            token=token,
            client_id=claims.get("client_id", claims["sub"]),
            scopes=str(claims.get("scope", "")).split(),
            expires_at=claims["exp"],
            resource=self.audience,
            subject=claims["sub"],
            claims={"tenant_id": tenant_id, "iss": claims["iss"]},
        )


class RateLimiter:
    """Fenêtre glissante par (tenant, utilisateur) : bloque les actions en masse non voulues."""

    def __init__(self, max_calls: int, window_seconds: float) -> None:
        self.max_calls = max_calls
        self.window = window_seconds
        self._calls: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        calls = self._calls[key]
        while calls and now - calls[0] > self.window:
            calls.popleft()
        if len(calls) >= self.max_calls:
            raise CalendarError(
                "RATE_LIMITED",
                f"Trop d'actions d'écriture ({self.max_calls} max. en {int(self.window)} s).",
                "Arrête-toi et demande à l'utilisateur de confirmer avant de continuer.",
            )
        calls.append(now)


def current_identity(required_scope: str) -> tuple[str, str]:
    """Retourne (tenant_id, subject) du jeton courant après contrôle du scope.

    Le tenant vient TOUJOURS du jeton signé, jamais d'un argument de l'outil :
    un LLM manipulé par prompt injection ne peut donc pas changer de tenant.
    """
    token = get_access_token()
    if token is None or not token.claims:
        raise CalendarError("UNAUTHENTICATED", "Aucun jeton valide n'accompagne la requête.")
    if required_scope not in token.scopes:
        raise CalendarError(
            "FORBIDDEN",
            f"Le jeton n'a pas le scope '{required_scope}' requis par cet outil.",
            "Explique à l'utilisateur que son compte n'a pas ce droit.",
        )
    return token.claims["tenant_id"], token.subject or token.client_id


def audit(tool: str, tenant_id: str, subject: str, outcome: str, **details) -> None:
    audit_logger.info(json.dumps(
        {"event": "tool_call", "tool": tool, "tenant": tenant_id, "sub": subject, "outcome": outcome, **details},
        ensure_ascii=False,
    ))
