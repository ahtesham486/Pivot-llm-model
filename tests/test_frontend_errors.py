import pytest
from starlette.requests import Request

from app import main


@pytest.mark.parametrize("trusted", [True, False])
async def test_unexpected_failure_is_readable_only_by_the_trusted_frontend(monkeypatch, trusted):
    monkeypatch.setattr(
        main,
        "s",
        main.s.model_copy(
            update={
                "frontend_url": "http://localhost:5000,https://pivot-9f562.web.app",
            }
        ),
    )
    origin = "http://localhost:5000" if trusted else "https://untrusted.example"
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/test",
            "headers": [(b"origin", origin.encode())],
        }
    )
    response = await main.unexpected_error(request, RuntimeError("private exception detail"))
    assert response.status_code == 500
    assert b"private exception detail" not in response.body
    assert response.headers.get("access-control-allow-origin") == (
        "http://localhost:5000" if trusted else None
    )
