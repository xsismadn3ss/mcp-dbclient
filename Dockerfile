# mcp-dbclient MCP server (stdio transport).
# Used by Glama's automated introspection checks and by anyone who prefers containers.
FROM python:3.12-slim

# libodbc is required by pyodbc (SQL Server dialect) at runtime on Linux.
RUN apt-get update \
    && apt-get install -y --no-install-recommends unixodbc \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir mcp-dbclient==0.1.6

# The MCP server speaks over stdio; it needs no port and no database connections
# to start (connections are configured interactively with `dbclient add`).
CMD ["dbclient", "mcp"]
