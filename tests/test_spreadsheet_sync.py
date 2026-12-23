"""离线回归测试：使用临时 SQLite 和模拟飞书响应，不访问真实表格/群聊。"""
import copy
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from bot.feishu_client import FeishuClient
from bot.message_handler import MessageHandler
from bot.spreadsheet_sync import SpreadsheetSyncError, SpreadsheetSyncService
from bot.todo_parser import TodoParser
from database.db import Database
from database.models import Todo
from scheduler.jobs import SchedulerManager
from scheduler.reminder import ReminderService


HEADER = ['任务ID', '内容', '负责人', '创建时间', '截止时间', '状态']


class FakeFeishuClient:
    def __init__(self):
        self.rows = {}
        self.messages = []
        self.append_ok = True
        self.write_ok = True
        self.send_ok = True
        self.created = 0

    def read_spreadsheet_todos(self, token, sheet_id):
        return copy.deepcopy(self.rows.get(token))

    def get_first_sheet_id(self, token):
        return 'sheet'

    def send_text_message(self, chat_id, text, at_all=False):
        self.messages.append((chat_id, text, []))
        return self.send_ok

    def send_text_message_with_at_users(self, chat_id, text, ids):
        self.messages.append((chat_id, text, ids))
        return self.send_ok

    def append_todo_row(self, token, sheet_id, todo, todo_id):
        if not self.append_ok:
            return False
        if not any(row['task_id'] == todo_id for row in self.rows[token]):
            self.rows[token].append(dict(task_id=todo_id, content=todo.content,
                                         assignee_name=todo.assignee_name or '',
                                         deadline=todo.deadline, status='进行中'))
        return True

    def _write(self, token, todo_id, field, value):
        if not self.write_ok:
            return False
        for row in self.rows[token]:
            if row['task_id'] == todo_id:
                row[field] = value
                return True
        return False

    def update_todo_status_row(self, token, sheet_id, todo_id, value):
        return self._write(token, todo_id, 'status', value)

    def update_todo_content_row(self, token, sheet_id, todo_id, value):
        return self._write(token, todo_id, 'content', value)

    def update_todo_deadline_row(self, token, sheet_id, todo_id, value):
        return self._write(token, todo_id, 'deadline', value)

    def create_todo_spreadsheet(self, chat_id, todos, user_id=None):
        self.created += 1
        self.rows[chat_id] = []
        for todo in todos:
            self.append_todo_row(chat_id, 'sheet', todo, todo.id)
        return 'https://example.invalid/sheet', chat_id, 'sheet'

    def update_todo_spreadsheet(self, *args):
        raise AssertionError('关联表格不能被数据库全量覆盖')

    def update_spreadsheet_display_numbers(self, token, sheet_id, rows):
        return True

    def set_status_dropdown(self, *args):
        return True


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(str(Path(self.tmp.name) / 'test.db'))
        self.client = FakeFeishuClient()
        self.sync = SpreadsheetSyncService(self.client, self.db)
        self.handler = MessageHandler(self.client, self.db, self.sync)
        self.reminders = ReminderService(self.client, self.db, self.sync)
        self.today = datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
        self.bind('chat')

    def bind(self, chat):
        self.db.save_spreadsheet_info(chat, chat, 'https://example.invalid/sheet', 'sheet')
        self.client.rows[chat] = []

    def add(self, content='任务', deadline=None, chat='chat', status='进行中', exported=True,
            user_id='ou_creator', user_name='创建者', assignee_name='甲', assignee_id='ou_a'):
        task_id = self.db.add_todo(Todo(chat_id=chat, user_id=user_id, user_name=user_name,
                                       content=content, deadline=deadline or self.today,
                                       assignee_name=assignee_name, assignee_id=assignee_id))
        if exported:
            self.db.mark_spreadsheet_synced(chat, [task_id])
            self.client.rows[chat].append(dict(task_id=task_id, content=content,
                                              assignee_name=assignee_name or '',
                                              deadline=deadline or self.today, status=status))
        return task_id

    def test_added_todo_is_saved_and_synced_without_confirmation(self):
        with patch.object(self.handler.todo_parser, 'parse_todo', return_value=('静默测试', self.today)):
            self.assertTrue(self.handler.handle_todo_message('chat', 'owner', '创建者', '测试消息'))
        todos = self.db.get_todos_by_chat('chat')
        self.assertEqual(len(todos), 1)
        self.assertEqual(todos[0].content, '静默测试')
        self.assertEqual(self.client.rows['chat'][0]['task_id'], todos[0].id)
        self.assertEqual(self.db.get_pending_spreadsheet_todos('chat'), [])
        self.assertEqual(self.client.messages, [])

    def test_added_todo_without_spreadsheet_is_also_silent(self):
        with patch.object(self.handler.todo_parser, 'parse_todo', return_value=('本地测试', self.today)):
            self.assertTrue(self.handler.handle_todo_message('unbound', 'owner', '创建者', '测试消息'))
        self.assertEqual(len(self.db.get_todos_by_chat('unbound')), 1)
        self.assertEqual(self.client.messages, [])

    def test_add_sync_failure_still_sends_warning(self):
        self.client.rows['chat'] = None
        self.assertFalse(self.handler.handle_todo_message('chat', 'owner', '创建者', '测试消息'))
        self.assertIn('表格同步失败', self.client.messages[-1][1])
        self.assertEqual(self.db.get_todos_by_chat('chat'), [])

    def test_completed_state_persisted_and_all_reminders_exclude_it(self):
        done = self.add('已完成任务', status='已完成')
        active = self.add('仍需处理')
        self.reminders._send_weekly_reminder_for_chat('chat')
        self.reminders.send_daily_deadline_reminder()
        self.assertTrue(self.db.get_todo_by_id(done).completed)
        self.assertIsNotNone(self.db.get_todo_by_id(done).completed_at)
        self.assertEqual(self.db.get_todo_stats('chat')['active'], 1)
        self.assertEqual(self.db.get_todo_stats('chat')['completed'], 1)
        self.assertEqual(len(self.client.messages), 2)
        for _, text, ids in self.client.messages:
            self.assertNotIn('已完成任务', text)
            self.assertIn('仍需处理', text)
            self.assertEqual(ids, ['ou_a'])
        self.assertIn('1 个未完成', self.client.messages[0][1])
        self.assertTrue(self.db.get_todo_by_id(active).reminded_daily)

    def test_sheet_delete_updates_stats_and_continuous_display_not_task_ids(self):
        first = self.add('删除这个')
        second = self.add('留下一个')
        third = self.add('留下两个')
        self.client.rows['chat'] = self.client.rows['chat'][1:]
        self.assertTrue(self.handler.handle_list_command('chat'))
        text = self.client.messages[-1][1]
        self.assertNotIn('删除这个', text)
        self.assertIn(f'1. [任务ID:{second}]', text)
        self.assertIn(f'2. [任务ID:{third}]', text)
        self.assertIsNone(self.db.get_todo_by_id(first))
        self.assertEqual(self.db.get_todo_stats('chat')['total'], 2)
        self.assertEqual(len(self.db.get_todos_for_spreadsheet_sync('chat')), 3)
        self.handler.handle_complete_command('chat', 'ou_creator', f'完成 {second}')
        self.assertTrue(self.db.get_todo_by_id(second).completed)
        self.assertFalse(self.db.get_todo_by_id(third).completed)

    def test_missing_deadline_is_inferred_from_content_and_written_back(self):
        first = self.add('12/28需关闭排期')
        second = self.add('周四一起和布置对齐下午')
        self.client.rows['chat'][0]['deadline'] = '未设置'
        self.client.rows['chat'][1]['deadline'] = '未设置'
        self.sync.sync_chat('chat')
        today = datetime.now().date()
        target_year = today.year if today <= today.replace(month=12, day=28) else today.year + 1
        expected_weekday = today + timedelta(days=(4 - today.isoweekday()) % 7)
        self.assertEqual(self.db.get_todo_by_id(first).deadline, f'{target_year}-12-28')
        self.assertEqual(self.db.get_todo_by_id(second).deadline, expected_weekday.isoformat())
        self.assertEqual(self.client.rows['chat'][0]['deadline'], self.db.get_todo_by_id(first).deadline)
        self.assertEqual(self.client.rows['chat'][1]['deadline'], self.db.get_todo_by_id(second).deadline)

    def test_list_stats_and_reusing_table_pull_edits_without_rewrite(self):
        task = self.add('原来的内容')
        self.client.rows['chat'][0].update(content='表格的新内容', status='完成')
        self.handler.handle_stats_command('chat')
        text = self.client.messages[-1][1]
        self.assertIn('已完成：1', text)
        self.assertIn('未完成：0', text)
        self.assertIn('当前待办：0', text)
        self.assertNotIn('累计创建', text)
        self.assertNotIn('创建者排行', text)
        self.handler.handle_list_command('chat')
        self.assertIn('没有待办', self.client.messages[-1][1])
        before = copy.deepcopy(self.client.rows)
        self.handler.handle_table_command('chat')
        self.assertEqual(before, self.client.rows)
        self.assertEqual(self.client.created, 0)
        self.assertEqual(self.db.get_todo_by_id(task).content, '表格的新内容')

    def test_clear_fields_and_unknown_assignee_do_not_restore_old_values(self):
        task = self.add()
        self.db.mark_reminded(task)
        self.client.rows['chat'][0].update(content='', deadline='', assignee_name='')
        self.sync.sync_chat('chat')
        todo = self.db.get_todo_by_id(task)
        self.assertEqual((todo.content, todo.deadline), ('', ''))
        self.assertIsNone(todo.assignee_name)
        self.assertIsNone(todo.assignee_id)
        self.assertFalse(todo.reminded_daily)
        self.client.rows['chat'][0]['assignee_name'] = '陌生负责人'
        self.sync.sync_chat('chat')
        self.assertIsNone(self.db.get_todo_by_id(task).assignee_id)

    def test_multiple_assignees_resolve_to_correct_ids(self):
        self.add('提供姓名映射', user_id='ou_b', user_name='乙')
        task = self.add('换负责人')
        self.client.rows['chat'][1]['assignee_name'] = '乙，甲'
        self.sync.sync_chat('chat')
        self.assertEqual(self.db.get_todo_by_id(task).assignee_id, 'ou_b,ou_a')

    def test_partial_unknown_assignees_do_not_corrupt_name_id_mapping(self):
        task = self.add('负责人匹配')
        self.client.rows['chat'][0]['assignee_name'] = '未知姓名,甲'
        self.sync.sync_chat('chat')
        todo = self.db.get_todo_by_id(task)
        self.assertEqual(todo.assignee_name, '未知姓名,甲')
        self.assertIsNone(todo.assignee_id)
        self.assertNotIn('未知姓名', self.db.get_name_to_open_id_map('chat'))

    def test_overdue_reminder_excludes_completed_and_deleted_tasks(self):
        past = '2020-01-01'
        self.add('已完成逾期项', deadline=past, status='已完成')
        self.add('已删除逾期项', deadline=past, status='已删除')
        self.add('未完成逾期项', deadline=past)
        self.reminders.check_overdue_todos()
        self.assertEqual(len(self.client.messages), 1)
        text = self.client.messages[0][1]
        self.assertIn('未完成逾期项', text)
        self.assertNotIn('已完成逾期项', text)
        self.assertNotIn('已删除逾期项', text)

    def test_completed_and_deleted_tasks_can_be_reopened(self):
        task = self.add(status='已完成')
        self.sync.sync_all_chats()
        self.db.mark_reminded(task)
        self.assertIn('chat', self.db.get_all_active_chats())
        self.client.rows['chat'][0]['status'] = '未完成'
        self.sync.sync_all_chats()
        todo = self.db.get_todo_by_id(task)
        self.assertFalse(todo.completed)
        self.assertIsNone(todo.completed_at)
        self.assertFalse(todo.reminded_daily)
        original = copy.deepcopy(self.client.rows['chat'][0])
        self.client.rows['chat'].clear()
        self.sync.sync_all_chats()
        self.assertIsNone(self.db.get_todo_by_id(task))
        self.client.rows['chat'].append(original)
        self.sync.sync_all_chats()
        self.assertIsNotNone(self.db.get_todo_by_id(task))

    def test_empty_snapshot_deletes_exported_tasks_but_not_failed_append(self):
        exported = self.add('已导出')
        pending = self.add('追加失败', exported=False)
        self.client.append_ok = False
        self.client.rows['chat'] = []
        self.sync.sync_chat('chat')
        self.assertIsNone(self.db.get_todo_by_id(exported))
        self.assertIsNotNone(self.db.get_todo_by_id(pending))
        self.assertEqual([t.id for t in self.db.get_pending_spreadsheet_todos('chat')], [pending])
        self.client.append_ok = True
        self.sync.sync_chat('chat')
        self.assertEqual(self.db.get_pending_spreadsheet_todos('chat'), [])
        self.assertEqual([r['task_id'] for r in self.client.rows['chat']], [pending])
        self.sync.sync_chat('chat')
        self.assertEqual(len(self.client.rows['chat']), 1)

    def test_read_failure_does_not_delete_and_suppresses_stale_reminders(self):
        task = self.add()
        self.client.rows['chat'] = None
        with self.assertRaises(SpreadsheetSyncError):
            self.sync.sync_chat('chat')
        self.reminders._send_weekly_reminder_for_chat('chat')
        self.reminders.send_daily_deadline_reminder()
        self.assertEqual(self.client.messages, [])
        self.assertIsNotNone(self.db.get_todo_by_id(task))
        self.assertFalse(self.handler.handle_list_command('chat'))
        self.assertIn('同步失败', self.client.messages[-1][1])

    def test_one_failed_chat_does_not_block_other_chat(self):
        self.add()
        self.client.rows['chat'] = None
        self.bind('other')
        task = self.add(chat='other')
        self.reminders.send_daily_deadline_reminder()
        self.assertEqual([m[0] for m in self.client.messages], ['other'])
        self.assertTrue(self.db.get_todo_by_id(task).reminded_daily)

    def test_invalid_rows_abort_entire_snapshot(self):
        first = self.add('不能部分更新')
        self.add('另一项')
        good = copy.deepcopy(self.client.rows['chat'])
        for invalid in ('不认识的状态', '未完成但有说明'):
            with self.subTest(status=invalid):
                self.client.rows['chat'] = copy.deepcopy(good)
                self.client.rows['chat'][0]['content'] = '不应写入'
                self.client.rows['chat'][1]['status'] = invalid
                with self.assertRaises(SpreadsheetSyncError):
                    self.sync.sync_chat('chat')
                self.assertEqual(self.db.get_todo_by_id(first).content, '不能部分更新')
        self.client.rows['chat'] = [good[0], good[0]]
        with self.assertRaises(SpreadsheetSyncError):
            self.sync.sync_chat('chat')
        self.client.rows['chat'] = [dict(good[0], deadline='坏日期')]
        with self.assertRaises(SpreadsheetSyncError):
            self.sync.sync_chat('chat')
        self.assertEqual(self.db.get_todo_stats('chat')['active'], 2)

    def test_foreign_chat_id_cannot_change_other_chat_or_delete_current_tasks(self):
        own = self.add('本群')
        self.bind('other')
        foreign = self.add('其他群', chat='other')
        self.client.rows['chat'] = [dict(self.client.rows['other'][0], status='已完成')]
        with self.assertRaises(SpreadsheetSyncError):
            self.sync.sync_chat('chat')
        self.assertFalse(self.db.get_todo_by_id(foreign).completed)
        self.assertIsNotNone(self.db.get_todo_by_id(own))

    def test_legacy_deleted_row_without_db_record_is_ignored(self):
        self.add()
        self.client.rows['chat'].append(dict(task_id=9999, content='历史删除',
                                             deadline='', assignee_name='', status='已删除'))
        self.sync.sync_chat('chat')
        self.assertEqual(self.db.get_todo_stats('chat')['active'], 1)

    def test_write_failure_does_not_claim_success_or_change_local_data(self):
        task = self.add('原内容')
        self.client.write_ok = False
        for method, command in ((self.handler.handle_complete_command, f'完成 {task}'),
                                (self.handler.handle_delete_command, f'删除 {task}'),
                                (self.handler.handle_edit_command, f'编辑 {task} 新内容'),
                                (self.handler.handle_deadline_command, f'截止 {task} 2030-01-01')):
            with self.subTest(command=command):
                method('chat', 'ou_creator', command)
                self.assertIn('失败', self.client.messages[-1][1])
                todo = self.db.get_todo_by_id(task)
                self.assertFalse(todo.completed)
                self.assertEqual(todo.content, '原内容')
                self.assertEqual(todo.deadline, self.today)

    def test_successful_command_writes_survive_next_poll(self):
        task = self.add()
        self.handler.handle_edit_command('chat', 'ou_creator', f'编辑 {task} 新内容')
        self.handler.handle_deadline_command('chat', 'ou_creator', f'截止 {task} 2030-01-01')
        self.handler.handle_complete_command('chat', 'ou_creator', f'完成 {task}')
        self.sync.sync_chat('chat')
        todo = self.db.get_todo_by_id(task)
        self.assertEqual(todo.content, '新内容')
        self.assertTrue(todo.deadline.startswith('2030-01-01'))
        self.assertTrue(todo.completed)
        self.handler.handle_delete_command('chat', 'ou_creator', f'删除 {task}')
        self.sync.sync_chat('chat')
        self.assertIsNone(self.db.get_todo_by_id(task))

    def test_failed_delivery_is_not_marked_reminded_and_success_is_not_repeated(self):
        task = self.add()
        self.client.send_ok = False
        self.reminders.send_daily_deadline_reminder()
        self.assertFalse(self.db.get_todo_by_id(task).reminded_daily)
        self.client.send_ok = True
        self.reminders.send_daily_deadline_reminder()
        self.assertTrue(self.db.get_todo_by_id(task).reminded_daily)
        count = len(self.client.messages)
        self.reminders.send_daily_deadline_reminder()
        self.assertEqual(len(self.client.messages), count)

    def test_date_formats_and_serial_dates(self):
        parse = SpreadsheetSyncService.normalize_deadline
        for text in ('2026-03-25', '2026/3/25', '2026年3月25日'):
            self.assertEqual(parse(text), '2026-03-25')
        self.assertEqual(parse('2026/3/25 18:30'), '2026-03-25 18:30')
        serial = (datetime(2026, 3, 25) - datetime(1899, 12, 30)).days
        self.assertEqual(parse(serial), '2026-03-25')
        self.assertEqual(parse(serial + 0.5), '2026-03-25 12:00')
        self.assertEqual(parse('未设置'), '')
        for text in ('2026-3-5', '2026/3/5', '2026年3月5日'):
            self.assertEqual(parse(text), '2026-03-05')

    def test_todo_parser_accepts_unpadded_year_dates(self):
        for text in ('待办：提交报告 2026-3-5', '待办：提交报告 2026/3/5', '待办：提交报告 2026年3月5日'):
            self.assertEqual(TodoParser.parse_todo(text), ('提交报告', '2026-03-05'))

    def test_disabled_chat_does_not_send_but_keeps_syncing(self):
        self.add(status='已完成')
        config = self.db.get_reminder_config('chat')
        config.enabled = False
        self.db.save_reminder_config(config)
        self.reminders.send_daily_deadline_reminder()
        self.reminders.send_weekly_reminder()
        self.assertEqual(self.client.messages, [])
        self.sync.sync_all_chats()
        self.assertEqual(self.db.get_todo_stats('chat')['completed'], 1)

    def test_no_spreadsheet_keeps_local_commands_working(self):
        task = self.add(chat='local', exported=False)
        self.handler.handle_complete_command('local', 'ou_creator', f'完成 {task}')
        self.assertTrue(self.db.get_todo_by_id(task).completed)

    def test_deadline_change_reorders_and_resets_reminder(self):
        first = self.add('先到期')
        second = self.add('后到期', deadline='2030-01-01')
        self.db.mark_reminded(second)
        self.client.rows['chat'][1]['deadline'] = '2020-01-01'
        self.handler.handle_list_command('chat')
        self.assertIn(f'1. [任务ID:{second}]', self.client.messages[-1][1])
        self.assertIn(f'2. [任务ID:{first}]', self.client.messages[-1][1])
        self.assertFalse(self.db.get_todo_by_id(second).reminded_daily)

    def test_scheduler_registers_minute_poll_without_triggering_it(self):
        manager = SchedulerManager(self.reminders)
        # 真实调度器暂停，避免测试时运行任务。
        original_start = manager.scheduler.start
        with patch.object(manager.scheduler, 'start', side_effect=lambda: original_start(paused=True)):
            manager.start()
        try:
            job = manager.scheduler.get_job('spreadsheet_sync')
            self.assertEqual(job.trigger.interval, timedelta(minutes=1))
            self.assertEqual(job.max_instances, 1)
            self.assertTrue(job.coalesce)
        finally:
            manager.stop()


