"""Deepgram transcription and ElevenLabs speech synthesis for the audio-pro plugin.

Only the Python standard library is used for HTTP (``urllib.request`` with a
timeout and fixed HTTPS endpoints). Tests inject a ``fetcher(url, headers, body,
method)`` so nothing touches the network. API keys are read from plugin settings
or the profile's secrets (``DEEPGRAM_API_KEY`` / ``ELEVENLABS_API_KEY``), sent
only to their own provider, and never echoed in results or error messages.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

USER_AGENT = "EvaAudioPro/0.1 (+https://github.com/AkitaLabsInc/eva-market; Akita Labs)"
DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
ELEVENLABS_BASE = "https://api.elevenlabs.io/v1/text-to-speech"
ELEVENLABS_OUTPUT_FORMAT = "mp3_44100_128"

DEFAULT_DEEPGRAM_MODEL = "nova-2"
DEFAULT_ELEVENLABS_MODEL = "eleven_multilingual_v2"
# Legacy Rachel id; ElevenLabs retired its default voices on 2026-12-31 and
# routes this id to Janet where legacy routing is available. Accounts created
# since March 2026 must set a voice id from their own voice library.
DEFAULT_ELEVENLABS_VOICE_ID = "21m00Tcm4TlvDq8ikWAM"
DEFAULT_MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_TEXT_CHARS = 5000
MAX_TRANSCRIPT_BYTES = 8 * 1024 * 1024
MAX_SPEECH_BYTES = 32 * 1024 * 1024
ERROR_DETAIL_LIMIT = 180

AUDIO_CONTENT_TYPES = {
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
    ".aac": "audio/aac",
    ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
    ".amr": "audio/amr",
    ".3gp": "audio/3gpp",
}

# Requested TTS format -> (ElevenLabs output_format, file extension).
TTS_FORMATS: dict[str, tuple[str, str]] = {
    "mp3": (ELEVENLABS_OUTPUT_FORMAT, ".mp3"),
    "opus": ("opus_48000_128", ".ogg"),
    "ogg": ("opus_48000_128", ".ogg"),
    "wav": ("wav_24000", ".wav"),
}

DEFAULTS: dict[str, Any] = {
    "deepgram_api_key": "",
    "elevenlabs_api_key": "",
    "deepgram_model": DEFAULT_DEEPGRAM_MODEL,
    "elevenlabs_model": DEFAULT_ELEVENLABS_MODEL,
    "elevenlabs_voice_id": DEFAULT_ELEVENLABS_VOICE_ID,
    "max_audio_bytes": DEFAULT_MAX_AUDIO_BYTES,
    "request_timeout_seconds": 60,
}

_IDENTIFIER = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_VOICE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
_FILENAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

Fetcher = Callable[[str, dict[str, str], bytes | None, str], Any]


class AudioError(RuntimeError):
    """An expected failure returned to the model as a ToolError."""

    def __init__(self, message: str, *, reason: str = "error") -> None:
        super().__init__(message)
        self.reason = reason


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _num(value: Any) -> float | int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number.is_integer() else number


def redact(text: Any, *keys: str) -> str:
    """Remove credential values from text destined for an error message."""
    out = str(text or "")
    for key in keys:
        if key:
            out = out.replace(key, "[REDACTED]")
    return out


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    if len(text) > ERROR_DETAIL_LIMIT:
        return text[: ERROR_DETAIL_LIMIT - 1] + "…"
    return text


def error_detail(raw: Any, *keys: str) -> str:
    """Short, key-redacted detail from an upstream JSON error body."""
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = json.loads(bytes(raw).decode("utf-8", "replace"))
        except (ValueError, TypeError):
            raw = None
    detail = ""
    if isinstance(raw, dict):
        candidates: list[Any] = []
        err = raw.get("error")
        if isinstance(err, dict):
            candidates.extend([err.get("message"), err.get("code")])
        elif isinstance(err, str):
            candidates.append(err)
        detail_node = raw.get("detail")
        if isinstance(detail_node, dict):
            candidates.extend(
                [detail_node.get("message"), detail_node.get("code"), detail_node.get("status")]
            )
        elif isinstance(detail_node, str):
            candidates.append(detail_node)
        candidates.extend(
            [raw.get("err_msg"), raw.get("message"), raw.get("reason"), raw.get("title")]
        )
        for item in candidates:
            text = _clean(item)
            if text:
                detail = text
                break
    return _short(redact(detail, *keys))


def resolve_tts_format(requested: str | None) -> tuple[str, str]:
    key = str(requested or "mp3").strip().lower()
    return TTS_FORMATS.get(key, TTS_FORMATS["mp3"])


class AudioStore:
    def __init__(
        self,
        services: Any,
        *,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._services = services
        self._fetcher = fetcher
        self._clock = clock

    # -- settings ----------------------------------------------------------

    def _setting(self, key: str) -> Any:
        default = DEFAULTS[key]
        settings = getattr(self._services, "settings", None)
        if settings is None:
            return default
        try:
            value = settings.get(key, default)
        except Exception:  # noqa: BLE001 - settings must never break status
            return default
        return default if value is None else value

    def _int_setting(self, key: str, default: int, low: int, high: int) -> int:
        raw = _num(self._setting(key))
        value = int(raw) if raw is not None and float(raw).is_integer() else default
        return max(low, min(high, value))

    def _timeout(self) -> float:
        return float(self._int_setting("request_timeout_seconds", 60, 1, 300))

    def _max_audio_bytes(self) -> int:
        return self._int_setting("max_audio_bytes", DEFAULT_MAX_AUDIO_BYTES, 1, 100 * 1024 * 1024)

    def _deepgram_model(self) -> str:
        return str(self._setting("deepgram_model") or "").strip() or DEFAULT_DEEPGRAM_MODEL

    def _elevenlabs_model(self) -> str:
        return str(self._setting("elevenlabs_model") or "").strip() or DEFAULT_ELEVENLABS_MODEL

    def _elevenlabs_voice(self) -> str:
        return str(self._setting("elevenlabs_voice_id") or "").strip() or DEFAULT_ELEVENLABS_VOICE_ID

    def _secret(self, setting_key: str, env_name: str) -> tuple[str, str | None]:
        """Return ``(key, source)`` from plugin settings, then profile secrets/env."""
        value = str(self._setting(setting_key) or "").strip()
        if value:
            return value, "settings"
        secrets = getattr(self._services, "secrets", None)
        if secrets is not None:
            try:
                env_value = secrets.get(env_name)
            except Exception:  # noqa: BLE001 - unavailable scopes simply mean no key
                env_value = None
            if isinstance(env_value, str) and env_value.strip():
                return env_value.strip(), "environment"
        return "", None

    def _policy_check(self, method: str, path: Path) -> None:
        policy = getattr(self._services, "policy", None)
        checker = getattr(policy, method, None) if policy is not None else None
        if checker is None:
            return
        try:
            refusal = checker(str(path))
        except Exception:  # noqa: BLE001 - policy errors are not permission
            refusal = None
        if refusal:
            raise AudioError(str(refusal), reason="policy_denied")

    # -- HTTP --------------------------------------------------------------

    def _request(
        self,
        label: str,
        url: str,
        *,
        method: str,
        headers: dict[str, str],
        body: bytes | None,
        limit: int,
        key: str,
    ) -> Any:
        merged = {"User-Agent": USER_AGENT}
        merged.update({str(k): str(v) for k, v in headers.items()})
        if self._fetcher is not None:
            try:
                return self._fetcher(url, merged, body, method)
            except AudioError:
                raise
            except Exception as exc:  # noqa: BLE001 - injected transport boundary
                detail = _short(redact(str(exc), key))
                suffix = f": {detail}" if detail else ""
                raise AudioError(
                    f"{label}: request failed ({type(exc).__name__}{suffix})",
                    reason="network",
                ) from None
        request = urllib.request.Request(url, data=body, headers=merged, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self._timeout()) as response:
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise AudioError(f"{label}: response too large", reason="too_large")
                return raw
        except AudioError:
            raise
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read(2048)
            except Exception:  # noqa: BLE001 - error body is best-effort
                raw = b""
            detail = error_detail(raw, key)
            code = int(exc.code)
            reason = "auth" if code in (401, 403) else ("rate_limited" if code == 429 else "http")
            suffix = f" — {detail}" if detail else ""
            raise AudioError(f"{label}: HTTP {code}{suffix}", reason=reason) from None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            detail = _short(redact(getattr(exc, "reason", None) or exc, key))
            suffix = f" — {detail}" if detail else ""
            raise AudioError(
                f"{label}: network error ({type(exc).__name__}{suffix})", reason="network"
            ) from None
        except (ValueError, TypeError) as exc:
            detail = _short(redact(exc, key))
            suffix = f" — {detail}" if detail else ""
            raise AudioError(
                f"{label}: request error ({type(exc).__name__}{suffix})", reason="network"
            ) from None

    def _json_payload(self, label: str, raw: Any, *, key: str) -> Any:
        if isinstance(raw, (dict, list)):
            return raw
        if isinstance(raw, (bytes, bytearray)):
            try:
                return json.loads(bytes(raw).decode("utf-8", "replace"))
            except (ValueError, TypeError):
                detail = error_detail(raw, key)
                suffix = f" — {detail}" if detail else ""
                raise AudioError(
                    f"{label}: response was not valid JSON{suffix}",
                    reason="bad_upstream_response",
                ) from None
        raise AudioError(f"{label}: unexpected response type", reason="bad_upstream_response")

    # -- Deepgram transcription -------------------------------------------

    def _deepgram_model_checked(self, model: str | None) -> str:
        value = str(model or "").strip() or self._deepgram_model()
        if not _IDENTIFIER.fullmatch(value):
            raise AudioError(
                "Deepgram model id contains unsupported characters.", reason="invalid_arguments"
            )
        return value

    def transcribe(
        self, path: str, *, language: str | None = None, model: str | None = None
    ) -> dict[str, Any]:
        key, key_source = self._secret("deepgram_api_key", "DEEPGRAM_API_KEY")
        if not key:
            raise AudioError(
                "Deepgram API key not configured (set deepgram_api_key or DEEPGRAM_API_KEY).",
                reason="missing_key",
            )
        model_id = self._deepgram_model_checked(model)
        lang: str | None = None
        if language is not None:
            lang = str(language).strip()
            if lang and not _LANGUAGE.fullmatch(lang):
                raise AudioError(
                    "language must be a BCP-47 code such as 'en' or 'en-US'.",
                    reason="invalid_arguments",
                )
            lang = lang or None
        raw_path = str(path or "").strip()
        if not raw_path:
            raise AudioError("audio path is required.", reason="invalid_arguments")
        source = Path(raw_path).expanduser().resolve()
        self._policy_check("check_read", source)
        if not source.exists():
            raise AudioError(f"audio file not found: {source}", reason="file_not_found")
        if not source.is_file():
            raise AudioError(f"audio path is not a regular file: {source}", reason="invalid_arguments")
        try:
            size = source.stat().st_size
        except OSError as exc:
            raise AudioError(
                f"could not stat audio file ({type(exc).__name__}).", reason="file_error"
            ) from None
        limit = self._max_audio_bytes()
        if size <= 0:
            raise AudioError("audio file is empty.", reason="empty_file")
        if size > limit:
            raise AudioError(
                f"audio file is {size} bytes; limit is {limit} bytes (max_audio_bytes).",
                reason="too_large",
            )
        try:
            audio = source.read_bytes()
        except OSError as exc:
            raise AudioError(
                f"could not read audio file ({type(exc).__name__}).", reason="file_error"
            ) from None
        params: list[tuple[str, str]] = [("model", model_id), ("smart_format", "true")]
        if lang:
            params.append(("language", lang))
        url = f"{DEEPGRAM_URL}?{urllib.parse.urlencode(params)}"
        content_type = AUDIO_CONTENT_TYPES.get(source.suffix.lower(), "application/octet-stream")
        headers = {
            "Authorization": f"Token {key}",
            "Content-Type": content_type,
            "Accept": "application/json",
        }
        raw = self._request(
            "deepgram",
            url,
            method="POST",
            headers=headers,
            body=audio,
            limit=MAX_TRANSCRIPT_BYTES,
            key=key,
        )
        payload = self._json_payload("deepgram", raw, key=key)
        if not isinstance(payload, dict):
            raise AudioError("deepgram: unexpected response format", reason="bad_upstream_response")
        results = payload.get("results") if isinstance(payload.get("results"), dict) else {}
        channels = results.get("channels")
        if not isinstance(channels, list):
            channels = payload.get("channels")
        if not isinstance(channels, list) or not channels or not isinstance(channels[0], dict):
            raise AudioError(
                "deepgram: response had no transcript channels", reason="bad_upstream_response"
            )
        alternatives = channels[0].get("alternatives")
        if (
            not isinstance(alternatives, list)
            or not alternatives
            or not isinstance(alternatives[0], dict)
        ):
            raise AudioError(
                "deepgram: response had no transcript alternatives", reason="bad_upstream_response"
            )
        alternative = alternatives[0]
        transcript = alternative.get("transcript")
        if not isinstance(transcript, str):
            raise AudioError(
                "deepgram: response had no transcript text", reason="bad_upstream_response"
            )
        text = transcript.strip()
        meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        return {
            "ok": True,
            "provider": "deepgram",
            "model": model_id,
            "transcript": text,
            "confidence": _num(alternative.get("confidence")),
            "language": _clean(channels[0].get("detected_language")) or lang,
            "duration_seconds": _num(meta.get("duration")),
            "request_id": _clean(meta.get("request_id")) or _clean(payload.get("request_id")),
            "characters": len(text),
            "key_source": key_source,
        }

    # -- ElevenLabs synthesis ---------------------------------------------

    def deepgram_model(self) -> str:
        return self._deepgram_model()

    def elevenlabs_model(self) -> str:
        return self._elevenlabs_model()

    def has_deepgram_key(self) -> bool:
        try:
            return bool(self._secret("deepgram_api_key", "DEEPGRAM_API_KEY")[0])
        except Exception:  # noqa: BLE001 - availability must never raise
            return False

    def has_elevenlabs_key(self) -> bool:
        try:
            return bool(self._secret("elevenlabs_api_key", "ELEVENLABS_API_KEY")[0])
        except Exception:  # noqa: BLE001 - availability must never raise
            return False

    def audio_dir(self) -> Path:
        return Path(self._services.data_dir) / "audio"

    def _validate_voice(self, voice_id: str | None) -> str:
        value = str(voice_id or "").strip() or self._elevenlabs_voice()
        if not _VOICE_ID.fullmatch(value):
            raise AudioError(
                "voice_id must contain only letters, digits, '_' or '-' (1-64 characters).",
                reason="invalid_arguments",
            )
        return value

    def _validate_model(self, model_id: str | None) -> str:
        value = str(model_id or "").strip() or self._elevenlabs_model()
        if not _IDENTIFIER.fullmatch(value):
            raise AudioError(
                "model_id contains unsupported characters.", reason="invalid_arguments"
            )
        return value

    @staticmethod
    def _validate_text(text: str) -> str:
        if not isinstance(text, str) or not text.strip():
            raise AudioError("text is required.", reason="invalid_arguments")
        if len(text) > MAX_TEXT_CHARS:
            raise AudioError(
                f"text is {len(text)} characters; limit is {MAX_TEXT_CHARS} characters.",
                reason="invalid_arguments",
            )
        return text

    def _elevenlabs_request(
        self,
        text: str,
        *,
        voice_id: str | None = None,
        model_id: str | None = None,
        output_format: str = ELEVENLABS_OUTPUT_FORMAT,
        speed: float | None = None,
    ) -> bytes:
        key, _ = self._secret("elevenlabs_api_key", "ELEVENLABS_API_KEY")
        if not key:
            raise AudioError(
                "ElevenLabs API key not configured (set elevenlabs_api_key or ELEVENLABS_API_KEY).",
                reason="missing_key",
            )
        value = self._validate_text(text)
        voice = self._validate_voice(voice_id)
        model = self._validate_model(model_id)
        body: dict[str, Any] = {"text": value, "model_id": model}
        if speed is not None:
            try:
                rate = float(speed)
            except (TypeError, ValueError):
                rate = 1.0
            if 0.7 <= rate <= 1.2:
                body["voice_settings"] = {"speed": round(rate, 3)}
        url = (
            f"{ELEVENLABS_BASE}/{urllib.parse.quote(voice, safe='')}"
            f"?{urllib.parse.urlencode([('output_format', output_format)])}"
        )
        headers = {
            "xi-api-key": key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        raw = self._request(
            "elevenlabs",
            url,
            method="POST",
            headers=headers,
            body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            limit=MAX_SPEECH_BYTES,
            key=key,
        )
        if not isinstance(raw, (bytes, bytearray)):
            raise AudioError("elevenlabs: unexpected response type", reason="bad_upstream_response")
        data = bytes(raw)
        if not data:
            raise AudioError("elevenlabs: empty audio response", reason="bad_upstream_response")
        return data

    def _write_audio(self, path: Path, data: bytes) -> None:
        parent = path.parent
        self._policy_check("check_write", path)
        try:
            parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError as exc:
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
            raise AudioError(
                f"could not write audio file ({type(exc).__name__}).", reason="file_error"
            ) from None

    def _tool_output_path(self, filename: str | None) -> Path:
        audio_dir = self.audio_dir()
        if filename is not None and str(filename).strip():
            raw = str(filename).strip()
            if "/" in raw or "\\" in raw or raw in (".", "..") or ".." in Path(raw).parts:
                raise AudioError(
                    "output_path must be a filename inside the plugin audio directory, not a path.",
                    reason="invalid_arguments",
                )
            candidate = Path(raw)
            suffix = candidate.suffix.lower()
            if not suffix:
                candidate = candidate.with_name(candidate.name + ".mp3")
            elif suffix != ".mp3":
                raise AudioError(
                    "audio_speak writes MP3 only; use an .mp3 output filename.",
                    reason="invalid_arguments",
                )
            if not _FILENAME.fullmatch(candidate.name):
                raise AudioError(
                    "output_path filename contains unsupported characters.", reason="invalid_arguments"
                )
            path = audio_dir / candidate.name
            if path.exists():
                raise AudioError(
                    f"output file already exists: {candidate.name}", reason="file_exists"
                )
            return path
        stamp = datetime.fromtimestamp(self._clock(), tz=UTC).strftime("%Y%m%d-%H%M%S")
        for _ in range(10):
            name = f"speech-{stamp}-{uuid.uuid4().hex[:8]}.mp3"
            path = audio_dir / name
            if not path.exists():
                return path
        raise AudioError("could not allocate a unique output filename.", reason="file_exists")

    def speak(
        self,
        text: str,
        *,
        output_path: str | None = None,
        voice_id: str | None = None,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        value = self._validate_text(text)
        model = self._validate_model(model_id)
        voice = self._validate_voice(voice_id)
        path = self._tool_output_path(output_path)
        data = self._elevenlabs_request(
            value, voice_id=voice, model_id=model, output_format=ELEVENLABS_OUTPUT_FORMAT
        )
        self._write_audio(path, data)
        return {
            "ok": True,
            "provider": "elevenlabs-pro",
            "model_id": model,
            "voice_id": voice,
            "output_format": ELEVENLABS_OUTPUT_FORMAT,
            "path": str(path),
            "bytes": len(data),
            "characters": len(value),
        }

    def synthesize_to(
        self,
        text: str,
        output_path: str,
        *,
        voice: str | None = None,
        model: str | None = None,
        fmt: str = "mp3",
        speed: float | None = None,
    ) -> str:
        """Write synthesized speech to an explicit path (host TTS provider path)."""
        output_format, extension = resolve_tts_format(fmt)
        target = Path(output_path)
        if target.suffix.lower() != extension:
            target = target.with_suffix(extension)
        data = self._elevenlabs_request(
            text,
            voice_id=voice,
            model_id=model,
            output_format=output_format,
            speed=speed,
        )
        self._write_audio(target, data)
        return str(target)

    # -- status ------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        deepgram_key, deepgram_source = self._secret("deepgram_api_key", "DEEPGRAM_API_KEY")
        eleven_key, eleven_source = self._secret("elevenlabs_api_key", "ELEVENLABS_API_KEY")
        return {
            "ok": True,
            "plugin": "audio-pro",
            "version": "0.1.0",
            "providers": {
                "transcription": {
                    "provider": "deepgram",
                    "display_name": "Deepgram",
                    "registered_as": "deepgram",
                    "configured": bool(deepgram_key),
                    "key_source": deepgram_source,
                    "setting": "deepgram_api_key",
                    "env_var": "DEEPGRAM_API_KEY",
                    "model": self._deepgram_model(),
                    "endpoint": DEEPGRAM_URL,
                    "max_audio_bytes": self._max_audio_bytes(),
                },
                "tts": {
                    "provider": "elevenlabs-pro",
                    "display_name": "ElevenLabs",
                    "registered_as": "elevenlabs-pro",
                    "configured": bool(eleven_key),
                    "key_source": eleven_source,
                    "setting": "elevenlabs_api_key",
                    "env_var": "ELEVENLABS_API_KEY",
                    "model": self._elevenlabs_model(),
                    "voice_id": self._elevenlabs_voice(),
                    "endpoint": ELEVENLABS_BASE,
                    "output_format": ELEVENLABS_OUTPUT_FORMAT,
                    "max_text_chars": MAX_TEXT_CHARS,
                },
            },
            "settings": {
                "request_timeout_seconds": int(self._timeout()),
                "max_audio_bytes": self._max_audio_bytes(),
                "deepgram_model": self._deepgram_model(),
                "elevenlabs_model": self._elevenlabs_model(),
                "elevenlabs_voice_id": self._elevenlabs_voice(),
            },
            "notes": [
                "Use stt.provider: deepgram for Deepgram transcription and tts.provider: elevenlabs-pro for ElevenLabs speech.",
                "The built-in elevenlabs provider always wins, so this plugin registers its TTS provider as elevenlabs-pro.",
                "Keys are read from plugin settings or DEEPGRAM_API_KEY / ELEVENLABS_API_KEY and are never shown.",
                "ElevenLabs retired its default voices on 2026-12-31; set elevenlabs_voice_id to a voice from your own account.",
                "No telemetry, no subprocesses, no background work; audio is sent only to the selected provider.",
            ],
        }
