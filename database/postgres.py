"""PostgreSQL storage sharing task operations with the SQLite store."""
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from .db import Database


class PostgresConnection:
    def __init__(self, connection):
        self.connection = connection

    @staticmethod
    def translate(query):
        query = query.replace('?', '%s').replace(
            'date(deadline)', "NULLIF(SUBSTRING(deadline, 1, 10), '')"
        )
        if 'INSERT OR IGNORE INTO reminder_config' in query:
            query = query.replace('INSERT OR IGNORE', 'INSERT')
            query += ' ON CONFLICT (chat_id) DO NOTHING'
        return query

    @staticmethod
    def parameters(values):
        return tuple(int(value) if isinstance(value, bool) else value for value in values)

    def execute(self, query, parameters=()):
        return self.connection.execute(self.translate(query), self.parameters(parameters))

    def executemany(self, query, parameters):
        with self.connection.cursor() as cursor:
            cursor.executemany(self.translate(query), [self.parameters(row) for row in parameters])

    def cursor(self):
        return PostgresCursor(self.connection.cursor())


class PostgresCursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def execute(self, query, parameters=()):
        self.cursor.execute(PostgresConnection.translate(query),
                            PostgresConnection.parameters(parameters))
        return self

    @property
    def rowcount(self):
        return self.cursor.rowcount

    def fetchone(self):
        return self.cursor.fetchone()

    def fetchall(self):
        return self.cursor.fetchall()


class PostgresDatabase(Database):
    def __init__(self, database_url):
        self.database_url = database_url
        self.init_database()

    @contextmanager
    def get_connection(self):
        try:
            with psycopg.connect(self.database_url, row_factory=dict_row,
                                 connect_timeout=15) as connection:
                yield PostgresConnection(connection)
        except Exception:
            raise RuntimeError('PostgreSQL operation failed; check database configuration and connectivity') from None

    def init_database(self):
        with self.get_connection() as connection:
            connection.execute('''
                CREATE TABLE IF NOT EXISTS todos (
                    id BIGSERIAL PRIMARY KEY,
                    chat_id TEXT NOT NULL, user_id TEXT NOT NULL,
                    user_name TEXT, content TEXT NOT NULL, deadline TEXT NOT NULL,
                    created_at TEXT DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::TEXT,
                    reminded_daily INTEGER DEFAULT 0, completed INTEGER DEFAULT 0,
                    completed_at TEXT, assignee_id TEXT, assignee_name TEXT,
                    sheet_deleted INTEGER DEFAULT 0, spreadsheet_synced INTEGER DEFAULT 1
                )
            ''')
            connection.execute('''
                CREATE TABLE IF NOT EXISTS reminder_config (
                    id BIGSERIAL PRIMARY KEY, chat_id TEXT UNIQUE NOT NULL,
                    weekly_day INTEGER DEFAULT 1, weekly_hour INTEGER DEFAULT 9,
                    weekly_minute INTEGER DEFAULT 0, daily_hour INTEGER DEFAULT 9,
                    daily_minute INTEGER DEFAULT 0, enabled INTEGER DEFAULT 1,
                    spreadsheet_token TEXT, spreadsheet_url TEXT, spreadsheet_sheet_id TEXT
                )
            ''')
            for column in ('assignee_id TEXT', 'assignee_name TEXT',
                           'sheet_deleted INTEGER DEFAULT 0', 'spreadsheet_synced INTEGER DEFAULT 1'):
                connection.execute(f'ALTER TABLE todos ADD COLUMN IF NOT EXISTS {column}')
            for column in ('spreadsheet_token TEXT', 'spreadsheet_url TEXT', 'spreadsheet_sheet_id TEXT'):
                connection.execute(f'ALTER TABLE reminder_config ADD COLUMN IF NOT EXISTS {column}')
            connection.execute('CREATE INDEX IF NOT EXISTS idx_chat_deadline ON todos(chat_id, deadline)')
            connection.execute('CREATE INDEX IF NOT EXISTS idx_deadline_reminded ON todos(deadline, reminded_daily)')

    def add_todo(self, todo):
        with self.get_connection() as connection:
            row = connection.execute('''
                INSERT INTO todos (chat_id, user_id, user_name, content, deadline,
                                   assignee_id, assignee_name, spreadsheet_synced)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0) RETURNING id
            ''', (todo.chat_id, todo.user_id, todo.user_name, todo.content,
                  todo.deadline, todo.assignee_id, todo.assignee_name)).fetchone()
            return row['id']

    def save_reminder_config(self, config):
        with self.get_connection() as connection:
            connection.execute('''
                INSERT INTO reminder_config
                    (chat_id, weekly_day, weekly_hour, weekly_minute, daily_hour,
                     daily_minute, enabled, spreadsheet_token, spreadsheet_url, spreadsheet_sheet_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (chat_id) DO UPDATE SET
                    weekly_day = EXCLUDED.weekly_day, weekly_hour = EXCLUDED.weekly_hour,
                    weekly_minute = EXCLUDED.weekly_minute, daily_hour = EXCLUDED.daily_hour,
                    daily_minute = EXCLUDED.daily_minute, enabled = EXCLUDED.enabled,
                    spreadsheet_token = EXCLUDED.spreadsheet_token,
                    spreadsheet_url = EXCLUDED.spreadsheet_url,
                    spreadsheet_sheet_id = EXCLUDED.spreadsheet_sheet_id
            ''', (config.chat_id, config.weekly_day, config.weekly_hour,
                  config.weekly_minute, config.daily_hour, config.daily_minute,
                  config.enabled, config.spreadsheet_token, config.spreadsheet_url,
                  config.spreadsheet_sheet_id))
        return True
