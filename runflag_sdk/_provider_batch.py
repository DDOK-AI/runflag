"""Register a model provider's asynchronous Batch API job with the collector."""

from __future__ import annotations

import http.client
import json
import ssl
import time

PROVIDERS = ("openai", "anthropic")


def track(
    client,
    provider: str,
    provider_batch_id: str,
    *,
    batch_id: str | None = None,
    label: str | None = None,
    session_id: str | None = None,
    user_id: str | None = None,
    capture_content: bool = False,
) -> dict:
    if provider not in PROVIDERS:
        raise ValueError("provider must be 'openai' or 'anthropic'")
    if not isinstance(provider_batch_id, str) or not provider_batch_id.strip():
        raise ValueError("provider_batch_id is required")
    if type(capture_content) is not bool:
        raise TypeError("capture_content must be a bool")
    body = {"provider": provider, "provider_batch_id": provider_batch_id, "capture_content": capture_content}
    for key, value in (("batch_id", batch_id), ("label", label), ("session_id", session_id), ("user_id", user_id)):
        if value is not None:
            body[key] = value
    from . import ExportError

    payload = json.dumps(body, ensure_ascii=False).encode()
    path = client._path.removesuffix("/v1/traces") + "/api/provider-batches/register"
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + client._key}
    for attempt in range(client._retries + 1):
        if client._tls:
            conn = http.client.HTTPSConnection(client._host, client._port, timeout=client._timeout, context=client._tls)
        else:
            conn = http.client.HTTPConnection(client._host, client._port, timeout=client._timeout)
        try:
            conn.request("POST", path, payload, headers)
            response = conn.getresponse()
            raw = response.read(65_536)
            if 200 <= response.status < 300:
                return json.loads(raw)
            if response.status in (400, 404, 409):
                # The collector explains validation problems; it never echoes the key.
                try:
                    detail = json.loads(raw).get("detail")
                except (ValueError, AttributeError):
                    detail = None
                raise ValueError(detail if isinstance(detail, str) else f"Collector returned HTTP {response.status}")
            if response.status not in (408, 429, 500, 502, 503, 504) or attempt == client._retries:
                raise ExportError(f"Collector returned HTTP {response.status}")
        except ssl.SSLCertVerificationError as error:
            raise ExportError("Collector TLS verification failed") from error
        except (OSError, http.client.HTTPException) as error:
            if attempt == client._retries:
                raise ExportError("Collector unavailable") from error
        finally:
            conn.close()
        time.sleep(min(0.1 * 2**attempt, 2))
    raise ExportError("Collector unavailable")
