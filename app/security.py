"""
Protection contre les requêtes venues d'autres sites.

L'application n'a pas de mot de passe : elle doit rester sur un réseau privé.
Mais le navigateur d'un appareil de ce réseau peut être amené à la contacter par
un autre site, on refuse donc les écritures qu'il déclencherait (CSRF).
"""
from starlette.requests import Request
from starlette.responses import PlainTextResponse

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class CrossSiteMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            request = Request(scope)
            if (request.method not in SAFE_METHODS
                    and request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}):
                response = PlainTextResponse("Requête inter-sites refusée", status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
