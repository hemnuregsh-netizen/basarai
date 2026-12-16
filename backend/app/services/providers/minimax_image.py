import base64
from binascii import Error as BinasciiError
from io import BytesIO
import logging

import httpx
from PIL import Image, UnidentifiedImageError

from app.services.error_mapping import ERROR_USER_MESSAGES
from app.services.providers.base import ProviderError, ProviderResult

logger = logging.getLogger(__name__)

MINIMAX_IMAGES_URL = "https://api.minimax.io/v1/image_generation"
MINIMAX_MAX_PROMPT_CHARS = 1500

_AUTH_ERROR_CODES = {1004, 2049}
_RATE_LIMIT_ERROR_CODES = {1002, 2056}
_CONTENT_POLICY_ERROR_CODES = {1026, 1027}
_SERVER_ERROR_CODES = {1000, 1001, 1024, 1033}
_INSUFFICIENT_BALANCE_CODE = 1008


def _raise_for_base_resp(base_resp: object) -> None:
    if not isinstance(base_resp, dict):
        return
    status_code = base_resp.get("status_code")
    if status_code in (None, 0):
        return

    status_msg = base_resp.get("status_msg") or ""
    logger.error(
        "minimax_generate api error: status_code=%s status_msg=%s",
        status_code,
        str(status_msg)[:500],
    )

    if status_code in _AUTH_ERROR_CODES:
        raise ProviderError("INVALID_KEY", ERROR_USER_MESSAGES["INVALID_KEY"])
    if status_code in _RATE_LIMIT_ERROR_CODES:
        raise ProviderError("RATE_LIMITED", ERROR_USER_MESSAGES["RATE_LIMITED"])
    if status_code in _CONTENT_POLICY_ERROR_CODES:
        raise ProviderError("CONTENT_POLICY", ERROR_USER_MESSAGES["CONTENT_POLICY"])
    if status_code == _INSUFFICIENT_BALANCE_CODE:
        raise ProviderError(
            "PROVIDER_CLIENT_ERROR",
            "Your MiniMax account has insufficient balance. Please top up your MiniMax credits and try again.",
        )
    if status_code in _SERVER_ERROR_CODES:
        raise ProviderError("PROVIDER_SERVER_ERROR", ERROR_USER_MESSAGES["PROVIDER_SERVER_ERROR"])
    raise ProviderError("PROVIDER_CLIENT_ERROR", ERROR_USER_MESSAGES["PROVIDER_CLIENT_ERROR"])


async def minimax_generate(
    *,
    api_key: str,
    prompt: str,
    aspect_ratio: str,
    model: str,
) -> ProviderResult:
    logger.info("minimax_generate: model=%s aspect_ratio=%s", model, aspect_ratio)
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
        response = await client.post(
            MINIMAX_IMAGES_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "prompt": prompt,
                "aspect_ratio": aspect_ratio,
                "response_format": "base64",
                "n": 1,
            },
        )
        if response.status_code >= 400:
            logger.error(
                "minimax_generate http error: status=%s body=%s",
                response.status_code,
                response.text[:1000],
            )
        response.raise_for_status()
        try:
            payload = response.json()
        except ValueError as e:
            raise ProviderError(
                "PROVIDER_SERVER_ERROR",
                ERROR_USER_MESSAGES["PROVIDER_SERVER_ERROR"],
            ) from e

    if not isinstance(payload, dict):
        raise ProviderError("EMPTY_RESPONSE", ERROR_USER_MESSAGES["EMPTY_RESPONSE"])

    _raise_for_base_resp(payload.get("base_resp"))

    data = payload.get("data")
    images = data.get("image_base64") if isinstance(data, dict) else None
    if not isinstance(images, list) or not images or not isinstance(images[0], str) or not images[0].strip():
        raise ProviderError("EMPTY_RESPONSE", ERROR_USER_MESSAGES["EMPTY_RESPONSE"])

    try:
        image_bytes = base64.b64decode("".join(images[0].split()), validate=True)
    except (ValueError, BinasciiError) as e:
        raise ProviderError("EMPTY_RESPONSE", ERROR_USER_MESSAGES["EMPTY_RESPONSE"]) from e

    if not image_bytes:
        raise ProviderError("EMPTY_RESPONSE", ERROR_USER_MESSAGES["EMPTY_RESPONSE"])

    try:
        with Image.open(BytesIO(image_bytes)) as img:
            img.verify()
    except (UnidentifiedImageError, OSError, ValueError) as e:
        raise ProviderError("EMPTY_RESPONSE", ERROR_USER_MESSAGES["EMPTY_RESPONSE"]) from e

    raw_request_id = payload.get("id")
    request_id = raw_request_id if isinstance(raw_request_id, str) and raw_request_id else None

    return ProviderResult(
        image_bytes=image_bytes,
        request_id=request_id,
    )
