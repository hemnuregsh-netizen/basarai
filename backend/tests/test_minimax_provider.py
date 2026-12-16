import base64
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image

from app.core.auth import User
from app.models.generation import GenerateRequest, LogoModeEnum, PlatformPresetEnum, ProviderEnum
from app.models.provider_key import AddKeyRequest
from app.routers.generations import generate_image, list_generation_history
from app.services.provider_validation import validate_minimax_key, validate_provider_key
from app.services.providers.base import ProviderError
from app.services.providers.minimax_image import (
    MINIMAX_IMAGES_URL,
    MINIMAX_MAX_PROMPT_CHARS,
    minimax_generate,
)


def _sample_png_bytes() -> bytes:
    img = Image.new("RGB", (64, 64), color=(12, 34, 56))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _mock_async_client(response: httpx.Response | None = None, side_effect: Exception | None = None):
    mock_client = AsyncMock()
    if side_effect is not None:
        mock_client.post.side_effect = side_effect
        mock_client.get.side_effect = side_effect
    else:
        mock_client.post.return_value = response
        mock_client.get.return_value = response

    mock_cm = AsyncMock()
    mock_cm.__aenter__.return_value = mock_client
    mock_cm.__aexit__.return_value = None
    return mock_cm, mock_client


def test_models_accept_minimax_provider():
    key_req = AddKeyRequest(provider="minimax", key="mm-secret-key-1234", label="Prod")
    assert key_req.provider == "minimax"

    gen_req = GenerateRequest(
        prompt="A bright studio product photo",
        provider=ProviderEnum.minimax,
        platform_preset=PlatformPresetEnum.instagram_post,
        logo_mode=LogoModeEnum.none,
    )
    assert gen_req.provider is ProviderEnum.minimax


@pytest.mark.asyncio
async def test_minimax_generate_success():
    png = _sample_png_bytes()
    b64 = base64.b64encode(png).decode()
    resp = httpx.Response(
        200,
        request=httpx.Request("POST", MINIMAX_IMAGES_URL),
        json={
            "id": "mm-req-123",
            "data": {"image_base64": [b64]},
            "base_resp": {"status_code": 0, "status_msg": "success"},
        },
    )
    mock_cm, mock_client = _mock_async_client(response=resp)

    with patch("app.services.providers.minimax_image.httpx.AsyncClient", return_value=mock_cm):
        result = await minimax_generate(
            api_key="test-key",
            prompt="A minimal coffee cup",
            aspect_ratio="1:1",
            model="image-01",
        )

    assert result.image_bytes == png
    assert result.request_id == "mm-req-123"
    _, kwargs = mock_client.post.call_args
    assert kwargs["headers"]["Authorization"] == "Bearer test-key"
    assert kwargs["json"] == {
        "model": "image-01",
        "prompt": "A minimal coffee cup",
        "aspect_ratio": "1:1",
        "response_format": "base64",
        "n": 1,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "expected_code"),
    [
        (1004, "INVALID_KEY"),
        (2049, "INVALID_KEY"),
        (1002, "RATE_LIMITED"),
        (2056, "RATE_LIMITED"),
        (1026, "CONTENT_POLICY"),
        (1027, "CONTENT_POLICY"),
        (1000, "PROVIDER_SERVER_ERROR"),
        (1001, "PROVIDER_SERVER_ERROR"),
        (1024, "PROVIDER_SERVER_ERROR"),
        (1033, "PROVIDER_SERVER_ERROR"),
        (2013, "PROVIDER_CLIENT_ERROR"),
    ],
)
async def test_minimax_generate_maps_base_resp_error_codes(status_code: int, expected_code: str):
    resp = httpx.Response(
        200,
        request=httpx.Request("POST", MINIMAX_IMAGES_URL),
        json={"base_resp": {"status_code": status_code, "status_msg": "error"}},
    )
    mock_cm, _ = _mock_async_client(response=resp)

    with patch("app.services.providers.minimax_image.httpx.AsyncClient", return_value=mock_cm):
        with pytest.raises(ProviderError) as exc:
            await minimax_generate(
                api_key="test-key",
                prompt="A minimal coffee cup",
                aspect_ratio="1:1",
                model="image-01",
            )
    assert exc.value.code == expected_code