class SpreadsheetReadTests(unittest.TestCase):
    def setUp(self):
        self.client = FeishuClient.__new__(FeishuClient)
        self.client._get_tenant_access_token = Mock(return_value='test-token')

    @staticmethod
    def response(data):
        return Mock(json=Mock(return_value=data), raise_for_status=Mock())

    def meta(self, count=100):
        return self.response({'code': 0, 'data': {'sheets': [
            {'sheetId': 'sheet', 'rowCount': count}]}})

    def values(self, rows):
        return self.response({'code': 0, 'data': {'valueRange': {'values': rows}}})

    def read(self, responses):
        with patch('requests.get', side_effect=responses) as get:
            result = self.client.read_spreadsheet_todos('token', 'sheet')
        return result, get

    def test_reads_all_pages_and_accepts_numeric_id_and_dates(self):
        rows, get = self.read([self.meta(2501), self.values([HEADER, [1.0, '第一项', '', '', 46000, '完成']]),
                              self.values([]), self.values([]), self.values([]),
                              self.values([[2001, '最后一项', '', '', '', '未完成']]),
                              self.values([])])
        self.assertEqual([r['task_id'] for r in rows], [1, 2001])
        self.assertEqual(rows[1]['row_number'], 2001)
        self.assertEqual(rows[0]['deadline'], 46000)
        self.assertEqual(get.call_count, 7)
        for call in get.call_args_list:
            self.assertEqual(call.kwargs['timeout'], 15)

    def test_reads_display_sequence_from_a_and_stable_id_from_h(self):
        rows, _ = self.read([self.meta(), self.values([
            HEADER + ['备注', '系统任务ID'],
            [1, '第一项', '', '', '', '进行中', '', 928],
            [2, '第二项', '', '', '', '进行中', '', 934],
        ])])
        self.assertEqual([row['task_id'] for row in rows], [928, 934])
        self.assertEqual([row['display_number'] for row in rows], [1, 2])

    def test_empty_valid_sheet_is_distinct_from_failure(self):
        rows, _ = self.read([self.meta(), self.values([HEADER])])
        self.assertEqual(rows, [])
        rows, _ = self.read([self.response({'code': 999})])
        self.assertIsNone(rows)

    def test_invalid_id_header_rich_cell_and_duplicate_refuse_snapshot(self):
        cases = ([['错误表头']], [HEADER, ['', '内容还在']],
                 [HEADER, ['abc', '内容']], [HEADER, [1, '甲'], [1, '乙']],
                 [HEADER, [1, [{'text': '富文本'}]]])
        for values in cases:
            with self.subTest(values=values):
                rows, _ = self.read([self.meta(), self.values(values)])
                self.assertIsNone(rows)

    def test_partial_network_failure_is_not_an_empty_or_partial_snapshot(self):
        import requests
        rows, _ = self.read([self.meta(1000), self.values([HEADER, [1, '内容']]),
                            requests.Timeout('模拟超时')])
        self.assertIsNone(rows)

    def test_append_does_not_write_when_read_failed_or_id_already_exists(self):
        todo = Todo(id=1, content='内容')
        for snapshot, expected in ((None, False), ([{'task_id': 1, 'row_number': 2}], True)):
            with self.subTest(snapshot=snapshot):
                with patch.object(self.client, 'read_spreadsheet_todos', return_value=snapshot), \
                        patch('requests.put') as put:
                    self.assertEqual(self.client.append_todo_row('token', 'sheet', todo, 1), expected)
                    put.assert_not_called()

    def test_append_and_cell_update_use_real_row_numbers_beyond_2000(self):
        rows = [{'task_id': 1, 'row_number': 2400}]
        with patch.object(self.client, 'read_spreadsheet_todos', return_value=rows), \
                patch('requests.put', return_value=self.response({'code': 0})) as put:
            self.assertTrue(self.client.append_todo_row('token', 'sheet', Todo(content='新'), 2))
            self.assertEqual(put.call_args.kwargs['json']['valueRange']['range'], 'sheet!A2401:H2401')
            self.assertTrue(self.client.update_todo_status_row('token', 'sheet', 1, '已完成'))
            self.assertEqual(put.call_args.kwargs['json']['valueRange'],
                             {'range': 'sheet!F2400:F2400', 'values': [['已完成']]})


    def test_sheet_display_numbers_are_refreshed_without_changing_task_ids(self):
        rows = [
            {'task_id': 928, 'row_number': 2, 'display_number': 8, 'display_header': ''},
            {'task_id': 934, 'row_number': 4, 'display_number': 9, 'display_header': ''},
        ]
        with patch.object(self.client, '_get_tenant_access_token', return_value='token'), \
                patch('requests.put', return_value=self.response({'code': 0})) as put:
            self.assertTrue(self.client.update_spreadsheet_display_numbers('token', 'sheet', rows))
        calls = [call.kwargs['json']['valueRange'] for call in put.call_args_list
                 if 'valueRange' in call.kwargs['json']]
        self.assertEqual(calls[0]['range'], 'sheet!H1:H4')
        self.assertEqual(calls[0]['values'], [['系统任务ID'], [928], [''], [934]])
        self.assertEqual(calls[1]['range'], 'sheet!A1:A4')
        self.assertEqual(calls[1]['values'], [['任务ID'], [1], [''], [2]])
        self.assertEqual([row['task_id'] for row in rows], [928, 934])

    def test_current_sheet_display_numbers_do_not_trigger_write(self):
        rows = [
            {'task_id': 928, 'row_number': 2, 'display_number': '1',
             'system_id_header': '系统任务ID'},
            {'task_id': 934, 'row_number': 3, 'display_number': '2.0',
             'system_id_header': '系统任务ID'},
        ]
        with patch.object(self.client, '_get_tenant_access_token', return_value='token'), \
                patch('requests.put', return_value=self.response({'code': 0})) as put:
            self.assertTrue(self.client.update_spreadsheet_display_numbers('token', 'sheet', rows))
        self.assertEqual(put.call_count, 1)
        self.assertEqual(put.call_args.kwargs['json']['dimension'], {
            'sheetId': 'sheet', 'majorDimension': 'COLUMNS', 'startIndex': 8, 'endIndex': 8})
        self.assertEqual(put.call_args.kwargs['json']['dimensionProperties'], {'visible': False})

    def test_create_does_not_return_success_if_initial_write_failed(self):
        self.client.folder_token = ''
        create = self.response({'code': 0, 'data': {'spreadsheet':
                               {'spreadsheet_token': 'token', 'url': 'https://example.invalid'}}})
        with patch('requests.post', return_value=create), \
                patch('requests.get', return_value=self.meta()), \
                patch.object(self.client, '_write_spreadsheet_data', return_value=False):
            self.assertIsNone(self.client.create_todo_spreadsheet('chat', []))


