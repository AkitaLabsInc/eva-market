"""SMTP delivery of minutes with Markdown/PDF attachments.

Configuration lives in plugin settings (``smtp_host``, ``smtp_port``,
``smtp_user``, ``smtp_from``, ``smtp_use_tls``, ``smtp_use_ssl``,
``smtp_timeout_seconds``) with optional ``EVA_MINUTES_SMTP_*`` environment
fallbacks for host/port/user/from; the password is read only from Eva's
declared secret ``EVA_MINUTES_SMTP_PASSWORD`` through ``services.secrets``.
Error messages name the setting or secret to fix and never include the password.
"""

from __future__ import annotations

import os
import re
import smtplib
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

from . import conf
from .doc import minutes_to_blocks, markdown_to_blocks, render_markdown
from .errors import MinutesError
from .model import load_minutes
from .pdf import render_pdf

__all__ = [
    "SMTP_PASSWORD_ENV",
    "SmtpConfig",
    "build_email",
    "parse_recipients",
    "resolve_smtp_config",
    "send_minutes_email",
    "send_via_smtp",
]

SMTP_PASSWORD_ENV = "EVA_MINUTES_SMTP_PASSWORD"

_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    user: str
    password: str | None
    sender: str
    use_tls: bool
    use_ssl: bool
    timeout: float

    @property
    def security(self) -> str:
        if self.use_ssl:
            return "ssl"
        if self.use_tls:
            return "starttls"
        return "none"


def _env_or_setting(services: Any, setting_key: str, env_name: str, default: str = "") -> str:
    value = conf.get_str(services, setting_key, "")
    if value:
        return value
    env_value = os.environ.get(env_name)
    if env_value:
        return env_value.strip()
    return default


def resolve_smtp_config(services: Any) -> SmtpConfig:
    """Resolve SMTP settings + secret; raise MinutesError naming what is missing."""
    host = _env_or_setting(services, "smtp_host", "EVA_MINUTES_SMTP_HOST")
    if not host:
        raise MinutesError(
            "SMTP is not configured: set the `smtp_host` plugin setting (for example "
            "`eva config set --force plugins.entries.minutes.settings.smtp_host smtp.example.com`).",
            "smtp_not_configured",
        )
    if any(ch.isspace() for ch in host):
        raise MinutesError("`smtp_host` must be a hostname without spaces.", "smtp_not_configured")

    port = conf.get_int(services, "smtp_port", 0)
    if not port:
        env_port = os.environ.get("EVA_MINUTES_SMTP_PORT", "").strip()
        if env_port:
            try:
                port = int(env_port)
            except ValueError as exc:
                raise MinutesError("EVA_MINUTES_SMTP_PORT must be an integer port.", "smtp_not_configured") from exc
    if not port:
        port = 587
    if not 1 <= port <= 65535:
        raise MinutesError("`smtp_port` must be between 1 and 65535.", "smtp_not_configured")

    sender = _env_or_setting(services, "smtp_from", "EVA_MINUTES_SMTP_FROM")
    if not sender:
        raise MinutesError(
            "SMTP sender is not configured: set the `smtp_from` plugin setting to the From address.",
            "smtp_not_configured",
        )
    if not _EMAIL_RE.match(sender) or any(ch in sender for ch in "\r\n"):
        raise MinutesError("`smtp_from` must be a plain email address.", "smtp_not_configured")

    user = _env_or_setting(services, "smtp_user", "EVA_MINUTES_SMTP_USER")
    password: str | None = None
    if user:
        password = services.secrets.get(SMTP_PASSWORD_ENV)
        if not password:
            raise MinutesError(
                "SMTP password is missing: save EVA_MINUTES_SMTP_PASSWORD in the profile's .env "
                "secrets file (or clear smtp_user to use a relay without authentication).",
                "smtp_not_configured",
            )

    use_ssl = conf.get_bool(services, "smtp_use_ssl", False)
    use_tls = conf.get_bool(services, "smtp_use_tls", True)
    timeout = conf.get_int(services, "smtp_timeout_seconds", 30)
    if not 5 <= timeout <= 120:
        raise MinutesError("`smtp_timeout_seconds` must be between 5 and 120.", "smtp_not_configured")
    return SmtpConfig(
        host=host,
        port=port,
        user=user,
        password=password,
        sender=sender,
        use_tls=bool(use_tls),
        use_ssl=bool(use_ssl),
        timeout=float(timeout),
    )


