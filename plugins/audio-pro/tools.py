"""Parameter models and handlers for the audio-pro plugin."""
from __future__ import annotations

from hermes_sdk import Services, ToolError, ToolParams
from pydantic import Field

from .store import AudioError, AudioStore


class TranscribeParams(ToolParams):
    path: str = Field(
        ...,
        description=(
            "Path to a local audio file to transcribe (non-empty, at most max_audio_bytes, "
            "default 25 MB)."
        ),
    )
    language: str | None = Field(
        default=None,
        description="Optional BCP-47 language hint such as 'en' or 'en-US'.",
    )


class SpeakParams(ToolParams):
    text: str = Field(
        ...,
        description="Text to synthesize (required, at most 5000 characters).",
    )
    output_path: str | None = Field(
        default=None,
        description=(
            "Optional .mp3 filename inside the plugin data directory's audio/ folder "
            "(no directory separators or '..'); omitted generates a timestamped name."
        ),
    )
    voice_id: str | None = Field(
        default=None,
        description="Optional ElevenLabs voice id; defaults to the elevenlabs_voice_id setting.",
    )
    model_id: str | None = Field(
        default=None,
        description="Optional ElevenLabs model id; defaults to the elevenlabs_model setting.",
    )


def _store(services: Services) -> AudioStore:
    return AudioStore(services)


def _error(exc: AudioError) -> ToolError:
    return ToolError(str(exc), {"reason": exc.reason})


def status(services: Services) -> object:
    return _store(services).status()


def transcribe(services: Services, args: TranscribeParams) -> object:
    try:
        return _store(services).transcribe(args.path, language=args.language)
    except AudioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(
            f"Audio transcription failed ({type(exc).__name__}).", {"reason": "error"}
        )


def speak(services: Services, args: SpeakParams) -> object:
    try:
        return _store(services).speak(
            args.text,
            output_path=args.output_path,
            voice_id=args.voice_id,
            model_id=args.model_id,
        )
    except AudioError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - tool boundary
        return ToolError(f"Audio synthesis failed ({type(exc).__name__}).", {"reason": "error"})
