"""Speech provider adapters for audio-pro.

Registered through ``plugin.speech(factory)`` so Eva's ``stt.provider: deepgram``
and ``tts.provider: elevenlabs-pro`` routes resolve to these backends. The
built-in ``elevenlabs`` TTS/STT providers always win, so the plugin TTS provider
is named ``elevenlabs-pro``.
"""
from __future__ import annotations

from typing import Any

from hermes_sdk.providers import TTSProvider, TranscriptionProvider

from .store import AudioError, AudioStore, DEFAULT_DEEPGRAM_MODEL, DEFAULT_ELEVENLABS_MODEL

DEEPGRAM_PROVIDER_NAME = "deepgram"
ELEVENLABS_PROVIDER_NAME = "elevenlabs-pro"


class DeepgramTranscriptionProvider(TranscriptionProvider):
    """Deepgram speech-to-text provider (``stt.provider: deepgram``)."""

    name = DEEPGRAM_PROVIDER_NAME

    def __init__(self, services: Any, *, store: AudioStore | None = None) -> None:
        self._services = services
        self._store = store or AudioStore(services)

    @property
    def display_name(self) -> str:
        return "Deepgram"

    def is_available(self) -> bool:
        return self._store.has_deepgram_key()

    def list_models(self) -> list[dict[str, Any]]:
        try:
            model = self._store.deepgram_model()
        except Exception:  # noqa: BLE001 - catalog must never raise
            model = DEFAULT_DEEPGRAM_MODEL
        return [{"id": model, "display": model}]

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": "Deepgram (audio-pro)",
            "badge": "audio-pro",
            "tag": "speech-to-text",
            "env_vars": [
                {
                    "key": "DEEPGRAM_API_KEY",
                    "prompt": "Deepgram API key",
                    "url": "https://console.deepgram.com/",
                }
            ],
        }

    def transcribe(
        self,
        file_path: str,
        *,
        model: str | None = None,
        language: str | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """Transcribe a file and always return Eva's transcription envelope."""
        try:
            result = self._store.transcribe(file_path, language=language, model=model)
        except AudioError as exc:
            return {
                "success": False,
                "transcript": "",
                "provider": self.name,
                "error": str(exc),
            }
        except Exception as exc:  # noqa: BLE001 - provider contract says never raise
            return {
                "success": False,
                "transcript": "",
                "provider": self.name,
                "error": f"Deepgram transcription failed ({type(exc).__name__}).",
            }
        return {
            "success": True,
            "transcript": result.get("transcript", ""),
            "provider": self.name,
            "model": result.get("model"),
            "language": result.get("language"),
            "confidence": result.get("confidence"),
            "duration_seconds": result.get("duration_seconds"),
        }


class ElevenLabsTTSProvider(TTSProvider):
    """ElevenLabs speech synthesis provider (``tts.provider: elevenlabs-pro``)."""

    name = ELEVENLABS_PROVIDER_NAME

    def __init__(self, services: Any, *, store: AudioStore | None = None) -> None:
        self._services = services
        self._store = store or AudioStore(services)

    @property
    def display_name(self) -> str:
        return "ElevenLabs (audio-pro)"

    def is_available(self) -> bool:
        return self._store.has_elevenlabs_key()

    def list_models(self) -> list[dict[str, Any]]:
        try:
            model = self._store.elevenlabs_model()
        except Exception:  # noqa: BLE001 - catalog must never raise
            model = DEFAULT_ELEVENLABS_MODEL
        return [{"id": model, "display": model}]

    def get_setup_schema(self) -> dict[str, Any]:
        return {
            "name": "ElevenLabs (audio-pro)",
            "badge": "audio-pro",
            "tag": "text-to-speech",
            "env_vars": [
                {
                    "key": "ELEVENLABS_API_KEY",
                    "prompt": "ElevenLabs API key",
                    "url": "https://elevenlabs.io/app/settings/api-keys",
                }
            ],
        }

    def synthesize(
        self,
        text: str,
        output_path: str,
        *,
        voice: str | None = None,
        model: str | None = None,
        speed: float | None = None,
        format: str = "mp3",
        **extra: Any,
    ) -> str:
        try:
            return self._store.synthesize_to(
                text,
                output_path,
                voice=voice,
                model=model,
                fmt=format,
                speed=speed,
            )
        except AudioError as exc:
            if exc.reason in (
                "missing_key",
                "invalid_arguments",
                "policy_denied",
                "file_error",
                "file_exists",
            ):
                raise ValueError(str(exc)) from None
            raise RuntimeError(str(exc)) from None
        except Exception as exc:  # noqa: BLE001 - surface a key-free failure
            raise RuntimeError(f"ElevenLabs synthesis failed ({type(exc).__name__}).") from None


def build_transcription_provider(services: Any) -> DeepgramTranscriptionProvider:
    return DeepgramTranscriptionProvider(services)


def build_tts_provider(services: Any) -> ElevenLabsTTSProvider:
    return ElevenLabsTTSProvider(services)


__all__ = [
    "DEEPGRAM_PROVIDER_NAME",
    "ELEVENLABS_PROVIDER_NAME",
    "DeepgramTranscriptionProvider",
    "ElevenLabsTTSProvider",
    "build_transcription_provider",
    "build_tts_provider",
]