def parse_recipients(value: Any, field: str = "to") -> list[str]:
    """Normalise a recipient list (list or comma/semicolon text) and validate addresses."""
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = re.split(r"[,;\n]+", value)
    elif isinstance(value, (list, tuple)):
        raw_items = []
        for item in value:
            if not isinstance(item, str):
                raise MinutesError(f"{field} entries must be email address strings.", "invalid_arguments")
            raw_items.extend(re.split(r"[,;\n]+", item))
    else:
        raise MinutesError(f"{field} must be a list of email addresses or comma-separated text.", "invalid_arguments")
    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        address = raw.strip()
        if not address:
            continue
        if any(ch in address for ch in "\r\n") or not _EMAIL_RE.match(address):
            raise MinutesError(f"{field} contains an invalid email address: {address!r}.", "invalid_arguments")
        key = address.lower()
        if key not in seen:
            seen.add(key)
            result.append(address)
    return result


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return slug[:48] or "minutes"


def build_email(
    *,
    config: SmtpConfig,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    subject: str,
    body: str,
    markdown_bytes: bytes | None,
    pdf_bytes: bytes | None,
    title: str,
) -> tuple[EmailMessage, list[str]]:
    """Build the MIME message and return it with the SMTP envelope recipients."""
    subject_clean = re.sub(r"[\r\n]+", " ", subject or "").strip()
    if not subject_clean:
        subject_clean = f"Minutes: {title}"
    message = EmailMessage()
    message["Subject"] = subject_clean[:250]
    message["From"] = config.sender
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Date"] = formatdate(localtime=False)
    domain = config.sender.split("@", 1)[1] if "@" in config.sender else None
    try:
        message["Message-ID"] = make_msgid(domain=domain)
    except Exception:  # noqa: BLE001 - Message-ID is optional
        pass
    message.set_content(body)
    base = _slug(title)
    if markdown_bytes is not None:
        message.add_attachment(
            markdown_bytes,
            maintype="text",
            subtype="markdown",
            filename=f"minutes-{base}.md",
        )
    if pdf_bytes is not None:
        message.add_attachment(
            pdf_bytes,
            maintype="application",
            subtype="pdf",
            filename=f"minutes-{base}.pdf",
        )
    recipients = list(to) + list(cc) + list(bcc)
    return message, recipients


def _scrub(text: str, password: str | None) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if password:
        cleaned = cleaned.replace(password, "[redacted]")
    if len(cleaned) > 240:
        cleaned = cleaned[:237].rstrip() + "…"
    return cleaned


def send_via_smtp(config: SmtpConfig, message: EmailMessage, recipients: list[str]) -> list[str]:
    """Connect, optionally STARTTLS/SSL, authenticate and send. Returns refused addresses."""
    context = ssl.create_default_context()
    client: Any = None
    try:
        if config.use_ssl:
            client = smtplib.SMTP_SSL(config.host, config.port, timeout=config.timeout, context=context)
        else:
            client = smtplib.SMTP(config.host, config.port, timeout=config.timeout)
        try:
            client.ehlo()
        except smtplib.SMTPException:
            pass
        if config.use_tls and not config.use_ssl:
            client.starttls(context=context)
            try:
                client.ehlo()
            except smtplib.SMTPException:
                pass
        if config.user:
            client.login(config.user, config.password or "")
        refused = client.send_message(message, from_addr=config.sender, to_addrs=recipients)
        if refused:
            if isinstance(refused, Mapping):
                return sorted(str(key) for key in refused)
            return [str(item) for item in refused]
        return []
    finally:
        if client is not None:
            try:
                client.quit()
            except Exception:  # noqa: BLE001 - best effort close
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass


