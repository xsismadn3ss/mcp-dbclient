# mcp-dbclient

[![PyPI](https://img.shields.io/pypi/v/mcp-dbclient)](https://pypi.org/project/mcp-dbclient/)
[![Python](https://img.shields.io/pypi/pyversions/mcp-dbclient)](https://pypi.org/project/mcp-dbclient/)

Publicado en **PyPI**: https://pypi.org/project/mcp-dbclient/
Código fuente: https://github.com/xsismadn3ss/mcp-dbclient

Servidor **MCP local** + CLI interactivo para que un agente (OpenCode u otros arneses) consulte
bases de datos configuradas por ti **sin conocer jamás el usuario ni la contraseña**.

Tú configuras las credenciales una vez por terminal (`dbclient add`). El agente solo ve
**alias + tipo de motor** (`"db pruebas"`, `postgres`, …) y ejecuta consultas a través de las
tools del MCP. Las credenciales viven cifradas en tu máquina, en SQLite.

Soporta **PostgreSQL, MySQL, SQL Server, MongoDB y Redis**, en **Windows y Linux**.

## Instalación

**Requisito:** tener [uv](https://docs.astral.sh/uv/getting-started/installation/) instalado
(es un ejecutable único; también instala y administra Python ≥ 3.11 por ti). Tienes dos formas
de usar `mcp-dbclient`:

### A) Sin instalar nada: `uvx` bajo demanda (recomendado para MCP)

`uvx` descarga el paquete en un entorno efímero y lo ejecuta sin instalación global — ideal
para que OpenCode lo lance solo cuando tu sesión lo necesita (ver
[Configurar el MCP en OpenCode](#configurar-el-mcp-en-opencode)). La primera vez descarga
desde PyPI; después usa la caché de `uv`. El directorio de datos (conexiones y auditoría) es el
mismo de siempre, así que tus configuraciones persisten entre sesiones.

Compruébalo en terminal:

```bash
uvx mcp-dbclient --help
```

### B) Instalado como herramienta global

```bash
uv tool install mcp-dbclient   # deja `dbclient` y `mcp-dbclient` en tu PATH (o usa pipx)
```

En modo desarrollo, desde el clon del repo:

```bash
uv sync
uv run dbclient --help
```

### Requisito extra solo para SQL Server

SQL Server usa el driver ODBC de Microsoft (el programa lo detecta solo; no eliges driver):

- **Windows**: instala el *Microsoft ODBC Driver 18 for SQL Server* si no lo tienes.
- **Linux**: instala `unixodbc` y el paquete `msodbcsql18` de Microsoft
  (puede requerir agregar el repositorio de Microsoft a `apt`). Verifica con `odbcinst -q -d`.

## Uso rápido

```bash
dbclient add     # asistente: tipo de BD, alias y credenciales (con test de conexión y reintentos)
dbclient list    # conexiones guardadas (alias, tipo, estado) — nunca credenciales
dbclient list --test   # lo mismo, pero ping en vivo a cada servidor
dbclient remove  # eliminar una conexión (pide confirmación)

dbclient mcp                          # servidor MCP por stdio (para OpenCode y otros arneses locales)
dbclient mcp --transport http --port 8000   # servidor MCP por HTTP (streamable-http, solo local)
```

En `add`, para los motores relacionales solo ingresas **host, puerto, usuario, contraseña, base**
(el programa arma la URL internamente y codifica caracteres especiales). Para MongoDB y Redis
pegas su cadena de conexión nativa (`mongodb://…`, `redis://…`).

## Configurar el MCP en OpenCode

La forma recomendada es **`uvx`**: no instalas nada globalmente; OpenCode arranca el servidor
solo mientras la sesión lo necesita, en un entorno efímero creado por `uv` (la primera vez
descarga el paquete desde PyPI y luego reutiliza la caché; al cerrar la sesión también termina
el proceso). Solo necesitas tener [uv](https://docs.astral.sh/uv/getting-started/installation/)
instalado — sigue las instrucciones de esa página para tu sistema operativo.

En tu `opencode.json`:

```json
{
  "mcp": {
    "dbclient": {
      "type": "local",
      "command": ["uvx", "mcp-dbclient", "mcp"],
      "enabled": true
    }
  }
}
```

### Alternativa: con la herramienta instalada

Si hiciste la opción B (`uv tool install mcp-dbclient`), puedes apuntar directamente al binario:

```json
{
  "mcp": {
    "dbclient": {
      "type": "local",
      "command": ["dbclient", "mcp"],
      "enabled": true
    }
  }
}
```

Por HTTP (levanta el server aparte con `dbclient mcp --transport http`):

```json
{
  "mcp": {
    "dbclient": {
      "type": "remote",
      "url": "http://127.0.0.1:8000/mcp",
      "enabled": true
    }
  }
}
```

## Tools que ve el agente

| Tool | Parámetros | Qué hace |
|------|-----------|----------|
| `list` | `check?: bool` | Lista alias, tipo y estado. Con `check=true` pingea en vivo. |
| `query_options` | — | Formatos aceptados por motor, con ejemplos. |
| `query` | `alias`, `text_query`, `max_rows?` | Ejecuta **una** consulta (lectura o escritura) y devuelve el resultado. |
| `test_conn` | `alias` | Valida la conexión y devuelve su estado. |

Formatos de `query`:

- **Postgres / MySQL / SQL Server**: SQL en texto plano, una sola sentencia por llamada.
- **Redis**: un comando por llamada, p. ej. `GET usuario:1`.
- **MongoDB**: JSON como texto, p. ej.
  `{"collection":"usuarios","operation":"find","filter":{"activo":true},"limit":50}`
  (`insertOne`, `updateOne`, `deleteMany`, `aggregate`, etc. también soportados).

## Seguridad — qué garantiza y qué no

**Garantiza**

- El agente **nunca** recibe usuario, contraseña, host ni cadena de conexión: solo alias y tipo.
- Las credenciales se guardan **cifradas (Fernet)** en SQLite; la llave maestra vive en el
  **keyring del sistema operativo** (Credential Manager en Windows, Secret Service en Linux),
  nunca junto a la base de datos. Sin keyring disponible se puede usar la variable
  `DBCLIENT_MASTER_KEY`; si tampoco existe, el programa avisa explícitamente que guardará en
  texto plano (modo degradado) en vez de hacerlo en silencio.
- Los errores devueltos al agente pasan por un redactor que quita contraseñas/DSN.
- Cada operación queda en una auditoría local (`audit.jsonl`): alias, tipo, operación y filas
  afectadas — sin resultados ni secretos.

**No garantiza**

- **El agente puede escribir**: por diseño MVP las queries de escritura están permitidas. Usa un
  usuario de base de datos de **privilegio mínimo y dedicado** a esta herramienta; con un usuario
  administrador, una consulta equivocada del agente puede borrar datos. La auditoría ayuda a
  reconstruir qué pasó, no a impedirlo.
- El modo HTTP no tiene autenticación y bindea `127.0.0.1` por defecto: no lo expongas a la red.
- Si pierdes la llave maestra (keyring borrado / otra máquina), las conexiones cifradas no se
  recuperan: hay que volver a darlas de alta con `dbclient add`.

## Datos y configuración

| Sistema | Directorio de datos |
|---------|---------------------|
| Windows | `%LOCALAPPDATA%\mcp-dbclient\` |
| Linux | `~/.local/share/mcp-dbclient/` |

Contiene `connections.db` (SQLite) y `audit.jsonl`. Puedes forzarlo con la variable
`DBCLIENT_HOME` (útil en tests y entornos controlados).

## Desarrollo

```bash
uv sync --all-groups
uv run pytest -q            # unitarios + CLI + MCP (sin necesidad de BDs reales)
docker compose up -d        # BDs locales de prueba para integración manual (ver docker-compose.yml)
uv run dbclient mcp         # servidor en stdio
```

Credenciales de Docker de prueba (`docker-compose.yml`): `testuser/testpass`, bases `testdb`;
SQL Server `sa/Testpass1!`. Puertos locales `15432/13306/11433/17017/16379` para no chocar con
instalaciones locales.
