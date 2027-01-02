"""CLI for ``eva audio status|transcribe|speak``."""
from __future__ import annotations

import json
from typing import Any, Mapping

from hermes_sdk import CliArgument, CliContext, CliResult

from .store import AudioError, AudioStore

ROOT_HELP = (
    "Usage: eva audio status [--json]\n"
    "       eva audio transcribe <path> [--language LANG] [--json]\n"
    "       eva audio speak <text> [--output FILENAME] [--voice-id ID] [--model-id ID] [--json]\n"
    "\n"
    "  status      Configured Deepgram/ElevenLabs providers and whether keys are set\n"
    "  transcribe  Transcribe an audio file with Deepgram (max max_audio_bytes, default 25 MB)\n"
    "  speak       Synthesize speech with ElevenLabs into the plugin data dir audio/ folder\n"
    "\n"
    "Keys come from settings or DEEPGRAM_API_KEY / ELEVENLABS_API_KEY and are never shown.\n"
)


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)


def _fail(exc: BaseException) -> CliResult:
    return CliResult(f"✗ {exc}", 1)


def register(plugin) -> None:
    @plugin.cli_command("audio", "Audio Pro — Deepgram transcription and ElevenLabs speech")
    def audio_root(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        return CliResult(ROOT_HELP, 0)

    @plugin.cli_command(
        "audio status",
        "Configured audio providers and key availability",
        arguments=(CliArgument("--json", "Machine-readable output", flag=True),),
    )
    def audio_status_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        try:
            result = AudioStore(ctx.services).status()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ status failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        transcription = result["providers"]["transcription"]
        speech = result["providers"]["tts"]
        return CliResult(
            f"Audio Pro: Deepgram "
            f"{'configured' if transcription['configured'] else 'not configured'} "
            f"({transcription['model']}) · ElevenLabs "
            f"{'configured' if speech['configured'] else 'not configured'} "
            f"({speech['model']}, voice {speech['voice_id']}) · "
            f"timeout {result['settings']['request_timeout_seconds']}s"
        )

    @plugin.cli_command(
        "audio transcribe",
        "Transcribe an audio file with Deepgram",
        arguments=(
            CliArgument("path", "Audio file path"),
            CliArgument("--language", "Optional BCP-47 language hint, e.g. en or en-US"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def audio_transcribe_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        path = args.get("path")
        if not isinstance(path, str) or not path.strip():
            return CliResult("✗ audio path is required.", 1)
        try:
            result = AudioStore(ctx.services).transcribe(
                path, language=args.get("language") or None
            )
        except AudioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ transcription failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        transcript = result.get("transcript") or ""
        if not transcript:
            return CliResult(
                f"✓ {result['provider']} ({result['model']}): no speech detected."
            )
        return CliResult(f"✓ {result['provider']} ({result['model']}): {transcript}")

    @plugin.cli_command(
        "audio speak",
        "Synthesize speech with ElevenLabs",
        arguments=(
            CliArgument("text", "Text to speak (max 5000 characters)"),
            CliArgument("--output", "Optional .mp3 filename in the plugin audio directory"),
            CliArgument("--voice-id", "Optional ElevenLabs voice id"),
            CliArgument("--model-id", "Optional ElevenLabs model id"),
            CliArgument("--json", "Machine-readable output", flag=True),
        ),
    )
    def audio_speak_cmd(ctx: CliContext, args: Mapping[str, Any]) -> CliResult:
        text = args.get("text")
        if not isinstance(text, str) or not text.strip():
            return CliResult("✗ text is required.", 1)
        try:
            result = AudioStore(ctx.services).speak(
                text,
                output_path=args.get("output") or None,
                voice_id=args.get("voice_id") or None,
                model_id=args.get("model_id") or None,
            )
        except AudioError as exc:
            return _fail(exc)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            return CliResult(f"✗ synthesis failed ({type(exc).__name__}).", 1)
        if args.get("json"):
            return CliResult(_json(result))
        return CliResult(
            f"✓ {result['provider']}: {result['bytes']} bytes → {result['path']}"
        )
