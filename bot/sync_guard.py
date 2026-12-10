"""串行化机器人写入与后台同步，并在处理命令前读取表格最新状态。"""
from functools import wraps
import logging

logger = logging.getLogger(__name__)


def sync_before_command(func):
    @wraps(func)
    def wrapped(self, chat_id, *args, **kwargs):
        with self.spreadsheet_sync.chat_lock(chat_id):
            try:
                self.spreadsheet_sync.sync_chat(chat_id)
            except Exception:
                logger.exception('Cannot sync spreadsheet before %s', func.__name__)
                self.feishu_client.send_text_message(
                    chat_id, '⚠️ 表格同步失败，暂未执行此操作，避免使用旧数据。'
                    '请检查表格权限、任务ID、状态和日期格式后重试。'
                )
                return False
            return func(self, chat_id, *args, **kwargs)
    return wrapped
