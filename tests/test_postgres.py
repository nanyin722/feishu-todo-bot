from datetime import date
import os
import runpy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from database.db import Database
from database.migrate import import_snapshot, read_source, TABLE_COLUMNS
from database.models import Todo, ReminderConfig
from database.postgres import PostgresDatabase
from database.storage import create_database


class PostgresTests(unittest.TestCase):
    def setUp(self):
        self.driver = MagicMock()
        self.driver.__enter__.return_value = self.driver
        self.connect = patch('database.postgres.psycopg.connect', return_value=self.driver)
        self.connect.start()
        self.addCleanup(self.connect.stop)
        self.database = PostgresDatabase('postgresql://test:secret@localhost/test?sslmode=require')
        self.driver.reset_mock()

    def test_factory_selects_postgres_and_never_falls_back(self):
        self.assertIsInstance(create_database('postgresql://localhost/test'), PostgresDatabase)
        self.assertIsInstance(create_database('postgres://localhost/test'), PostgresDatabase)
        with patch('database.postgres.psycopg.connect', side_effect=Exception('password=secret')):
            with self.assertRaises(RuntimeError) as error:
                create_database('postgresql://localhost/test')
            self.assertNotIn('secret', str(error.exception))

    def test_factory_rejects_unsupported_scheme(self):
        with self.assertRaises(ValueError):
            create_database('mysql://localhost/test')

    def test_schema_and_migrations_use_postgres_types(self):
        self.database.init_database()
        queries = ' '.join(call.args[0] for call in self.driver.execute.call_args_list)
        self.assertIn('BIGSERIAL', queries)
        self.assertIn('ADD COLUMN IF NOT EXISTS', queries)
        self.assertNotIn('AUTOINCREMENT', queries)
        self.assertNotIn('PRAGMA', queries)

    def test_insert_uses_bound_values_and_returns_id(self):
        self.driver.execute.return_value.fetchone.return_value = {'id': 52}
        task = Todo(chat_id='chat', content="don't ?", deadline='')
        self.assertEqual(self.database.add_todo(task), 52)
        query, values = self.driver.execute.call_args.args
        self.assertIn('RETURNING id', query)
        self.assertNotIn("don't", query)
        self.assertIn("don't ?", values)

    def test_config_upsert_preserves_binding(self):
        config = ReminderConfig(chat_id='chat', enabled=True, spreadsheet_token='sheet-token')
        self.assertTrue(self.database.save_reminder_config(config))
        query, values = self.driver.execute.call_args.args
        self.assertIn('ON CONFLICT', query)
        self.assertIn('spreadsheet_sheet_id = EXCLUDED.spreadsheet_sheet_id', query)
        self.assertEqual(values[6], 1)

    def test_inherited_deadline_and_ignore_queries_translate(self):
        cursor = self.driver.cursor.return_value
        cursor.fetchall.return_value = []
        self.database.get_todos_by_deadline(date(2026, 12, 10))
        query, values = cursor.execute.call_args.args
        self.assertIn('NULLIF(SUBSTRING(deadline, 1, 10)', query)
        self.assertEqual(values, ('2026-12-10', 0))
        self.database.save_spreadsheet_info('chat', 'token', 'url', 'sheet')
        query = cursor.execute.call_args_list[-2].args[0]
        self.assertIn('ON CONFLICT (chat_id) DO NOTHING', query)

    def test_snapshot_converts_bool_and_commits_once(self):
        row = dict(task_id=1, content='task', deadline='', assignee_name='', assignee_id=None,
                   completed=True, deleted=False)
        self.database.apply_spreadsheet_snapshot('chat', [row], {1})
        values = self.driver.execute.call_args.args[1]
        self.assertFalse(any(type(value) is bool for value in values))
        self.driver.__exit__.assert_called_once_with(None, None, None)

    def test_failure_rolls_back_and_hides_connection_details(self):
        self.driver.execute.side_effect = Exception('postgresql://user:secret@host/db')
        with self.assertRaises(RuntimeError) as error:
            self.database.add_todo(Todo())
        self.assertNotIn('secret', str(error.exception))
        self.assertIsNotNone(self.driver.__exit__.call_args.args[0])

    def test_url_precedence_and_masking(self):
        with patch.dict(os.environ, {
            'FEISHU_APP_ID': 'test', 'FEISHU_APP_SECRET': 'test',
            'FEISHU_VERIFICATION_TOKEN': 'test',
            'DATABASE_URL': 'postgresql://user:secret@host/db',
        }):
            Settings = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'config' / 'settings.py'))['Settings']
            settings = Settings()
            self.assertEqual(settings.get_database_url(), os.environ['DATABASE_URL'])
            self.assertEqual(settings.to_dict()['DATABASE_URL'], '***')