class MigrationTests(unittest.TestCase):
    def test_existing_database_upgrade_is_idempotent_and_preserves_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'legacy.db')
            with sqlite3.connect(path) as conn:
                conn.execute('''CREATE TABLE todos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL, user_name TEXT, content TEXT NOT NULL,
                    deadline DATE NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    reminded_daily BOOLEAN DEFAULT 0, completed BOOLEAN DEFAULT 0,
                    completed_at TIMESTAMP)''')
                conn.execute("INSERT INTO todos (chat_id, user_id, content, deadline) VALUES ('chat','u','旧任务','')")
            conn.close()  # sqlite3 的 with 仅提交事务，不关闭连接（Windows 会锁定文件）。
            db = Database(path)
            db.init_database()
            self.assertEqual(db.get_todo_by_id(1).content, '旧任务')
            with db.get_connection() as conn:
                row = conn.execute('SELECT sheet_deleted, spreadsheet_synced FROM todos').fetchone()
                self.assertEqual(tuple(row), (0, 1))


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = patch.dict(os.environ, {
            'FEISHU_APP_ID': 'test-app', 'FEISHU_APP_SECRET': 'test-secret',
            'FEISHU_VERIFICATION_TOKEN': 'test-verification',
            'DATABASE_PATH': str(Path(cls.tmp.name) / 'app.db'),
            'LOG_FILE': str(Path(cls.tmp.name) / 'app.log'),
        })
        cls.env.start()
        # 不给全局 logger 安装临时文件处理器，以免临时目录清理后影响其他测试。
        with patch('config.settings.Settings.setup_logging'):
            import app
        cls.module = app
        cls.http = app.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        logging.shutdown()
        cls.tmp.cleanup()

    def test_api_reads_latest_sheet_and_returns_503_instead_of_stale_data(self):
        app = self.module
        app.database.save_spreadsheet_info('api-chat', 'api-chat', 'url', 'sheet')
        task = app.database.add_todo(Todo(chat_id='api-chat', user_id='u', content='已完成', deadline=''))
        fake = FakeFeishuClient()
        fake.rows['api-chat'] = [dict(task_id=task, content='已完成', assignee_name='', deadline='', status='已完成')]
        with patch.object(app.spreadsheet_sync, 'feishu_client', fake):
            response = self.http.get('/api/todos?chat_id=api-chat')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json['count'], 0)
            fake.rows['api-chat'] = None
            response = self.http.get('/api/todos?chat_id=api-chat')
            self.assertEqual(response.status_code, 503)

    def test_health_and_shared_sync_service(self):
        app = self.module
        self.assertEqual(self.http.get('/health').status_code, 200)
        self.assertIs(app.message_handler.spreadsheet_sync, app.reminder_service.spreadsheet_sync)
        self.assertIs(app.spreadsheet_sync, app.reminder_service.spreadsheet_sync)


if __name__ == '__main__':
    logging.disable(logging.CRITICAL)
    unittest.main()
