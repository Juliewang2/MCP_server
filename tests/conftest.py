import socket
import threading
import time
from datetime import datetime, timedelta

import jwt
import pytest
import uvicorn

from calendar_mcp.security import JWTTokenVerifier
from calendar_mcp.server import create_server
from calendar_mcp.service import CalendarService

SECRET = "test-secret-with-at-least-32-characters!!"
ISSUER = "https://auth.test"


def next_monday(hour: int = 10, minute: int = 0) -> datetime:
    today = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    return today + timedelta(days=7 - today.weekday())


@pytest.fixture
def service():
    return CalendarService(":memory:")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def live_server():
    """Lance le vrai serveur MCP en Streamable HTTP sur un port libre."""
    port = _free_port()
    url = f"http://127.0.0.1:{port}/mcp"
    verifier = JWTTokenVerifier(SECRET, ISSUER, audience=url)
    app = create_server(CalendarService(":memory:"), verifier, url, write_rate_limit=5).streamable_http_app()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield url
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="session")
def make_token(live_server):
    def _make(tenant="tenant-a", scopes="calendar:read calendar:write calendar:delete", sub="user-1",
              exp_delta=3600, secret=SECRET, aud=None, **extra):
        now = int(time.time())
        claims = {"sub": sub, "tenant_id": tenant, "scope": scopes, "iss": ISSUER,
                  "aud": aud or live_server, "iat": now, "exp": now + exp_delta, **extra}
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(claims, secret, algorithm="HS256")

    return _make
