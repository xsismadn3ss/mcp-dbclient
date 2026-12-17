"""Interactive dbclient CLI: list / add / remove / mcp."""

from __future__ import annotations

import asyncio
import sys
from enum import Enum

import click
import typer
from rich.console import Console
from rich.table import Table

from . import security
from .config import data_dir
from .drivers import get_driver
from .drivers.base import test_with_retry
from .drivers.relational import (
    build_url,
    build_url_from_ado_net,
    parse_extra_params,
    recommend_sqlserver_driver,
    sqlserver_driver_help,
)
from .models import DbClientError, DbType, redact
from .storage import get_storage

app = typer.Typer(help="Configure connections and start the database MCP server.")
console = Console(stderr=True)  # everything to stderr: stdout stays free for the MCP transport


def _banner() -> str:
    try:
        import pyfiglet

        return pyfiglet.figlet_format("dbclient", font="standard")
    except Exception:  # noqa: BLE001 - the banner must never break help output
        return "dbclient"


# Green gradient (colorama), one shade per figlet line.
def _green_gradient():
    from colorama import Fore

    return (Fore.LIGHTGREEN_EX, Fore.GREEN, Fore.LIGHTGREEN_EX, Fore.GREEN, Fore.GREEN, Fore.GREEN)


def _colored_banner() -> str:
    """Figlet -> string interpolated line by line with colorama codes."""
    from colorama import Style, init

    init()  # on Windows enables ANSI VT processing; strips color automatically on pipes
    gradient = _green_gradient()
    colored_lines = []
    for i, line in enumerate(_banner().splitlines()):
        if line.strip():
            color = gradient[min(i, len(gradient) - 1)]
            colored_lines.append(f"{Style.BRIGHT}{color}{line}{Style.RESET_ALL}")
        else:
            colored_lines.append(line)
    return "\n".join(colored_lines)


def _print_banner(file=None) -> None:
    text = _colored_banner()
    if file is None:
        typer.echo(text)
    else:
        print(text, file=file)


@app.callback(invoke_without_command=True)
def _root(
    ctx: typer.Context,
    show_help: bool = typer.Option(
        False, "--help", "-h", is_eager=True, help="Show this message and exit."
    ),
):
    """No subcommand (or --help): figlet banner + command index."""
    if show_help or ctx.invoked_subcommand is None:
        _print_banner()
        typer.echo(ctx.command.get_help(ctx))
        raise typer.Exit()


def _ensure_ready() -> None:
    get_storage()


@app.command("list")
def list_cmd(test: bool = typer.Option(False, "--test", help="Live-ping every connection.")):
    """List saved connections (alias, type and status)."""
    _ensure_ready()
    connections = get_storage().list_all()
    if not connections:
        console.print("No connections configured. Create one with: dbclient add")
        return

    statuses: dict[str, tuple[bool, str | None]] = {}
    if test:
        async def check_all():
            async def one(conn):
                try:
                    dsn = security.decrypt(conn.conn_enc, conn.encrypted)
                except DbClientError as exc:
                    return conn.alias, False, exc.message
                res = await get_driver(conn.type).test_connection(dsn)
                get_storage().update_last_test(conn.alias, res.ok)
                return conn.alias, res.ok, res.error

            return await asyncio.gather(*(one(c) for c in connections))

        for alias, ok, error in asyncio.run(check_all()):
            statuses[alias] = (ok, error)
    else:
        for conn in connections:
            if conn.last_test_ok is not None:
                statuses[conn.alias] = (conn.last_test_ok, None)

    table = Table(title="Saved connections")
    table.add_column("Alias")
    table.add_column("Type")
    table.add_column("Status")
    table.add_column("Created")
    for conn in connections:
        if conn.alias in statuses:
            ok, error = statuses[conn.alias]
            status = "[green]ok[/green]" if ok else f"[red]failed[/red]{' — ' + error if error else ''}"
        else:
            status = "[dim]untested[/dim]"
        table.add_row(conn.alias, conn.type.label, status, conn.created_at[:10] if conn.created_at else "-")
    console.print(table)


def _prompt_relational(db_type: DbType) -> str:
    """Prompt for components and return the built SQLAlchemy URL."""
    if db_type is DbType.SQLSERVER:
        driver = recommend_sqlserver_driver()
        if driver is None:
            console.print(f"[bold yellow]{sqlserver_driver_help()}[/bold yellow]")
            raise typer.Abort()
        console.print(f"[dim]Detected ODBC driver: {driver} (will be used automatically)[/dim]")
        if typer.confirm("Paste a complete connection string (Server=…;Database=…;…)?", default=False):
            console.print("[dim]Paste the string; it will not be shown while you type.[/dim]")
            raw = typer.prompt("Connection string", hide_input=True)
            try:
                url = build_url_from_ado_net(raw)
            except DbClientError as exc:
                console.print(f"[red]{exc.message}[/red]")
                raise typer.Abort() from exc
            return url.render_as_string(hide_password=False)

    host = typer.prompt("Host", default="localhost").strip()
    port = typer.prompt("Port", type=int, default=db_type.default_port or 5432)
    if not (1 <= port <= 65535):
        raise DbClientError("Port must be between 1 and 65535.", kind="validation")
    username = typer.prompt("Username").strip()
    password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
    if not password:
        console.print("[yellow]No password: only valid if the server uses trusted/local authentication.[/yellow]")
    database = typer.prompt("Database").strip()
    extra_raw = typer.prompt(
        "Extra parameters (key=value separated by ';', Enter for none)",
        default="", show_default=False,
    )
    extra = parse_extra_params(extra_raw)
    if db_type is DbType.SQLSERVER and "trustservercertificate" not in {k.lower() for k in extra}:
        if typer.confirm(
            "Trust the server certificate (TrustServerCertificate=yes)? "
            "Required for local SQL Server or self-signed certificates; without it the connection fails with an SSL error.",
            default=False,
        ):
            extra["TrustServerCertificate"] = "yes"
    url = build_url(db_type, host, port, username, password, database, extra)
    # render_as_string(hide_password=False): the password stays hidden in artifacts/logs
    return url.render_as_string(hide_password=False)


