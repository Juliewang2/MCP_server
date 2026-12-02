"""Génère un jeton JWT de démonstration.

Exemple :
    python scripts/make_token.py --tenant cabinet-dupont --scopes "calendar:read calendar:write"
"""

import argparse
import os
import time

import jwt

parser = argparse.ArgumentParser()
parser.add_argument("--tenant", required=True)
parser.add_argument("--sub", default="user-1")
parser.add_argument("--scopes", default="calendar:read calendar:write calendar:delete")
parser.add_argument("--ttl", type=int, default=3600, help="durée de validité en secondes")
args = parser.parse_args()

now = int(time.time())
token = jwt.encode(
    {
        "sub": args.sub,
        "tenant_id": args.tenant,
        "scope": args.scopes,
        "iss": os.environ.get("JWT_ISSUER", "https://auth.example.com"),
        "aud": os.environ.get("PUBLIC_URL", "http://localhost:8000/mcp"),
        "iat": now,
        "exp": now + args.ttl,
    },
    os.environ["JWT_SECRET"],
    algorithm="HS256",
)
print(token)