def send_minutes_email(
    services: Any,
    *,
    minutes: Any = None,
    markdown: str | None = None,
    to: Any = None,
    cc: Any = None,
    bcc: Any = None,
    subject: str | None = None,
    body: str | None = None,
    attach_markdown: bool = True,
    attach_pdf: bool = True,
) -> dict[str, Any]:
    """Render minutes and send them via SMTP; returns a delivery summary (never the password)."""
    if minutes is not None and markdown is not None:
        raise MinutesError("Give either minutes or markdown, not both.", "invalid_arguments")
    if minutes is None and (markdown is None or not str(markdown).strip()):
        raise MinutesError("Give minutes (JSON/YAML) or markdown text.", "invalid_arguments")
    to_list = parse_recipients(to, "to")
    if not to_list:
        raise MinutesError("At least one recipient is required in `to`.", "invalid_arguments")
    cc_list = parse_recipients(cc, "cc")
    bcc_list = parse_recipients(bcc, "bcc")

    config = resolve_smtp_config(services)

    page_size = conf.get_str(services, "pdf_page_size", "A4")
    if page_size.lower() not in {"a4", "letter"}:
        page_size = "A4"
    page_size = "Letter" if page_size.lower() == "letter" else "A4"
    font_size = conf.get_float(services, "pdf_font_size", 10.5)
    if not 6.0 <= font_size <= 24.0:
        font_size = 10.5
    margin = conf.get_float(services, "pdf_margin_points", 54.0)
    if not 20.0 <= margin <= 120.0:
        margin = 54.0

    if minutes is not None:
        resolved = load_minutes(minutes)
        title = str(resolved.get("title") or "Minutes")
        markdown_text = render_markdown(resolved)
        blocks = minutes_to_blocks(resolved)
        created = str(resolved.get("generated_at") or "")
        event = resolved.get("event") or {}
        when = event.get("when")
        summary = str(resolved.get("summary") or "").strip()
        default_body = (
            f"Hello,\n\nPlease find the minutes for {title}"
            + (f" ({when})" if when else "")
            + (" attached.\n\nSummary:\n" if (attach_markdown or attach_pdf) else " below.\n\n---\n\n")
            + (summary if (attach_markdown or attach_pdf) else markdown_text)
            + ("\n\nGenerated by Eva Minutes.\n" if (attach_markdown or attach_pdf) else "\n")
        )
    else:
        markdown_text = str(markdown)
        match = re.search(r"^#\s+(.+)$", markdown_text, re.MULTILINE)
        title = match.group(1).strip() if match else "Minutes"
        blocks = markdown_to_blocks(markdown_text)
        created = None
        default_body = (
            f"Hello,\n\nPlease find the minutes for {title} attached.\n\n"
            f"---\n\n{markdown_text}\n"
        )

    markdown_bytes = markdown_text.encode("utf-8") if attach_markdown else None
    pdf_bytes = None
    if attach_pdf:
        pdf_bytes = render_pdf(
            blocks,
            title=title,
            page_size=page_size,
            font_size=font_size,
            margin=margin,
            created=created or None,
        )

    message_subject = subject if subject and str(subject).strip() else f"Minutes: {title}"
    if any(ch in message_subject for ch in "\r\n"):
        raise MinutesError("subject must be a single line.", "invalid_arguments")
    message_body = body if body is not None and str(body).strip() else default_body
    message, recipients = build_email(
        config=config,
        to=to_list,
        cc=cc_list,
        bcc=bcc_list,
        subject=message_subject,
        body=message_body,
        markdown_bytes=markdown_bytes,
        pdf_bytes=pdf_bytes,
        title=title,
    )

    try:
        refused = send_via_smtp(config, message, recipients)
    except MinutesError:
        raise
    except smtplib.SMTPAuthenticationError as exc:
        raise MinutesError(
            f"SMTP authentication failed for {config.user or 'the configured user'} at "
            f"{config.host}:{config.port}: check `smtp_user` and {SMTP_PASSWORD_ENV}.",
            "smtp_auth_failed",
        ) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        addresses = ", ".join(sorted(str(key) for key in (exc.recipients or {})))
        raise MinutesError(f"SMTP server refused recipient(s): {addresses or 'unknown'}.", "smtp_failed") from exc
    except smtplib.SMTPNotSupportedError as exc:
        raise MinutesError(
            f"SMTP server {config.host}:{config.port} does not support STARTTLS: set "
            "`smtp_use_tls` false, or `smtp_use_ssl` true if the server uses implicit TLS.",
            "smtp_failed",
        ) from exc
    except (smtplib.SMTPException, OSError, TimeoutError) as exc:
        detail = _scrub(str(exc), config.password)
        raise MinutesError(
            f"SMTP send to {config.host}:{config.port} failed ({type(exc).__name__}"
            + (f": {detail}" if detail else "")
            + ").",
            "smtp_failed",
        ) from exc
    if refused:
        raise MinutesError(
            f"SMTP server refused recipient(s): {', '.join(refused)}.", "smtp_failed"
        )

    attachments = []
    if markdown_bytes is not None:
        attachments.append(
            {
                "filename": f"minutes-{_slug(title)}.md",
                "content_type": "text/markdown",
                "size_bytes": len(markdown_bytes),
            }
        )
    if pdf_bytes is not None:
        attachments.append(
            {
                "filename": f"minutes-{_slug(title)}.pdf",
                "content_type": "application/pdf",
                "size_bytes": len(pdf_bytes),
            }
        )
    return {
        "sent": True,
        "subject": str(message["Subject"]),
        "from": config.sender,
        "to": to_list,
        "cc": cc_list,
        "bcc": bcc_list,
        "recipient_count": len(recipients),
        "message_id": str(message.get("Message-ID") or ""),
        "attachments": attachments,
        "smtp": {
            "host": config.host,
            "port": config.port,
            "security": config.security,
            "authenticated": bool(config.user),
            "timeout_seconds": config.timeout,
        },
        "title": title,
        "size_bytes": len(message.as_bytes()),
        "disclosure": (
            "Email was sent through the configured SMTP server to the addresses you supplied, "
            "with the minutes attached. The SMTP password is read from EVA_MINUTES_SMTP_PASSWORD "
            "and is never included in results or error messages. Not legal advice."
        ),
    }
