"""CLI interactivo dbclient: list / add / remove / mcp."""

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

app = typer.Typer(help="Configura conexiones y levanta el servidor MCP de bases de datos.")
console = Console(stderr=True)  # todo a stderr: stdout queda libre para el transporte MCP


def _banner() -> str:
    try:
        import pyfiglet

        return pyfiglet.figlet_format("dbclient", font="standard")
    except Exception:  # noqa: BLE001 - el banner nunca debe romper la ayuda
        return "dbclient"


# Degradado de verdes (colorama), una tinta por línea del figlet.
def _green_gradient():
    from colorama import Fore

    return (Fore.LIGHTGREEN_EX, Fore.GREEN, Fore.LIGHTGREEN_EX, Fore.GREEN, Fore.GREEN, Fore.GREEN)


def _colored_banner() -> str:
    """Figlet -> string interpolado línea por línea con códigos de colorama."""
    from colorama import Style, init

    init()  # en Windows habilita el procesamiento VT de ANSI; en pipes quita el color solo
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
    """Sin subcomando (o con --help): banner figlet + índice de comandos."""
    if show_help or ctx.invoked_subcommand is None:
        _print_banner()
        typer.echo(ctx.command.get_help(ctx))
        raise typer.Exit()


def _ensure_ready() -> None:
    get_storage()


@app.command("list")
def list_cmd(test: bool = typer.Option(False, "--test", help="Ping en vivo a cada conexión.")):
    """Listar conexiones guardadas (alias, tipo y estado)."""
    _ensure_ready()
    connections = get_storage().list_all()
    if not connections:
        console.print("No hay conexiones configuradas. Crea una con: dbclient add")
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

    table = Table(title="Conexiones guardadas")
    table.add_column("Alias")
    table.add_column("Tipo")
    table.add_column("Estado")
    table.add_column("Creada")
    for conn in connections:
        if conn.alias in statuses:
            ok, error = statuses[conn.alias]
            estado = "[green]ok[/green]" if ok else f"[red]falló[/red]{' — ' + error if error else ''}"
        else:
            estado = "[dim]sin probar[/dim]"
        table.add_row(conn.alias, conn.type.label, estado, conn.created_at[:10] if conn.created_at else "-")
    console.print(table)


def _prompt_relational(db_type: DbType) -> str:
    """Pide componentes y devuelve la URL SQLAlchemy construida."""
    if db_type is DbType.SQLSERVER:
        driver = recommend_sqlserver_driver()
        if driver is None:
            console.print(f"[bold yellow]{sqlserver_driver_help()}[/bold yellow]")
            raise typer.Abort()
        console.print(f"[dim]Driver ODBC detectado: {driver} (se usará automáticamente)[/dim]")
        if typer.confirm("¿Pegar una cadena de conexión completa (Server=…;Database=…;…)?", default=False):
            console.print("[dim]Pega la cadena; no se mostrará mientras escribes.[/dim]")
            raw = typer.prompt("Cadena de conexión", hide_input=True)
            try:
                url = build_url_from_ado_net(raw)
            except DbClientError as exc:
                console.print(f"[red]{exc.message}[/red]")
                raise typer.Abort() from exc
            return url.render_as_string(hide_password=False)

    host = typer.prompt("Host", default="localhost").strip()
    port = typer.prompt("Puerto", type=int, default=db_type.default_port or 5432)
    if not (1 <= port <= 65535):
        raise DbClientError("El puerto debe estar entre 1 y 65535.", kind="validation")
    username = typer.prompt("Usuario").strip()
    password = typer.prompt("Contraseña", hide_input=True, confirmation_prompt=True)
    if not password:
        console.print("[yellow]Sin contraseña: solo válido si el servidor usa autenticación de confianza/local.[/yellow]")
    database = typer.prompt("Base de datos").strip()
    extra_raw = typer.prompt(
        "Parámetros extra (clave=valor separados por ';', Enter para ninguno)",
        default="", show_default=False,
    )
    extra = parse_extra_params(extra_raw)
    if db_type is DbType.SQLSERVER and "trustservercertificate" not in {k.lower() for k in extra}:
        if typer.confirm(
            "¿Confiar en el certificado del servidor (TrustServerCertificate=yes)? "
            "Necesario en SQL Server local o con certificado autofirmado; sin esto la conexión falla por SSL.",
            default=False,
        ):
            extra["TrustServerCertificate"] = "yes"
    url = build_url(db_type, host, port, username, password, database, extra)
    # render-as igual que el URL de SQLAlchemy: oculta la contraseña en artefactos
    return url.render_as_string(hide_password=False)


