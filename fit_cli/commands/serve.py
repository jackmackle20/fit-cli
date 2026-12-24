import logging
import os
from typing import Optional

import typer

from fit_cli.output import err_console, print_error

app = typer.Typer(help="Run personal MCP server (Streamable HTTP or stdio)")


def _env_int(name: str, default: int) -> int:
    val = os.environ.get(name, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name, "").strip().lower()
    if not val:
        return default
    return val in ("1", "true", "yes", "on")


@app.callback(invoke_without_command=True)
def serve(
    host: Optional[str] = typer.Option(
        None,
        "--host",
        help="Bind host (default: HOST env or 127.0.0.1)",
    ),
    port: Optional[int] = typer.Option(
        None,
        "--port",
        help="Bind port (default: PORT env or 8788)",
    ),
    transport: str = typer.Option(
        "http",
        "--transport",
        help="Transport: 'http' (Streamable HTTP at /mcp) or 'stdio' (local desktop clients)",
    ),
    public_url: Optional[str] = typer.Option(
        None,
        "--public-url",
        help="Public HTTPS base URL for OAuth metadata (default: FIT_MCP_PUBLIC_URL env)",
    ),
    sync_interval: Optional[int] = typer.Option(
        None,
        "--sync-interval",
        help="Background Garmin sync interval in minutes, 0 to disable (default: FIT_SYNC_INTERVAL_MINUTES or 60)",
    ),
    no_fit: Optional[bool] = typer.Option(
        None,
        "--no-fit",
        help="Skip downloading binary FIT files during background sync (default: FIT_SYNC_NO_FIT or false)",
    ),
    workers: int = typer.Option(
        4,
        "--workers",
        min=1,
        max=12,
        help="Concurrent workers for Garmin sync (default: 4)",
    ),
    no_auth: bool = typer.Option(
        False,
        "--no-auth",
        help="Disable HTTP auth (only allowed when binding to 127.0.0.1 / localhost)",
    ),
    db: Optional[str] = typer.Option(None, "--db", help="Path to SQLite DB"),
):
    """Run a personal MCP server over your local Garmin SQLite database."""
    try:
        import uvicorn
        from fit_cli.mcp_server import build_http_app, create_mcp_server
    except ImportError:
        print_error(
            'MCP dependencies are not installed. Install with: uv tool install --force "fit-cli[mcp]" '
            'or pip install "fit-cli[mcp]"'
        )
        return

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    interval = sync_interval if sync_interval is not None else _env_int("FIT_SYNC_INTERVAL_MINUTES", 60)
    skip_fit = no_fit if no_fit is not None else _env_bool("FIT_SYNC_NO_FIT", False)

    if transport == "stdio":
        # Local stdio mode: never write non-protocol text to stdout
        server, _, _ = create_mcp_server(
            db_path=db,
            sync_interval_minutes=interval,
            download_fits=not skip_fit,
            workers=workers,
        )
        server.run(transport="stdio")
        return

    if transport != "http":
        print_error(f"Unsupported transport '{transport}'. Use 'http' or 'stdio'.")
        return

    bind_host = (host or os.environ.get("HOST") or "127.0.0.1").strip()
    bind_port = port if port is not None else _env_int("PORT", 8788)
    resolved_public_url = (public_url or os.environ.get("FIT_MCP_PUBLIC_URL") or "").strip() or None

    password = os.environ.get("FIT_MCP_PASSWORD", "").strip() or None
    static_token = os.environ.get("FIT_MCP_TOKEN", "").strip() or None

    is_local = bind_host in ("127.0.0.1", "localhost", "::1")
    if no_auth and not is_local:
        print_error("--no-auth is only permitted when binding to 127.0.0.1 / localhost.")
        return

    if not no_auth and not password and not static_token:
        print_error(
            "Refusing to start HTTP MCP server without authentication.\n"
            "Set FIT_MCP_PASSWORD (for OAuth 2.1: ChatGPT, Gemini, Claude) and/or "
            "FIT_MCP_TOKEN (for Bearer auth: Meta Muse, scripts),\n"
            "or pass --no-auth on localhost only."
        )
        return

    if password and not is_local and not resolved_public_url:
        print_error(
            "FIT_MCP_PUBLIC_URL (e.g. https://fit.yourdomain.com) is required when "
            "FIT_MCP_PASSWORD OAuth is enabled on a public host."
        )
        return

    if not resolved_public_url:
        resolved_public_url = f"http://{bind_host}:{bind_port}"

    auth_modes = []
    if no_auth:
        auth_modes.append("disabled (localhost only)")
    else:
        if password:
            auth_modes.append("OAuth 2.1 (FIT_MCP_PASSWORD)")
        if static_token:
            auth_modes.append("Bearer (FIT_MCP_TOKEN)")

    err_console.print(f"[bold]fit-cli MCP server[/bold]")
    err_console.print(f"  Listen     : http://{bind_host}:{bind_port}/mcp")
    err_console.print(f"  Public URL : {resolved_public_url}/mcp")
    err_console.print(f"  Auth       : {', '.join(auth_modes)}")
    err_console.print(
        f"  Auto-sync  : {'disabled' if interval <= 0 else f'every {interval} min'}"
    )

    asgi_app = build_http_app(
        host=bind_host,
        db_path=db,
        public_url=resolved_public_url,
        password=None if no_auth else password,
        static_token=None if no_auth else static_token,
        sync_interval_minutes=interval,
        download_fits=not skip_fit,
        workers=workers,
    )

    uvicorn.run(
        asgi_app,
        host=bind_host,
        port=bind_port,
        proxy_headers=True,
        forwarded_allow_ips="*",
        log_level="info",
    )
