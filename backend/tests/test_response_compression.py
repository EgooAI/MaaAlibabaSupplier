from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from backend.app.api.main import create_app
from backend.tests.auth_client import authenticate

LARGE_BODY = "xy" * 1234


def test_gzip_respects_eight_kib_threshold() -> None:
    app = create_app()

    async def large(_: Request) -> PlainTextResponse:
        return PlainTextResponse(LARGE_BODY)

    async def small(_: Request) -> PlainTextResponse:
        return PlainTextResponse("xy")

    # Exercise the assembled app so middleware order is part of the check.
    app.router.routes.insert(0, Route("/api/gzip-large", large))
    app.router.routes.insert(0, Route("/api/gzip-small", small))
    with TestClient(app) as client:
        authenticate(client)
        large_response = client.get("/api/gzip-large", headers={"Accept-Encoding": "gzip"})
        assert large_response.headers.get("content-encoding") == "gzip"
        assert large_response.text == LARGE_BODY
        small_response = client.get("/api/gzip-small", headers={"Accept-Encoding": "gzip"})
        assert "content-encoding" not in small_response.headers
