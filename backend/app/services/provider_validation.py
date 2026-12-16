import logging

import httpx

logger = logging.getLogger(__name__)


async def validate_openai_key(api_key: str) -> tuple[bool | None, str | None]:
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                "https://api.openai.com/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            if resp.status_code == 200:
                return (True, None)
            if resp.status_code == 401:
                try:
                    message = resp.json()["error"]["message"]
                except ValueError:
                    message = "Invalid API key"
                return (False, message)
            return (False, f"Unexpected status code: {resp.status_code}")
    except httpx.TimeoutException:
        return (None, "Provider API timed out")
    except httpx.HTTPError:
        logger.exception("OpenAI validation request failed")
        return (None, "Provider API request failed")


async def validate_gemini_key(api_key: str) -> tuple[bool | None, str | None]:
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                "https://generativelanguage.googleapis.com/v1beta/models",
                headers={"x-goog-api-key": api_key},
                params={"pageSize": "1"},
            )
            if resp.status_code == 200:
                return (True, None)
            if resp.status_code in (400, 403):
                try:
                    data = resp.json()
                    message = data.get("error", {}).get("message", "Invalid API key")
                except ValueError:
                    message = "Invalid API key"
                return (False, message)
            return (False, f"Unexpected status code: {resp.status_code}")
    except httpx.TimeoutException:
        return (None, "Provider API timed out")
    except httpx.HTTPError:
        logger.exception("Gemini validation request failed")
        return (None, "Provider API request failed")


async def validate_minimax_key(api_key: str) -> tuple[bool | None, str | None]:
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                "https://api.minimax.io/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError:
                    return (None, "Unexpected non-JSON response from provider API")
                if not isinstance(data, dict):
                    return (None, "Unexpected response format from provider API")
                base_resp = data.get("base_resp")
                if isinstance(base_resp, dict):
                    status_code = base_resp.get("status_code")
                    if status_code not in (None, 0):
                        status_msg = base_resp.get("status_msg") or "Provider API error"
                        if status_code in (1004, 2049):
                            return (False, status_msg)
                        return (None, status_msg)
                    if status_code == 0:
                        return (True, None)
                if isinstance(data.get("data"), list):
                    return (True, None)
                return (None, "Unexpected response format from provider API")
            if resp.status_code in (401, 403):
                try:
                    data = resp.json()
                    message = (
                        data.get("error", {}).get("message")
                        or data.get("base_resp", {}).get("status_msg")
                        or "Invalid API key"
                    )
                except (ValueError, AttributeError):
                    message = "Invalid API key"
                return (False, message)
            return (None, f"Unexpected status code: {resp.status_code}")
    except httpx.TimeoutException:
        return (None, "Provider API timed out")
    except httpx.HTTPError:
        logger.exception("MiniMax validation request failed")
        return (None, "Provider API request failed")


async def validate_provider_key(provider: str, api_key: str) -> tuple[bool | None, str | None]:
    logger.debug("Validating %s key", provider)
    if provider == "openai":
        return await validate_openai_key(api_key)
    if provider == "gemini":
        return await validate_gemini_key(api_key)
    if provider == "minimax":
        return await validate_minimax_key(api_key)
    return (False, f"Unsupported provider: {provider}")
