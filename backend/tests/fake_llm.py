"""Fake Vertex AI transport for the LLM tests: the google-genai client is built
with anonymous credentials and an `httpx.MockTransport`, so every request the
SDK would send is captured and answered by the test's responders, in order."""

from __future__ import annotations

from collections.abc import Callable, Iterator

import httpx
import pytest
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials

from app.ai import llm

Responder = Callable[[httpx.Request], httpx.Response]
Fake = tuple[list[httpx.Request], list[Responder]]


def gemini_response(text: str, *, tokens_in: int = 11, tokens_out: int = 7) -> httpx.Response:
    """A minimal generateContent reply carrying one text part and usage."""
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {
                "promptTokenCount": tokens_in,
                "candidatesTokenCount": tokens_out,
                "totalTokenCount": tokens_in + tokens_out,
            },
            "modelVersion": "fake",
        },
    )


def install_fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    requests: list[httpx.Request] = []
    responders: list[Responder] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if not responders:
            raise AssertionError(f"unexpected LLM request: {request.method} {request.url}")
        return responders.pop(0)(request)

    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "global")
    monkeypatch.setattr(
        llm,
        "_client",
        lambda: genai.Client(
            vertexai=True,
            project="test-project",
            location="global",
            credentials=Credentials(token="fake-token"),  # static, never refreshed
            http_options=types.HttpOptions(
                retry_options=llm.retry_options(),
                httpx_client=httpx.Client(transport=httpx.MockTransport(handler)),
            ),
        ),
    )
    yield requests, responders
    assert not responders, "unused fake responses"
