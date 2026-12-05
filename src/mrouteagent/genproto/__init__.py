"""Protocol adapters for the generation services (ADR 0091).

One module per protocol, one shape for all of them: `generate` takes the saved
card, the prompt, the reference image bytes (or None) and a deadline in
seconds, and returns the produced files as bytes. Downloading belongs to the
adapter too, so a service that answers with a URL still lands as a local file.
A failure raises with the service's own words; generation.py writes that text
into the job's `error` and does not retry.
"""

from __future__ import annotations

from typing import Any

# Video clip length, in whole seconds. The tool omits it most of the time; all
# adapters get the same resolved value (see generation.normalize_duration).
DEFAULT_DURATION_S = 5
MAX_DURATION_S = 20  # the longest clip the current OpenAI video protocol documents

from . import comfy_router, comfyui, openai

PROTOCOLS = {"openai": openai, "comfyui": comfyui, "comfy_router": comfy_router}
SUPPORTED = tuple(PROTOCOLS)


def adapter(protocol: str):
    """The module for a protocol, or a ValueError naming the ones there are."""
    module = PROTOCOLS.get(protocol or "openai")
    if module is None:
        raise ValueError(f"unknown generation protocol {protocol!r}; "
                         f"it must be one of {', '.join(SUPPORTED)}")
    return module


async def generate(service: dict, prompt: str, reference: bytes | None,
                   deadline_s: float, duration: int = DEFAULT_DURATION_S) -> list[bytes]:
    """The files one submission produced, as bytes, in the service's order.

    `duration` is whole seconds; templates may render it as {{duration}}.
    """
    return await adapter(service.get("protocol") or "openai").generate(
        service, prompt, reference, deadline_s, duration)


def describe(service: dict) -> dict[str, Any]:
    """What the job record keeps of the card: the protocol and the model only,
    never the key (ADR 0091: a job row may be shown as it is)."""
    return {"protocol": service.get("protocol") or "openai", "model": service.get("model") or ""}