def _prompt_dsn(db_type: DbType) -> str:
    hint = "mongodb://user:password@host:27017/db_name" if db_type is DbType.MONGODB \
        else "redis://user:password@host:6379/0"
    console.print(f"[dim]Paste the connection string, e.g.: {hint}[/dim]")
    return typer.prompt("Connection string", hide_input=True).strip()


@app.command("add")
def add_cmd():
    """Add a connection with an interactive wizard and a connection test (with retries)."""
    _ensure_ready()
    storage = get_storage()

    db_type = DbType(click.prompt(
        "Database type",
        type=click.Choice([t.value for t in DbType]),
    ))
    alias = typer.prompt("Connection name (alias, e.g. 'test db')").strip()
    if not alias:
        raise typer.BadParameter("Alias cannot be empty.")
    if storage.get(alias) is not None:
        raise typer.BadParameter(f"A connection with alias '{alias}' already exists.")

    console.print(
        "[yellow]Note: this connection will let the agent READ AND WRITE to the database. "
        "Use a least-privilege database user dedicated to this tool.[/yellow]"
    )

    while True:
        dsn = _prompt_relational(db_type) if db_type.is_relational else _prompt_dsn(db_type)
        if not dsn:
            raise typer.BadParameter("Connection string cannot be empty.")

        console.print("Testing connection...")
        result = asyncio.run(test_with_retry(get_driver(db_type), dsn))
        if result.ok:
            console.print(f"[green]Connection OK in {result.latency_ms:.0f} ms.[/green]")
            break
        console.print(f"[red]Connection failed ({result.error_kind}): {redact(result.error or '', dsn)}[/red]")
        if not typer.confirm("Try again with different details?", default=False):
            console.print("Aborted: nothing was saved.")
            raise typer.Abort()

    conn_enc, encrypted = security.encrypt(dsn)
    if not encrypted:
        console.print(
            "[bold yellow]Degraded mode: the credential will be saved UNENCRYPTED because the "
            "system keyring is not available.[/bold yellow]"
        )
    storage.add(alias, db_type, conn_enc, encrypted)
    storage.update_last_test(alias, True)  # the `add` test just passed
    console.print(f"[green]Saved: '{alias}' ({db_type.label}).[/green]")


@app.command("remove")
def remove_cmd(alias: str = typer.Argument(None, help="Alias to remove (if omitted, list connections to pick one).")):
    """Remove a saved connection."""
    _ensure_ready()
    storage = get_storage()
    connections = storage.list_all()
    if not connections:
        console.print("No connections configured.")
        return

    target: str | None = alias
    if target is None:
        table = Table(title="Connections")
        table.add_column("#")
        table.add_column("Alias")
        table.add_column("Type")
        for i, conn in enumerate(connections, 1):
            table.add_row(str(i), conn.alias, conn.type.label)
        console.print(table)
        choice = typer.prompt("Number of the connection to remove", type=int)
        if not (1 <= choice <= len(connections)):
            raise typer.BadParameter("Number out of range.")
        target = connections[choice - 1].alias

    existing = storage.get(target)
    if existing is None:
        raise typer.BadParameter(f"No connection with alias '{target}' exists.")
    if not typer.confirm(f"Delete '{existing.alias}' ({existing.type.label})?", default=False):
        console.print("Cancelled.")
        return
    storage.remove(existing.alias)
    console.print(f"[green]Deleted: '{existing.alias}'.[/green]")


class Transport(str, Enum):
    stdio = "stdio"
    http = "http"


@app.command("mcp")
def mcp_cmd(
    transport: Transport = typer.Option(Transport.stdio, "--transport", help="MCP server transport."),
    host: str = typer.Option("127.0.0.1", "--host", help="Host (http only)."),
    port: int = typer.Option(8000, "--port", help="Port (http only)."),
):
    """Start the MCP server (stdio by default; http = local streamable-http)."""
    _ensure_ready()
    print(f"Data directory: {data_dir()}", file=sys.stderr)
    if security.is_degraded():
        print("WARNING: degraded mode (credentials stored unencrypted).", file=sys.stderr)
    from .mcp_server import run_server

    run_server(transport=transport.value, host=host, port=port)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