class MigrationTests(unittest.TestCase):
    def test_source_read_only_retains_ids_and_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'source.db'
            source = Database(str(path))
            task = source.add_todo(Todo(chat_id='chat', user_id='owner', content='task', deadline=''))
            source.complete_todo(task)
            source.save_spreadsheet_info('chat', 'token', 'url', 'sheet')
            before = path.read_bytes()
            snapshot = read_source(path)
            self.assertEqual(path.read_bytes(), before)
            row = dict(zip(TABLE_COLUMNS['todos'], snapshot['todos'][0]))
            config = dict(zip(TABLE_COLUMNS['reminder_config'], snapshot['reminder_config'][0]))
            self.assertEqual(row['id'], task)
            self.assertEqual(row['completed'], 1)
            self.assertEqual(config['spreadsheet_token'], 'token')

    def test_missing_source_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'missing.db'
            with self.assertRaises(FileNotFoundError):
                read_source(path)
            self.assertFalse(path.exists())

    def test_deleted_ids_are_not_reused_after_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'source.db'
            source = Database(str(path))
            first = source.add_todo(Todo(chat_id='chat', content='first'))
            deleted = source.add_todo(Todo(chat_id='chat', content='deleted'))
            with source.get_connection() as connection:
                connection.execute('DELETE FROM todos WHERE id = ?', (deleted,))
            snapshot = read_source(path)
            self.assertEqual(snapshot['todos'][0][0], first)
            self.assertEqual(snapshot.sequences['todos'], deleted)
            target = MagicMock()
            connection = target.get_connection.return_value.__enter__.return_value
            connection.execute.return_value.fetchone.side_effect = [
                {'count': 0}, {'count': 0}, {'count': 1}, {'count': 0}
            ]
            import_snapshot(target, snapshot)
            sequence_call = connection.execute.call_args_list[-2]
            self.assertEqual(sequence_call.args[1], (deleted,))
            self.assertIn('TRUE', sequence_call.args[0])

    def test_empty_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'empty.db'
            Database(str(path))
            with self.assertRaises(ValueError):
                read_source(path)

    def test_nonempty_target_never_overwritten(self):
        target = MagicMock()
        connection = target.get_connection.return_value.__enter__.return_value
        connection.execute.return_value.fetchone.return_value = {'count': 1}
        with self.assertRaises(ValueError):
            import_snapshot(target, {table: [] for table in TABLE_COLUMNS})
        connection.executemany.assert_not_called()

    def test_import_checks_counts_and_restores_sequences(self):
        target = MagicMock()
        connection = target.get_connection.return_value.__enter__.return_value
        connection.execute.return_value.fetchone.side_effect = [
            {'count': 0}, {'count': 0}, {'count': 1}, {'count': 0}
        ]
        snapshot = {'todos': [tuple(range(len(TABLE_COLUMNS['todos'])))], 'reminder_config': []}
        self.assertEqual(import_snapshot(target, snapshot), {'todos': 1, 'reminder_config': 0})
        queries = ' '.join(call.args[0] for call in connection.execute.call_args_list)
        self.assertIn('LOCK TABLE', queries)
        self.assertEqual(queries.count('setval'), 2)

    def test_count_mismatch_aborts_import(self):
        target = MagicMock()
        connection = target.get_connection.return_value.__enter__.return_value
        connection.execute.return_value.fetchone.side_effect = [
            {'count': 0}, {'count': 0}, {'count': 0}
        ]
        snapshot = {'todos': [tuple(range(len(TABLE_COLUMNS['todos'])))], 'reminder_config': []}
        with self.assertRaises(ValueError):
            import_snapshot(target, snapshot)
        self.assertIsNotNone(target.get_connection.return_value.__exit__.call_args.args[0])
