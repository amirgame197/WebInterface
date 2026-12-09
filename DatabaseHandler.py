from pathlib import Path
import collections
import threading
import sqlite3
import json

DB_SPECS = {
    "{GLOBAL_SPEC}": {
        "tables": {
            "users": {
                "primary_key": "id",
                "columns": {
                    "id": "TEXT PRIMARY KEY",
                    "passhash": "TEXT DEFAULT NULL",
                },
                "bool_cols": set(),
                "row_defaults": {
                    "passhash": None,
                },
            },

            "logs": {
                "primary_key": "id",
                "columns": {
                    "id": "INTEGER PRIMARY KEY",
                    "date": "TEXT DEFAULT NULL",
                    "content": "TEXT DEFAULT ''",
                },
                "bool_cols": set(),
                "row_defaults": {
                    "date": None,
                    "content": "",
                },
            },
        },
    },
}

_DB_CONN_CACHE_MAX = 256
_DB_CACHE_SIZE = 20 * 1000 # # 20MB
_db_conn_cache = collections.OrderedDict()
_db_cache_lock = threading.Lock()

def get_spec(db_name):
    """User-editale function to get the spec of a database
    """
    return DB_SPECS.get(db_name, DB_SPECS["{GLOBAL_SPEC}.db"]) # ? The spec is static since the database name can be configured manually


def _get_table_spec(db_name, table):
    db_spec = get_spec(db_name)
    tables = db_spec.get("tables")

    # ? Support for a table-less schema
    if tables is None:
        if db_spec.get("table") == table:
            return db_spec
        raise ValueError(f"Unknown table for {db_name}: {table}")

    if table not in tables:
        raise ValueError(f"Unknown table for {db_name}: {table}")

    return tables[table]


def _quote_identifier(name):
    return '"' + name.replace('"', '""') + '"'


def _data_dir():
    base = Path(__file__).resolve().parent
    d = base / "Data"
    d.mkdir(exist_ok=True)
    return d


def _db_path(db_name):
    get_spec(db_name)
    return _data_dir() / db_name


def _configure_conn(conn):
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        pass
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    
    # ? Keep a reasonable cache
    conn.execute(f"PRAGMA cache_size = -{_DB_CACHE_SIZE};") # # Cache (negative => KB)
    conn.row_factory = sqlite3.Row


def get_db_connection(db_name):
    """Return the sqlite connection for the db_name. Will connect if not already
    """
    db_path = _db_path(db_name)
    db_key = str(db_path)

    with _db_cache_lock:
        if db_key in _db_conn_cache:
            conn = _db_conn_cache.pop(db_key)
            _db_conn_cache[db_key] = conn
            return conn

        conn = sqlite3.connect(db_key, timeout=30, check_same_thread=False)
        try:
            _configure_conn(conn)
        except Exception:
            conn.close()
            raise

        _db_conn_cache[db_key] = conn
        while len(_db_conn_cache) > _DB_CONN_CACHE_MAX:
            _, old_conn = _db_conn_cache.popitem(last=False)
            old_conn.close()

        return conn


def close_all_db_connections():
    """Graceful shutdown for all active database connections (trims WAL)
    """
    with _db_cache_lock:
        while _db_conn_cache:
            _, conn = _db_conn_cache.popitem()
            try:
                conn.close()
            except:
                pass


def _ensure_table(db_name, table):
    spec = _get_table_spec(db_name, table)
    columns = spec["columns"]
    primary_key = spec.get("primary_key", "id")

    if primary_key not in columns:
        raise ValueError(
            f"Primary key '{primary_key}' is not defined for {table}"
        )

    table_sql = _quote_identifier(table)
    primary_key_sql = _quote_identifier(primary_key)

    conn = get_db_connection(db_name)

    with conn:
        cur = conn.cursor()

        definitions = ", ".join(
            f"{_quote_identifier(name)} {definition}"
            for name, definition in columns.items()
        )

        cur.execute(
            f"CREATE TABLE IF NOT EXISTS {table_sql} ({definitions})"
        )

        cur.execute(f"PRAGMA table_info({table_sql})")
        table_info = cur.fetchall()

        existing_columns = {row[1] for row in table_info}

        # ? SQLite cannot add a primary key to an existing table using ALTER TABLE.
        if not any(
            row[1] == primary_key and row[5] > 0
            for row in table_info
        ):
            raise sqlite3.OperationalError(
                f"Table '{table}' does not have the configured "
                f"primary key '{primary_key}'. A table migration is required."
            )

        # ? Add newly configured non primary key columns to existing tables.
        for col, definition in columns.items():
            if col not in existing_columns:
                if "PRIMARY KEY" in definition.upper():
                    raise sqlite3.OperationalError(
                        f"Cannot add primary key column '{col}' "
                        f"to existing table '{table}'"
                    )

                cur.execute(
                    f"ALTER TABLE {table_sql} "
                    f"ADD COLUMN {_quote_identifier(col)} {definition}"
                )


