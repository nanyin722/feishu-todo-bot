"""飞书表格是关联群组的状态来源；同步只应用完整且有效的快照。"""
import logging
import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from threading import RLock

logger = logging.getLogger(__name__)


class SpreadsheetSyncError(RuntimeError):
    pass


class SpreadsheetSyncService:
    def __init__(self, feishu_client, database):
        self.feishu_client = feishu_client
        self.database = database
        self._locks = {}
        self._locks_guard = RLock()

    @contextmanager
    def chat_lock(self, chat_id):
        # 与消息写入共用锁，避免轮询和机器人追加/修改互相覆盖。
        with self._locks_guard:
            lock = self._locks.setdefault(chat_id, RLock())
        with lock:
            yield

    @staticmethod
    def normalize_deadline(value):
        if value is None or value == '' or value == '未设置':
            return ''
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            parsed = datetime(1899, 12, 30) + timedelta(days=value)
            return parsed.strftime('%Y-%m-%d %H:%M' if value % 1 else '%Y-%m-%d')
        text = str(value).strip()
        if not text or text == '未设置':
            return ''
        # 飞书日期单元格可能以序列号返回，文本单元格支持常见年月日格式。
        if re.fullmatch(r'\d{5}(?:\.\d+)?', text):
            return SpreadsheetSyncService.normalize_deadline(float(text))
        # 飞书单元格可能格式化为不补零的数字日期或中文年月日。
        match = re.fullmatch(r'(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?', text)
        if match:
            try:
                parsed = datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)),
                                  int(match.group(4) or 0), int(match.group(5) or 0),
                                  int(match.group(6) or 0))
                return parsed.strftime('%Y-%m-%d %H:%M' if match.group(4) else '%Y-%m-%d')
            except ValueError:
                pass
        match = re.fullmatch(r'(\d{1,2})/(\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?', text)
        if match:
            today = datetime.now().date()
            try:
                parsed = datetime(today.year, int(match.group(1)), int(match.group(2)),
                                  int(match.group(3) or 0), int(match.group(4) or 0))
                if parsed.date() < today:
                    parsed = parsed.replace(year=today.year + 1)
                return parsed.strftime('%Y-%m-%d %H:%M' if match.group(3) else '%Y-%m-%d')
            except ValueError:
                pass
        for fmt in ('%Y-%m-%d', '%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S',
                    '%Y/%m/%d', '%Y/%m/%d %H:%M', '%Y/%m/%d %H:%M:%S',
                    '%Y年%m月%d日'):
            try:
                parsed = datetime.strptime(text, fmt)
                return parsed.strftime('%Y-%m-%d %H:%M' if '%H' in fmt else '%Y-%m-%d')
            except ValueError:
                continue
        raise SpreadsheetSyncError(f'无法识别表格截止时间：{text}')

    @staticmethod
    def parse_status(value):
        status = re.sub(r'[\s✅✔️☑❌]', '', str(value or '进行中')).casefold()
        if status in ('已完成', '完成', 'done', 'completed'):
            return True, False
        if status in ('已删除', '删除', 'deleted'):
            return False, True
        if status in ('进行中', '未完成', '待办', '待处理', '未开始', '待开始',
                      '未完成/进行中', 'pending', 'todo', 'inprogress', 'in_progress'):
            return False, False
        raise SpreadsheetSyncError(f'无法识别表格状态：{value}')

    def sync_chat(self, chat_id):
        with self.chat_lock(chat_id):
            config = self.database.get_reminder_config(chat_id)
            if not config.spreadsheet_token:
                return
            if not config.spreadsheet_sheet_id or config.spreadsheet_sheet_id == 'Sheet1':
                sheet_id = self.feishu_client.get_first_sheet_id(config.spreadsheet_token)
                if not sheet_id:
                    raise SpreadsheetSyncError('无法读取关联工作表')
                self.database.save_spreadsheet_info(
                    chat_id, config.spreadsheet_token, config.spreadsheet_url, sheet_id
                )
                config = self.database.get_reminder_config(chat_id)

            known = {todo.id: todo for todo in
                     self.database.get_todos_for_spreadsheet_sync(chat_id)}
            rows = self.feishu_client.read_spreadsheet_todos(
                config.spreadsheet_token, config.spreadsheet_sheet_id
            )
            if rows is None:
                raise SpreadsheetSyncError('表格读取失败，请检查云文档权限或网络')
            name_map = self.database.get_name_to_open_id_map(chat_id)
            snapshot = []
            deadline_backfills = []
            seen = set()
            # 先验证所有行，任何错误都不能把局部读取当成删除依据。
            for row in rows:
                task_id = row['task_id']
                if task_id in seen:
                    raise SpreadsheetSyncError(f'表格中任务ID {task_id} 重复')
                seen.add(task_id)
                completed, deleted = self.parse_status(row['status'])
                todo = known.get(task_id)
                # 旧版本机器人删除了DB行，却在表格保留“已删除”行，兼容该历史记录。
                if todo is None and deleted:
                    continue
                if todo is None or todo.chat_id != chat_id:
                    raise SpreadsheetSyncError(f'表格中任务ID {task_id} 不属于本群，不能手动改任务ID')
                raw_deadline = row['deadline']
                deadline = self.normalize_deadline(raw_deadline)
                if not deadline and str(raw_deadline or '').strip() in ('', '未设置'):
                    from .todo_parser import NaturalDateParser
                    deadline = NaturalDateParser.parse(str(row['content'] or '')) or ''
                    if deadline:
                        deadline_backfills.append((task_id, deadline))
                assignee_name = str(row['assignee_name'] or '').strip()
                assignee_name = assignee_name.replace('，', ',').replace('、', ',')
                # 负责人清空/换成未知姓名时清除旧ID，不能继续@原负责人。
                if assignee_name == (todo.assignee_name or ''):
                    assignee_id = todo.assignee_id
                else:
                    names = [name.strip() for name in assignee_name.split(',') if name.strip()]
                    # ID和姓名必须一一对应；部分姓名未知时不能错位绑定其他负责人。
                    assignee_id = (','.join(name_map[name] for name in names)
                                   if names and all(name in name_map for name in names) else None)
                snapshot.append({
                    'task_id': task_id,
                    'content': str(row['content'] or ''),
                    'deadline': deadline,
                    'assignee_name': assignee_name or None,
                    'assignee_id': assignee_id,
                    'completed': completed,
                    'deleted': deleted,
                })
            if hasattr(self.feishu_client, 'update_todo_deadline_row'):
                for task_id, deadline in deadline_backfills:
                    if not self.feishu_client.update_todo_deadline_row(
                            config.spreadsheet_token, config.spreadsheet_sheet_id,
                            task_id, deadline):
                        logger.warning('Could not backfill inferred deadline for task %s', task_id)

            if hasattr(self.feishu_client, 'update_spreadsheet_display_numbers'):
                if not self.feishu_client.update_spreadsheet_display_numbers(
                        config.spreadsheet_token, config.spreadsheet_sheet_id, rows):
                    logger.warning('Could not refresh display numbers for chat %s', chat_id)

            self.database.apply_spreadsheet_snapshot(chat_id, snapshot, set(known))

            # 追加失败的新任务保留在本地并重试，不重写任何现有表格行。
            for todo in self.database.get_pending_spreadsheet_todos(chat_id):
                if self.feishu_client.append_todo_row(
                        config.spreadsheet_token, config.spreadsheet_sheet_id, todo, todo.id):
                    self.database.mark_spreadsheet_synced(chat_id, [todo.id])

    def sync_all_chats(self):
        for chat_id in self.database.get_spreadsheet_chats():
            try:
                self.sync_chat(chat_id)
            except Exception:
                logger.exception('Spreadsheet sync failed for chat %s', chat_id)
