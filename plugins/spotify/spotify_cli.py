"""``eva spotify login|status|logout`` — sign-in state for the plugin's declared OAuth client.

Eva's OAuth service (the ``oauth:`` block in plugin.yaml) owns the browser sign-in, the stored
grant, refresh under a lock and the bearer on every API call; the plugin never receives a token.
This command saves the user's own Spotify developer-app client ID (``--client-id``), starts the
sign-in and prints the stored state.
"""

from __future__ import annotations

from hermes_sdk import CliContext, CliResult, OAuthError

CLIENT = "spotify"
CLIENT_ID_ENV = "EVA_SPOTIFY_CLIENT_ID"
REDIRECT_URI_ENV = "EVA_SPOTIFY_REDIRECT_URI"
# Deprecated Hermes-era spellings, adopted into the EVA_ names on the next login.
LEGACY_CLIENT_ID_ENV = "HERMES_SPOTIFY_CLIENT_ID"
LEGACY_REDIRECT_URI_ENV = "HERMES_SPOTIFY_REDIRECT_URI"

_CLIENT_ID_HELP = (
    "Spotify needs your own developer-app Client ID first.\n"
    "  1. Create an app at https://developer.spotify.com/dashboard\n"
    "     with redirect URI http://127.0.0.1:43827/spotify/callback\n"
    "  2. Run: eva spotify login --client-id <your-client-id>\n"
    "The Client ID is saved as EVA_SPOTIFY_CLIENT_ID in your profile's .env."
)


def _secret(services, name: str) -> str:
    try:
        return str(services.secrets.get(name) or "").strip()
    except Exception:
        return ""


def _adopt_legacy(ctx: CliContext, new: str, old: str) -> None:
    """Copy a deprecated HERMES_* value to its EVA_* name when the new one is unset."""
    services = ctx.services
    if _secret(services, new) or not _secret(services, old):
        return
    try:
        services.secrets.set(new, _secret(services, old))
    except Exception as exc:
        ctx.echo(f"Could not copy {old} to {new}: {exc}", style="warning")
        return
    ctx.echo(f"Copied {old} to {new}.")


def _login(ctx: CliContext, args: dict) -> CliResult:
    services = ctx.services
    client_id = str(args.get("client_id") or "").strip()
    if client_id:
        try:
            services.secrets.set(CLIENT_ID_ENV, client_id)
        except Exception as exc:  # admin pin, or a name Eva owns: say what happened, do not continue silently
            ctx.echo(f"Could not save {CLIENT_ID_ENV}: {exc}", style="warning")
        ctx.echo(f"Saved {CLIENT_ID_ENV} to {services.secrets.location()}.")
    _adopt_legacy(ctx, CLIENT_ID_ENV, LEGACY_CLIENT_ID_ENV)
    _adopt_legacy(ctx, REDIRECT_URI_ENV, LEGACY_REDIRECT_URI_ENV)
    if not _secret(services, CLIENT_ID_ENV):
        return CliResult(_CLIENT_ID_HELP, 1)
    redirect_uri = str(args.get("redirect_uri") or "").strip() or _secret(services, REDIRECT_URI_ENV) or None
    scope = str(args.get("scope") or "").strip()
    scopes = tuple(scope.split()) if scope else None
    timeout = args.get("timeout")
    try:
        status = services.oauth.sign_in(
            CLIENT,
            open_browser=not bool(args.get("no_browser")),
            timeout=float(timeout) if timeout is not None else None,
            redirect_uri=redirect_uri,
            scopes=scopes,
        )
    except OAuthError as exc:
        return CliResult(f"Spotify sign-in failed: {exc}", 1)
    if not status.signed_in:
        return CliResult(f"Spotify sign-in did not complete ({status.state}).", 1)
    return CliResult("Spotify: signed in.", 0)


def _status(ctx: CliContext) -> CliResult:
    status = ctx.services.oauth.status(CLIENT)
    lines = [f"spotify: {status.state}" + (" (signed in)" if status.signed_in else "")]
    if status.scopes:
        lines.append(f"  scopes: {' '.join(status.scopes)}")
    if status.expires_at:
        lines.append(f"  expires_at: {status.expires_at}")
    if status.refreshable:
        lines.append("  refreshable: yes")
    if status.revoked_reason:
        lines.append(f"  revoked: {status.revoked_reason}")
    return CliResult("\n".join(lines), 0)


def _logout(ctx: CliContext) -> CliResult:
    removed = ctx.services.oauth.sign_out(CLIENT)
    return CliResult("Logged out of Spotify." if removed else "No Spotify sign-in to remove.", 0)


def handle_cli(ctx: CliContext, args: dict) -> CliResult:
    action = str(args.get("action") or "login").strip().lower()
    if action == "login":
        return _login(ctx, args)
    if action == "status":
        return _status(ctx)
    return _logout(ctx)