def _ensure_row(db_name, table, row_id, initial_values=None):
    spec = _get_table_spec(db_name, table)
    primary_key = spec.get("primary_key", "id")

    _ensure_table(db_name, table)

    defaults = dict(spec.get("row_defaults", {}))
    defaults.pop(primary_key, None)

    if initial_values:
        defaults.update(
            {
                key: value
                for key, value in initial_values.items()
                if key != primary_key
            }
        )

    unknown_columns = set(defaults) - set(spec["columns"])
    if unknown_columns:
        raise ValueError(
            f"Invalid default columns for {table}: {unknown_columns}"
        )

    table_sql = _quote_identifier(table)
    primary_key_sql = _quote_identifier(primary_key)

    cols = [primary_key] + list(defaults.keys())
    vals = [row_id] + list(defaults.values())

    columns_sql = ", ".join(_quote_identifier(col) for col in cols)
    placeholders = ", ".join(["?"] * len(cols))

    conn = get_db_connection(db_name)
    with conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            INSERT INTO {table_sql} ({columns_sql})
            VALUES ({placeholders})
            ON CONFLICT ({primary_key_sql}) DO NOTHING
            """,
            vals,
        )


def _serialize_value(spec, key, value):
    if key in spec.get("bool_cols", set()):
        return 1 if bool(value) else 0

    if key in spec.get("blob_cols", set()):
        if not isinstance(value, (bytes, bytearray, memoryview)):
            raise ValueError(f"Value for {key} must be bytes-like")
        return bytes(value)

    if key in spec.get("list_cols", set()):
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"Value for {key} must be a list")
        return json.dumps(list(value))

    if value is None:
        return None

    return str(value)


def _decode_row(spec, row):
    if row is None:
        return {}

    data = dict(row)
    data.pop(spec.get("primary_key", "id"), None)

    for col in spec.get("bool_cols", set()):
        if col in data:
            data[col] = bool(data[col])

    for col in spec.get("list_cols", set()):
        if col in data:
            data[col] = json.loads(data[col] or "[]")

    return data


def _fetch_row_as_dict(db_name, table, row_id):
    spec = _get_table_spec(db_name, table)
    primary_key = spec.get("primary_key", "id")

    _ensure_table(db_name, table)

    conn = get_db_connection(db_name)
    conn.row_factory = sqlite3.Row

    with conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            SELECT *
            FROM {_quote_identifier(table)}
            WHERE {_quote_identifier(primary_key)} = ?
            """,
            (row_id,),
        )

        return _decode_row(spec, cur.fetchone())


def execute(db_name, args):
    """Custom sqlite execute just like conn.execute(...) but with automatic connection handling
    """
    conn = get_db_connection(db_name)

    with conn:
        cur = conn.cursor()
        return cur.execute(*args)


def get_db(db_name, table, row_id):
    """Return the db_name's row_id as a dict, from the specified table
    """
    return _fetch_row_as_dict(db_name, table, row_id)


def set_db(db_name, table, row_id, key, value):
    """Set the db_name's row_id's key to value, from the specified table
    """
    spec = _get_table_spec(db_name, table)
    primary_key = spec.get("primary_key", "id")

    if key == primary_key or key not in spec["columns"]:
        raise ValueError(f"Invalid key for {table}: {key}")

    to_store = _serialize_value(spec, key, value)

    # ? Insert the row, including the provided value, if it does not exist.
    _ensure_row(db_name, table, row_id, {key: to_store})

    conn = get_db_connection(db_name)

    with conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            UPDATE {_quote_identifier(table)}
            SET {_quote_identifier(key)} = ?
            WHERE {_quote_identifier(primary_key)} = ?
            """,
            (to_store, row_id),
        )


def set_db_row(db_name, table, row_id, kv_dict):
    """Get a kv_dict for db_name's row_id from table, and replace it with current row values in one shot
    """
    spec = _get_table_spec(db_name, table)
    primary_key = spec.get("primary_key", "id")

    if not isinstance(kv_dict, dict):
        raise ValueError(f"kv_dict for {table} must be a dict")

    cleaned = {}
    for key, value in kv_dict.items():
        if key == primary_key or key not in spec["columns"]:
            raise ValueError(f"Invalid key for {table}: {key}")
        cleaned[key] = _serialize_value(spec, key, value)

    if not cleaned:
        return

    _ensure_row(db_name, table, row_id, cleaned)

    assignments = ", ".join(
        f"{_quote_identifier(key)} = ?" for key in cleaned.keys()
    )
    values = list(cleaned.values()) + [row_id]

    conn = get_db_connection(db_name)
    with conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            UPDATE {_quote_identifier(table)}
            SET {assignments}
            WHERE {_quote_identifier(primary_key)} = ?
            """,
            values,
        )


def get_full_db(db_name, table):
    """Return the full db_name's table as a dict
    """
    spec = _get_table_spec(db_name, table)
    primary_key = spec.get("primary_key", "id")

    _ensure_table(db_name, table)

    conn = get_db_connection(db_name)
    conn.row_factory = sqlite3.Row

    with conn:
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {_quote_identifier(table)}")
        rows = cur.fetchall()

        out = {}

        for row in rows:
            row_id = row[primary_key]
            out[row_id] = _decode_row(spec, row)

        return out