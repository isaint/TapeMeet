"""What each transcription provider can actually do, as declared data.

`packages/contracts/schemas/provider-capabilities-v1.schema.json` exists so a
caller never infers a capability from a provider's name. Until now nothing in
the runtime read it: the schema and its three fixtures were validated by the
contract tests and then ignored, while `transcribe_chunked` sent any recording
whose provider claimed `supports_long_audio` straight up the wire with no size
or duration check at all. A three-hour meeting therefore reached Azure, was
rejected for exceeding a limit we had already written down, and came back as an
opaque provider error that the queue then retried.

This module is the runtime half of that contract. `tests/test_provider_
capabilities.py` asserts the table below is identical to the fixtures, so the
declared limits and the enforced limits cannot drift apart.

The Azure Fast Transcription numbers are deliberately conservative and are
*not* measured production limits — `limits_verified` records exactly that. They
must be raised only after being measured against the live service.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "ProviderCapabilities",
    "CAPABILITIES",
    "RUNTIME_PROVIDER_IDS",
    "capabilities_for",
    "exceeds_limits",
]


@dataclass(frozen=True)
class ProviderCapabilities:
    """One row of `provider-capabilities-v1`, as the runtime sees it."""

    provider_id: str
    supports_realtime: bool
    supports_fast_transcription: bool
    supports_diarization: bool
    supports_speaker_identification: bool
    max_audio_duration_seconds: int
    max_audio_bytes: int
    limits_verified: bool

    def as_contract(self) -> dict[str, object]:
        """The v1 wire form, for comparison against the shipped fixture."""
        return {
            "version": 1,
            "provider_id": self.provider_id,
            "supports_realtime": self.supports_realtime,
            "supports_fast_transcription": self.supports_fast_transcription,
            "supports_diarization": self.supports_diarization,
            "supports_speaker_identification": self.supports_speaker_identification,
            "max_audio_duration_seconds": self.max_audio_duration_seconds,
            "max_audio_bytes": self.max_audio_bytes,
            "limits_verified": self.limits_verified,
        }


CAPABILITIES: dict[str, ProviderCapabilities] = {
    "azure_speech": ProviderCapabilities(
        provider_id="azure_speech",
        supports_realtime=True,
        supports_fast_transcription=True,
        supports_diarization=True,
        supports_speaker_identification=False,
        max_audio_duration_seconds=7200,
        max_audio_bytes=262144000,
        limits_verified=False,
    ),
    "azure_openai_audio": ProviderCapabilities(
        provider_id="azure_openai_audio",
        supports_realtime=False,
        supports_fast_transcription=False,
        supports_diarization=False,
        supports_speaker_identification=False,
        max_audio_duration_seconds=1500,
        max_audio_bytes=26214400,
        limits_verified=False,
    ),
    "azure_openai_realtime": ProviderCapabilities(
        provider_id="azure_openai_realtime",
        supports_realtime=True,
        supports_fast_transcription=False,
        supports_diarization=False,
        supports_speaker_identification=False,
        max_audio_duration_seconds=3600,
        max_audio_bytes=26214400,
        limits_verified=False,
    ),
    "on_device": ProviderCapabilities(
        provider_id="on_device",
        supports_realtime=True,
        supports_fast_transcription=False,
        supports_diarization=True,
        supports_speaker_identification=True,
        max_audio_duration_seconds=14400,
        max_audio_bytes=4294967296,
        limits_verified=False,
    ),
}

# The runtime's provider classes predate the contract and carry their own
# names. Mapping them here — rather than renaming the classes — keeps the
# contract's vocabulary stable while leaving existing configuration files,
# which name providers by these strings, working untouched.
RUNTIME_PROVIDER_IDS: dict[str, str] = {
    "azure_speech": "azure_speech",
    "azure": "azure_speech",
    "aoai_transcription": "azure_openai_audio",
}


def capabilities_for(provider: object) -> ProviderCapabilities | None:
    """Capabilities for a runtime provider instance, or ``None`` if undeclared.

    Undeclared is not an error: a self-hosted LiteLLM gateway's limits belong
    to whoever configured it, and inventing a ceiling for it would reject
    recordings that would in fact have succeeded.
    """
    name = getattr(provider, "name", None)
    if not isinstance(name, str):
        return None
    contract_id = RUNTIME_PROVIDER_IDS.get(name)
    if contract_id is None:
        return None
    return CAPABILITIES.get(contract_id)


def exceeds_limits(
    capabilities: ProviderCapabilities | None,
    path: Path,
    duration_seconds: float | None,
) -> str | None:
    """Why ``path`` cannot be sent whole, or ``None`` when it can.

    A missing duration is not treated as a violation. Duration comes from
    ffprobe, which is optional at runtime; refusing to upload because we could
    not measure the file would turn a missing tool into a failed meeting.
    Size is always known, so the byte ceiling always applies.
    """
    if capabilities is None:
        return None
    try:
        size = path.stat().st_size
    except OSError:
        size = None
    if size is not None and size > capabilities.max_audio_bytes:
        return (
            f"{size} bytes exceeds the {capabilities.max_audio_bytes}-byte ceiling "
            f"declared for {capabilities.provider_id}"
        )
    if (
        duration_seconds is not None
        and duration_seconds > capabilities.max_audio_duration_seconds
    ):
        return (
            f"{duration_seconds:.0f}s exceeds the "
            f"{capabilities.max_audio_duration_seconds}s ceiling declared for "
            f"{capabilities.provider_id}"
        )
    return None