def _prompt_dsn(db_type: DbType) -> str:
    hint = "mongodb://usuario:password@host:27017/nombre_db" if db_type is DbType.MONGODB \
        else "redis://usuario:password@host:6379/0"
    console.print(f"[dim]Pega la cadena de conexión, p. ej.: {hint}[/dim]")
    return typer.prompt("Cadena de conexión", hide_input=True).strip()


@app.command("add")
def add_cmd():
    """Añadir una conexión con asistente interactivo y test previo (con reintentos)."""
    _ensure_ready()
    storage = get_storage()

    db_type = DbType(click.prompt(
        "Tipo de base de datos",
        type=click.Choice([t.value for t in DbType]),
    ))
    alias = typer.prompt("Nombre de la conexión (alias, p. ej. 'db pruebas')").strip()
    if not alias:
        raise typer.BadParameter("El alias no puede estar vacío.")
    if storage.get(alias) is not None:
        raise typer.BadParameter(f"Ya existe una conexión con el alias '{alias}'.")

    console.print(
        "[yellow]Nota: esta conexión permitirá al agente leer Y ESCRIBIR en la base. "
        "Usa un usuario de privilegio mínimo y dedicado a esta herramienta.[/yellow]"
    )

    while True:
        dsn = _prompt_relational(db_type) if db_type.is_relational else _prompt_dsn(db_type)
        if not dsn:
            raise typer.BadParameter("La cadena de conexión no puede estar vacía.")

        console.print("Probando conexión...")
        result = asyncio.run(test_with_retry(get_driver(db_type), dsn))
        if result.ok:
            console.print(f"[green]Conexión OK en {result.latency_ms:.0f} ms.[/green]")
            break
        console.print(f"[red]La conexión falló ({result.error_kind}): {redact(result.error or '', dsn)}[/red]")
        if not typer.confirm("¿Volver a intentarlo con otros datos?", default=False):
            console.print("Abortado: no se guardó nada.")
            raise typer.Abort()

    conn_enc, encrypted = security.encrypt(dsn)
    if not encrypted:
        console.print(
            "[bold yellow]Modo degradado: la credencial se guardará SIN cifrar porque el "
            "keyring del sistema no está disponible.[/bold yellow]"
        )
    storage.add(alias, db_type, conn_enc, encrypted)
    storage.update_last_test(alias, True)  # el test de `add` acaba de pasar
    console.print(f"[green]Guardada: '{alias}' ({db_type.label}).[/green]")


@app.command("remove")
def remove_cmd(alias: str = typer.Argument(None, help="Alias a eliminar (si se omite, se lista para elegir).")):
    """Eliminar una conexión guardada."""
    _ensure_ready()
    storage = get_storage()
    connections = storage.list_all()
    if not connections:
        console.print("No hay conexiones configuradas.")
        return

    target: str | None = alias
    if target is None:
        table = Table(title="Conexiones")
        table.add_column("#")
        table.add_column("Alias")
        table.add_column("Tipo")
        for i, conn in enumerate(connections, 1):
            table.add_row(str(i), conn.alias, conn.type.label)
        console.print(table)
        choice = typer.prompt("Número de la conexión a eliminar", type=int)
        if not (1 <= choice <= len(connections)):
            raise typer.BadParameter("Número fuera de rango.")
        target = connections[choice - 1].alias

    existing = storage.get(target)
    if existing is None:
        raise typer.BadParameter(f"No existe una conexión con alias '{target}'.")
    if not typer.confirm(f"¿Eliminar '{existing.alias}' ({existing.type.label})?", default=False):
        console.print("Cancelado.")
        return
    storage.remove(existing.alias)
    console.print(f"[green]Eliminada: '{existing.alias}'.[/green]")


class Transport(str, Enum):
    stdio = "stdio"
    http = "http"


@app.command("mcp")
def mcp_cmd(
    transport: Transport = typer.Option(Transport.stdio, "--transport", help="Transporte del servidor MCP."),
    host: str = typer.Option("127.0.0.1", "--host", help="Host (solo aplica a http)."),
    port: int = typer.Option(8000, "--port", help="Puerto (solo aplica a http)."),
):
    """Iniciar el servidor MCP (stdio por defecto; http = streamable-http en local)."""
    _ensure_ready()
    print(f"Datos en: {data_dir()}", file=sys.stderr)
    if security.is_degraded():
        print("ADVERTENCIA: modo degradado (credenciales sin cifrar).", file=sys.stderr)
    from .mcp_server import run_server

    run_server(transport=transport.value, host=host, port=port)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