@pytest.mark.asyncio
async def test_minimax_generate_insufficient_balance_has_actionable_message():
    resp = httpx.Response(
        200,
        request=httpx.Request("POST", MINIMAX_IMAGES_URL),
        json={"base_resp": {"status_code": 1008, "status_msg": "insufficient balance"}},
    )
    mock_cm, _ = _mock_async_client(response=resp)

    with patch("app.services.providers.minimax_image.httpx.AsyncClient", return_value=mock_cm):
        with pytest.raises(ProviderError) as exc:
            await minimax_generate(
                api_key="test-key",
                prompt="A minimal coffee cup",
                aspect_ratio="1:1",
                model="image-01",
            )
    assert exc.value.code == "PROVIDER_CLIENT_ERROR"
    assert "insufficient balance" in exc.value.user_message.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"base_resp": {"status_code": 0}, "data": {}},
        {"base_resp": {"status_code": 0}, "data": {"image_base64": []}},
        {"base_resp": {"status_code": 0}, "data": {"image_base64": ["   "]}},
        {"base_resp": {"status_code": 0}, "data": {"image_base64": [123]}},
        {"base_resp": {"status_code": 0}, "data": {"image_base64": ["not!valid!base64!"]}},
        {"base_resp": {"status_code": 0}, "data": {"image_base64": [base64.b64encode(b"not-an-image").decode()]}},
    ],
)
async def test_minimax_generate_malformed_or_empty_image_raises_empty_response(payload: dict):
    resp = httpx.Response(
        200,
        request=httpx.Request("POST", MINIMAX_IMAGES_URL),
        json=payload,
    )
    mock_cm, _ = _mock_async_client(response=resp)

    with patch("app.services.providers.minimax_image.httpx.AsyncClient", return_value=mock_cm):
        with pytest.raises(ProviderError) as exc:
            await minimax_generate(
                api_key="test-key",
                prompt="A minimal coffee cup",
                aspect_ratio="1:1",
                model="image-01",
            )
    assert exc.value.code == "EMPTY_RESPONSE"


@pytest.mark.asyncio
async def test_minimax_generate_invalid_json_raises_provider_server_error():
    resp = httpx.Response(
        200,
        request=httpx.Request("POST", MINIMAX_IMAGES_URL),
        content=b"not-json",
    )
    mock_cm, _ = _mock_async_client(response=resp)

    with patch("app.services.providers.minimax_image.httpx.AsyncClient", return_value=mock_cm):
        with pytest.raises(ProviderError) as exc:
            await minimax_generate(
                api_key="test-key",
                prompt="A minimal coffee cup",
                aspect_ratio="1:1",
                model="image-01",
            )
    assert exc.value.code == "PROVIDER_SERVER_ERROR"


@pytest.mark.asyncio
async def test_minimax_generate_http_error_raises_http_status_error():
    resp = httpx.Response(
        401,
        request=httpx.Request("POST", MINIMAX_IMAGES_URL),
        json={"error": {"message": "Unauthorized"}},
    )
    mock_cm, _ = _mock_async_client(response=resp)

    with patch("app.services.providers.minimax_image.httpx.AsyncClient", return_value=mock_cm):
        with pytest.raises(httpx.HTTPStatusError):
            await minimax_generate(
                api_key="bad-key",
                prompt="A minimal coffee cup",
                aspect_ratio="1:1",
                model="image-01",
            )


@pytest.mark.asyncio
async def test_validate_minimax_key_valid():
    resp = httpx.Response(
        200,
        request=httpx.Request("GET", "https://api.minimax.io/v1/models"),
        json={"data": [{"id": "image-01"}]},
    )
    mock_cm, _ = _mock_async_client(response=resp)

    with patch("app.services.provider_validation.httpx.AsyncClient", return_value=mock_cm):
        is_valid, err = await validate_provider_key("minimax", "valid-key")
    assert is_valid is True
    assert err is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [1004, 2049])
async def test_validate_minimax_key_auth_error_in_base_resp(status_code: int):
    resp = httpx.Response(
        200,
        request=httpx.Request("GET", "https://api.minimax.io/v1/models"),
        json={"base_resp": {"status_code": status_code, "status_msg": "invalid api key"}},
    )
    mock_cm, _ = _mock_async_client(response=resp)

    with patch("app.services.provider_validation.httpx.AsyncClient", return_value=mock_cm):
        is_valid, err = await validate_minimax_key("bad-key")
    assert is_valid is False
    assert err == "invalid api key"


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [1002, 1024, 1008])
async def test_validate_minimax_key_transient_base_resp_returns_none(status_code: int):
    resp = httpx.Response(
        200,
        request=httpx.Request("GET", "https://api.minimax.io/v1/models"),
        json={"base_resp": {"status_code": status_code, "status_msg": "temporary error"}},
    )
    mock_cm, _ = _mock_async_client(response=resp)

    with patch("app.services.provider_validation.httpx.AsyncClient", return_value=mock_cm):
        is_valid, err = await validate_minimax_key("valid-key")
    assert is_valid is None
    assert err == "temporary error"


