"""Fast filename lookup via the Windows Search index.

Rather than building and maintaining our own path snapshot, this queries the
index the OS already maintains (the Search.CollatorDSO OLE DB provider, the
same one File Explorer's search box uses). Results are only ever as stale as
whatever the Windows Search service has indexed, which is generally seconds
to minutes behind disk changes and requires nothing from us to keep in sync.
"""

from __future__ import annotations

_MAX_RESULTS = 50


def _escape_like(value: str) -> str:
    """Escape a value for embedding inside a single-quoted SQL LIKE literal."""
    return value.replace("'", "''")


def _run_query(sql: str) -> list[dict]:
    """Execute *sql* against the Windows Search index and return raw rows.

    Split out from find() so tests can substitute canned rows instead of
    depending on a real, populated Windows Search service.
    """
    import win32com.client

    conn = win32com.client.Dispatch("ADODB.Connection")
    conn.Open("Provider=Search.CollatorDSO;EXTENDED PROPERTIES='Application=Windows'")
    try:
        rs = win32com.client.Dispatch("ADODB.Recordset")
        rs.Open(sql, conn)
        rows = []
        while not rs.EOF:
            rows.append(
                {
                    "path": rs.Fields.Item("System.ItemPathDisplay").Value,
                    "name": rs.Fields.Item("System.ItemNameDisplay").Value,
                    "size": rs.Fields.Item("System.Size").Value,
                    "is_dir": rs.Fields.Item("System.ItemType").Value == "Directory",
                }
            )
            rs.MoveNext()
        rs.Close()
        return rows
    finally:
        conn.Close()


def find(query: str, limit: int = 20, kind: str = "any") -> list[dict]:
    """Search the index for files/folders whose name contains *query*.

    kind: "file", "folder", or "any" (default). Results are sorted by path
    length (shortest first) as a cheap relevance proxy: the real install of
    something is usually a short path, not a copy three folders deep inside
    node_modules or a backup.

    Returns [{"path", "name", "type": "file"|"dir", "size": int | None}, ...].
    Raises RuntimeError with an actionable message if the index is
    unavailable (service disabled, or a Windows SKU without it).
    """
    query = query.strip()
    if not query:
        return []
    limit = max(1, min(int(limit), _MAX_RESULTS))

    type_clause = ""
    if kind == "file":
        type_clause = "AND System.ItemType <> 'Directory' "
    elif kind == "folder":
        type_clause = "AND System.ItemType = 'Directory' "

    # Overfetch, then sort+trim in Python: keeps the SQL simple and avoids
    # depending on this provider's (limited) ORDER BY support.
    sql = (
        f"SELECT TOP {limit * 3} System.ItemPathDisplay, System.ItemNameDisplay, "
        "System.Size, System.ItemType FROM SystemIndex "
        f"WHERE System.FileName LIKE '%{_escape_like(query)}%' {type_clause}"
    )

    try:
        rows = _run_query(sql)
    except Exception as e:
        raise RuntimeError(
            f"Windows Search index is unavailable ({e}). Fall back to run_shell "
            "with a targeted Get-ChildItem -Recurse instead."
        ) from None

    rows.sort(key=lambda r: len(str(r["path"] or "")))
    return [
        {
            "path": row["path"],
            "name": row["name"],
            "type": "dir" if row["is_dir"] else "file",
            "size": int(row["size"]) if row["size"] not in (None, "") else None,
        }
        for row in rows[:limit]
    ]
