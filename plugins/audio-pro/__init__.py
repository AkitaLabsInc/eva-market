"""Audio Pro for Eva — Deepgram transcription and ElevenLabs speech providers and tools."""
from __future__ import annotations

from hermes_sdk import Plugin, ToolCall

from . import cli as _cli
from . import tools as _tools
from .providers import (
    DeepgramTranscriptionProvider,
    ElevenLabsTTSProvider,
    build_transcription_provider,
    build_tts_provider,
)
from .tools import SpeakParams, TranscribeParams

plugin = Plugin()
TOOLSET = "audio-pro"

# Speech providers: stt.provider: deepgram and tts.provider: elevenlabs-pro.
plugin.speech(build_transcription_provider)
plugin.speech(build_tts_provider)
_cli.register(plugin)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🎙️",
    summary="Audio providers, key presence and model ids",
)
def audio_status(ctx: ToolCall) -> object:
    """Configured Deepgram and ElevenLabs providers, key presence and settings (no network).

    Reports provider names (use ``stt.provider: deepgram`` and
    ``tts.provider: elevenlabs-pro``), whether each API key is present and where it
    came from (setting or environment), model ids, the configured voice id and limits.
    Secrets are never included. No network request is made.
    """
    return _tools.status(ctx.services)


@plugin.tool(
    toolset=TOOLSET,
    emoji="📝",
    summary="Transcribe an audio file with Deepgram",
)
def audio_transcribe(ctx: ToolCall, args: TranscribeParams) -> object:
    """Transcribe a local audio file with Deepgram (pre-recorded REST API).

    Sends the raw audio bytes to https://api.deepgram.com/v1/listen with
    ``model`` (default ``nova-2``) and ``smart_format=true``; an optional BCP-47
    ``language`` hint is added as the ``language`` query parameter. Requires
    ``deepgram_api_key`` or DEEPGRAM_API_KEY. Files must exist, be non-empty and
    fit within ``max_audio_bytes`` (default 25 MB).

    Returns {ok, provider, model, transcript, confidence, language,
    duration_seconds, request_id, characters, key_source}. Missing keys, bad
    files and upstream failures return a ToolError with a key-redacted message.
    """
    return _tools.transcribe(ctx.services, args)


@plugin.tool(
    toolset=TOOLSET,
    emoji="🔊",
    summary="Synthesize speech with ElevenLabs",
)
def audio_speak(ctx: ToolCall, args: SpeakParams) -> object:
    """Synthesize speech with ElevenLabs and write an MP3 under the plugin data directory.

    Posts JSON {text, model_id} to
    https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=mp3_44100_128
    with the ``xi-api-key`` header. Requires ``elevenlabs_api_key`` or
    ELEVENLABS_API_KEY. Text is capped at 5000 characters. Output is always MP3
    written to the plugin data directory's ``audio/`` folder; an optional
    ``output_path`` must be a plain .mp3 filename there (no paths or '..').

    Returns {ok, provider, model_id, voice_id, output_format, path, bytes,
    characters}. Missing keys, invalid arguments and upstream failures return a
    ToolError with a key-redacted message.
    """
    return _tools.speak(ctx.services, args)


__all__ = [
    "TOOLSET",
    "DeepgramTranscriptionProvider",
    "ElevenLabsTTSProvider",
    "SpeakParams",
    "TranscribeParams",
    "audio_speak",
    "audio_status",
    "audio_transcribe",
    "plugin",
]