@pytest.mark.asyncio
async def test_validate_minimax_key_http_401_and_500_and_timeout():
    resp_401 = httpx.Response(
        401,
        request=httpx.Request("GET", "https://api.minimax.io/v1/models"),
        json={"error": {"message": "Unauthorized"}},
    )
    mock_cm, _ = _mock_async_client(response=resp_401)
    with patch("app.services.provider_validation.httpx.AsyncClient", return_value=mock_cm):
        assert await validate_minimax_key("bad-key") == (False, "Unauthorized")

    resp_500 = httpx.Response(
        500,
        request=httpx.Request("GET", "https://api.minimax.io/v1/models"),
        text="Internal Server Error",
    )
    mock_cm, _ = _mock_async_client(response=resp_500)
    with patch("app.services.provider_validation.httpx.AsyncClient", return_value=mock_cm):
        is_valid, err = await validate_minimax_key("key")
        assert is_valid is None
        assert "500" in (err or "")

    mock_cm, _ = _mock_async_client(side_effect=httpx.ReadTimeout("timed out"))
    with patch("app.services.provider_validation.httpx.AsyncClient", return_value=mock_cm):
        assert await validate_minimax_key("key") == (None, "Provider API timed out")


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [404, 408, 429])
async def test_validate_minimax_key_inconclusive_http_status_returns_none(status_code: int):
    resp = httpx.Response(
        status_code,
        request=httpx.Request("GET", "https://api.minimax.io/v1/models"),
        text="temporary or missing endpoint",
    )
    mock_cm, _ = _mock_async_client(response=resp)
    with patch("app.services.provider_validation.httpx.AsyncClient", return_value=mock_cm):
        is_valid, err = await validate_minimax_key("key")
    assert is_valid is None
    assert str(status_code) in (err or "")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content",
    [
        b"<html>proxy error</html>",
        b"[]",
        b'{"unexpected": true}',
    ],
)
async def test_validate_minimax_key_malformed_http_200_returns_none(content: bytes):
    resp = httpx.Response(
        200,
        request=httpx.Request("GET", "https://api.minimax.io/v1/models"),
        content=content,
    )
    mock_cm, _ = _mock_async_client(response=resp)
    with patch("app.services.provider_validation.httpx.AsyncClient", return_value=mock_cm):
        is_valid, err = await validate_minimax_key("key")
    assert is_valid is None
    assert err is not None


@pytest.mark.asyncio
async def test_generate_route_rejects_minimax_prompt_exceeding_1500_chars():
    brand_id = uuid4()
    user = User(id="user_123", email="test@example.com")
    long_prompt = "a" * (MINIMAX_MAX_PROMPT_CHARS + 10)
    req = GenerateRequest(
        prompt=long_prompt,
        provider=ProviderEnum.minimax,
        platform_preset=PlatformPresetEnum.instagram_post,
        logo_mode=LogoModeEnum.none,
    )

    with (
        patch("app.routers.generations._get_brand_or_404", return_value={"id": str(brand_id), "name": "Acme", "logo_path": None}),
        patch("app.routers.generations._get_active_key_or_400", return_value={"id": "k1", "vault_secret_id": "v1"}),
        patch("app.routers.generations._get_brand_kit_context", return_value=None),
        patch("app.routers.generations.get_service_client") as mock_db,
    ):
        with pytest.raises(HTTPException) as exc:
            await generate_image(brand_id=brand_id, body=req, current_user=user)

    assert exc.value.status_code == 400
    assert exc.value.detail["error"]["code"] == "PROMPT_TOO_LONG"
    mock_db.assert_not_called()


@pytest.mark.asyncio
async def test_history_route_accepts_minimax_provider_filter():
    brand_id = uuid4()
    user = User(id="user_123", email="test@example.com")

    mock_query = MagicMock()
    mock_query.select.return_value = mock_query
    mock_query.eq.return_value = mock_query
    mock_query.in_.return_value = mock_query
    mock_query.order.return_value = mock_query
    mock_query.limit.return_value = mock_query
    mock_query.execute.return_value = MagicMock(data=[])

    mock_client = MagicMock()
    mock_client.table.return_value = mock_query

    with (
        patch("app.routers.generations._get_brand_or_404", return_value={"id": str(brand_id), "name": "Acme"}),
        patch("app.routers.generations.get_service_client", return_value=mock_client),
    ):
        page = await list_generation_history(
            brand_id=brand_id,
            current_user=user,
            provider="minimax",
            status=None,
            cursor=None,
        )

    assert page.items == []
    mock_query.eq.assert_any_call("provider", "minimax")
