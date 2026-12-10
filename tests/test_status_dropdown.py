import unittest
from unittest.mock import Mock, patch

from bot.feishu_client import FeishuClient
from pathlib import Path
import tempfile
from database.db import Database
from database.models import Todo


class StatusDropdownTests(unittest.TestCase):
    def setUp(self):
        self.client = FeishuClient.__new__(FeishuClient)
        self.client._get_tenant_access_token = Mock(return_value='test-token')

    def response(self, value):
        return Mock(json=Mock(return_value=value), raise_for_status=Mock())

    def test_dropdown_covers_existing_and_future_rows_without_writing_values(self):
        metadata = self.response({'code': 0, 'data': {'sheets': [
            {'sheetId': 'sheet', 'rowCount': 2501}]}})
        with patch('requests.get', return_value=metadata), \
                patch('requests.post', return_value=self.response({'code': 0})) as post, \
                patch('requests.put') as put:
            self.assertTrue(self.client.set_status_dropdown('token', 'sheet'))
            body = post.call_args.kwargs['json']
            self.assertEqual(body['range'], 'sheet!F2:F2501')
            self.assertEqual(body['dataValidationType'], 'list')
            self.assertNotIn('type', body['dataValidation'])
            self.assertEqual(body['dataValidation']['conditionValues'], ['完成', '进行中'])
            self.assertFalse(body['dataValidation']['options']['multipleValues'])
            self.assertTrue(body['dataValidation']['options']['highlightValidData'])
            self.assertEqual(body['dataValidation']['options']['colors'], ['#34C759', '#FFCC00'])
            self.assertEqual(post.call_args.kwargs['headers']['Content-Type'],
                             'application/json; charset=utf-8')
            self.assertEqual(post.call_args.kwargs['timeout'], 15)
            put.assert_not_called()

    def test_append_row_validation_does_not_touch_other_rows(self):
        with patch('requests.get') as get, \
                patch('requests.post', return_value=self.response({'code': 0})) as post:
            self.assertTrue(self.client.set_status_dropdown('token', 'sheet', 9, 9))
            self.assertEqual(post.call_args.kwargs['json']['range'], 'sheet!F9:F9')
            get.assert_not_called()

    def test_each_request_stays_within_5000_row_limit(self):
        with patch('requests.post', return_value=self.response({'code': 0})) as post:
            self.assertTrue(self.client.set_status_dropdown('token', 'sheet', 2, 10003))
            ranges = [call.kwargs['json']['range'] for call in post.call_args_list]
            self.assertEqual(ranges, ['sheet!F2:F5001', 'sheet!F5002:F10001', 'sheet!F10002:F10003'])

    def test_failed_batch_stops_and_logs_error_code_without_credentials(self):
        with patch('requests.post', side_effect=[self.response({'code': 0}),
                                                self.response({'code': 91403})]) as post:
            with patch('bot.feishu_client.logger.warning') as warning:
                self.assertFalse(self.client.set_status_dropdown('token', 'sheet', 2, 10003))
            self.assertEqual(post.call_count, 2)
            self.assertEqual(warning.call_args.args[1], 91403)
            self.assertNotIn('test-token', str(warning.call_args))

    def test_permission_failure_is_not_reported_as_success(self):
        with patch('requests.post', return_value=self.response({'code': 999})):
            self.assertFalse(self.client.set_status_dropdown('token', 'sheet', 2, 2))

    def test_unknown_dimensions_do_not_send_invalid_validation(self):
        with patch('requests.get', return_value=self.response({'code': 0, 'data': {}})), \
                patch('requests.post') as post:
            self.assertFalse(self.client.set_status_dropdown('token', 'sheet'))
            post.assert_not_called()

    def test_rejects_header_row(self):
        with patch('requests.post') as post:
            self.assertFalse(self.client.set_status_dropdown('token', 'sheet', 1, 2))
            post.assert_not_called()

    def test_creator_counts_exclude_completed_and_deleted_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            database = Database(str(Path(tmp) / 'tasks.db'))
            active = database.add_todo(Todo(chat_id='chat', user_id='owner', content='active'))
            completed = database.add_todo(Todo(chat_id='chat', user_id='owner', content='completed'))
            deleted = database.add_todo(Todo(chat_id='chat', user_id='owner', content='deleted'))
            database.complete_todo(completed)
            database.delete_todo(deleted)
            stats = database.get_todo_stats('chat')
            self.assertEqual(stats['active'], 1)
            self.assertEqual(stats['creators'][0]['total'], 1)
            self.assertEqual(stats['creators'][0]['done'], 0)
            self.assertEqual([todo.id for todo in database.get_todos_by_chat('chat')], [active])
