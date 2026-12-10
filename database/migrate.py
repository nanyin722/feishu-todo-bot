"""Explicit SQLite to PostgreSQL import without overwriting existing data."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3

from .postgres import PostgresDatabase


TABLE_COLUMNS = {
    'todos': ('id', 'chat_id', 'user_id', 'user_name', 'content', 'deadline',
              'created_at', 'reminded_daily', 'completed', 'completed_at',
              'assignee_id', 'assignee_name', 'sheet_deleted', 'spreadsheet_synced'),
    'reminder_config': ('id', 'chat_id', 'weekly_day', 'weekly_hour', 'weekly_minute',
                        'daily_hour', 'daily_minute', 'enabled', 'spreadsheet_token',
                        'spreadsheet_url', 'spreadsheet_sheet_id'),
}
DEFAULTS = {
    'reminded_daily': 0, 'completed': 0, 'sheet_deleted': 0, 'spreadsheet_synced': 1,
    'weekly_day': 1, 'weekly_hour': 9, 'weekly_minute': 0,
    'daily_hour': 9, 'daily_minute': 0, 'enabled': 1,
}


class SourceSnapshot(dict):
    def __init__(self):
        super().__init__()
        self.sequences = {}


def read_source(source_path):
    path = Path(source_path).resolve(strict=True)
    snapshot = SourceSnapshot()
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('BEGIN')
        for table, columns in TABLE_COLUMNS.items():
            rows = connection.execute(f'SELECT * FROM {table} ORDER BY id').fetchall()
            snapshot[table] = [tuple(dict(row).get(column, DEFAULTS.get(column))
                                     for column in columns) for row in rows]
        if connection.execute("SELECT name FROM sqlite_master WHERE name = 'sqlite_sequence'").fetchone():
            snapshot.sequences = {row['name']: row['seq'] for row in
                                  connection.execute('SELECT name, seq FROM sqlite_sequence')}
    if not any(snapshot.values()):
        raise ValueError('Source database is empty; no migration performed')
    return snapshot


def import_snapshot(target, snapshot):
    with target.get_connection() as connection:
        connection.execute('LOCK TABLE todos, reminder_config IN ACCESS EXCLUSIVE MODE')
        for table in TABLE_COLUMNS:
            if connection.execute(f'SELECT COUNT(*) AS count FROM {table}').fetchone()['count']:
                raise ValueError('Target database is not empty; refusing to overwrite existing data')
        for table, columns in TABLE_COLUMNS.items():
            placeholders = ', '.join('?' for column in columns)
            connection.executemany(
                f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
                snapshot[table]
            )
            count = connection.execute(f'SELECT COUNT(*) AS count FROM {table}').fetchone()['count']
            if count != len(snapshot[table]):
                raise ValueError('Imported row count mismatch; migration rolled back')
        for table in TABLE_COLUMNS:
            highest_id = max((row[0] for row in snapshot[table]), default=0)
            sequence = max(highest_id, getattr(snapshot, 'sequences', {}).get(table, 0))
            called = 'TRUE' if sequence > 0 else 'FALSE'
            connection.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), ?, {called})",
                (max(sequence, 1),)
            )
    return {table: len(rows) for table, rows in snapshot.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, help='Path to a backed-up SQLite database')
    parser.add_argument('--apply', action='store_true', help='Import into the empty DATABASE_URL target')
    args = parser.parse_args()
    try:
        snapshot = read_source(args.source)
        if not args.apply:
            print('Source verified:', {table: len(rows) for table, rows in snapshot.items()})
            print('Dry run only. No connection to PostgreSQL was made.')
            return 0
        location = os.environ.get('DATABASE_URL', '').strip()
        if not location.startswith(('postgresql://', 'postgres://')):
            raise ValueError('Set DATABASE_URL in the environment before importing')
        print('Import completed:', import_snapshot(PostgresDatabase(location), snapshot))
        return 0
    except Exception:
        print('Migration failed. Check source, empty target and database connectivity. No credentials are printed.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
