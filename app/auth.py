"""
Authentification HTTP Basic pour toute l'application (pages, API et /docs).

L'application est mono-utilisateur : un seul couple identifiant/mot de passe,
lu dans l'environnement. À utiliser derrière HTTPS (Traefik s'en charge).
"""
import base64
import binascii
import secrets

from starlette.requests import Request
from starlette.responses import PlainTextResponse

# Seule route accessible sans identifiants (sonde de disponibilité)
PUBLIC_PATHS = {"/api/health"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class BasicAuthMiddleware:
    def __init__(self, app, username: str, password: str):
        if not username or not password:
            raise ValueError("AUTH_USERNAME et AUTH_PASSWORD doivent être définis tous les deux.")
        self.app = app
        self._expected = f"{username}:{password}".encode()

    def _is_authorized(self, header: str) -> bool:
        scheme, _, encoded = header.partition(" ")
        if scheme.lower() != "basic":
            return False
        try:
            received = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            return False
        # Comparaison à temps constant, pour ne rien révéler par la durée de réponse
        return secrets.compare_digest(received, self._expected)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        if not self._is_authorized(request.headers.get("authorization", "")):
            response = PlainTextResponse(
                "Authentification requise",
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Planning App", charset="UTF-8"'},
            )
        # Le navigateur renvoie les identifiants tout seul : on refuse les
        # écritures déclenchées depuis un autre site (CSRF).
        elif (request.method not in SAFE_METHODS
              and request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}):
            response = PlainTextResponse("Requête inter-sites refusée", status_code=403)
        else:
            await self.app(scope, receive, send)
            return

        await response(scope, receive, send)
