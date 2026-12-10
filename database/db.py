"""
数据库操作
"""
import sqlite3
import logging
from typing import List, Optional
from datetime import datetime, date
from contextlib import contextmanager

from .models import Todo, ReminderConfig

logger = logging.getLogger(__name__)


class Database:
    """数据库操作类"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.init_database()

    @contextmanager
    def get_connection(self):
        """获取数据库连接的上下文管理器"""
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Database error: {e}")
            raise
        finally:
            conn.close()

    def init_database(self):
        """初始化数据库表"""
        with self.get_connection() as conn:
            cursor = conn.cursor()

            # 创建todos表
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS todos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    user_name TEXT,
                    content TEXT NOT NULL,
                    deadline DATE NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    reminded_daily BOOLEAN DEFAULT 0,
                    completed BOOLEAN DEFAULT 0,
                    completed_at TIMESTAMP
                )
            """)

            # 迁移：新增负责人字段（兼容旧数据库）
            try:
                cursor.execute("ALTER TABLE todos ADD COLUMN assignee_id TEXT")
            except Exception:
                pass
            try:
                cursor.execute("ALTER TABLE todos ADD COLUMN assignee_name TEXT")
            except Exception:
                pass

            # 表格删除采用软删除；只有成功写入表格的任务才参与缺失行检测。
            # 旧版本任务默认视为已导出，兼容已有群组的表格。
            for column in ("sheet_deleted BOOLEAN DEFAULT 0",
                           "spreadsheet_synced BOOLEAN DEFAULT 1"):
                if column.split()[0] not in {
                    row['name'] for row in cursor.execute("PRAGMA table_info(todos)")
                }:
                    cursor.execute(f"ALTER TABLE todos ADD COLUMN {column}")

            # 创建索引
            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_chat_deadline
                ON todos(chat_id, deadline)
            """)

            cursor.execute("""
                CREATE INDEX IF NOT EXISTS idx_deadline_reminded
                ON todos(deadline, reminded_daily)
            """)

            # 创建reminder_config表
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS reminder_config (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id TEXT UNIQUE NOT NULL,
                    weekly_day INTEGER DEFAULT 1,
                    weekly_hour INTEGER DEFAULT 9,
                    weekly_minute INTEGER DEFAULT 0,
                    daily_hour INTEGER DEFAULT 9,
                    daily_minute INTEGER DEFAULT 0,
                    enabled BOOLEAN DEFAULT 1
                )
            """)

            # 迁移：新增表格同步字段到 reminder_config（必须在 CREATE TABLE 之后）
            for col in ("spreadsheet_token TEXT", "spreadsheet_url TEXT", "spreadsheet_sheet_id TEXT"):
                try:
                    cursor.execute(f"ALTER TABLE reminder_config ADD COLUMN {col}")
                except Exception:
                    pass

            logger.info("Database initialized successfully")

    # ==================== Todo操作 ====================

    def add_todo(self, todo: Todo) -> int:
        """添加待办事项"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO todos (chat_id, user_id, user_name, content, deadline,
                                   assignee_id, assignee_name, spreadsheet_synced)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """, (todo.chat_id, todo.user_id, todo.user_name, todo.content, todo.deadline,
                  todo.assignee_id, todo.assignee_name))

            todo_id = cursor.lastrowid
            logger.info(f"Added todo {todo_id}: {todo.content}")
            return todo_id

    def get_todo_by_id(self, todo_id: int) -> Optional[Todo]:
        """根据ID获取待办"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM todos WHERE id = ? AND sheet_deleted = 0", (todo_id,))
            row = cursor.fetchone()

            if row:
                return Todo.from_dict(dict(row))
            return None

    def get_todos_by_chat(self, chat_id: str, include_completed: bool = False) -> List[Todo]:
        """获取群组的待办列表"""
        with self.get_connection() as conn:
            cursor = conn.cursor()

            if include_completed:
                cursor.execute("""
                    SELECT * FROM todos
                    WHERE chat_id = ? AND sheet_deleted = 0
                    ORDER BY CASE WHEN deadline = '' THEN 1 ELSE 0 END,
                             deadline ASC, created_at ASC, id ASC
                """, (chat_id,))
            else:
                cursor.execute("""
                    SELECT * FROM todos
                    WHERE chat_id = ? AND sheet_deleted = 0 AND completed = 0
                    ORDER BY CASE WHEN deadline = '' THEN 1 ELSE 0 END,
                             deadline ASC, created_at ASC, id ASC
                """, (chat_id,))

            rows = cursor.fetchall()
            return [Todo.from_dict(dict(row)) for row in rows]

    def get_todos_by_deadline(self, deadline: date, reminded: bool = False) -> List[Todo]:
        """获取指定日期到期的待办（兼容含时间的 deadline 字符串）"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM todos
                WHERE date(deadline) = ? AND completed = 0 AND sheet_deleted = 0 AND reminded_daily = ?
                ORDER BY chat_id, created_at ASC
            """, (deadline.strftime('%Y-%m-%d'), 1 if reminded else 0))

            rows = cursor.fetchall()
            return [Todo.from_dict(dict(row)) for row in rows]

    def complete_todo(self, todo_id: int) -> bool:
        """标记待办为完成"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE todos
                SET completed = 1, completed_at = ?
                WHERE id = ?
            """, (datetime.now().isoformat(), todo_id))

            success = cursor.rowcount > 0
            if success:
                logger.info(f"Completed todo {todo_id}")
            return success

    def update_todo_content(self, todo_id: int, new_content: str) -> bool:
        """更新待办内容"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE todos SET content = ? WHERE id = ?", (new_content, todo_id))
            success = cursor.rowcount > 0
            if success:
                logger.info(f"Updated todo {todo_id} content")
            return success

    def update_todo_deadline(self, todo_id: int, new_deadline: str) -> bool:
        """更新待办截止时间"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE todos SET deadline = ?, reminded_daily = 0 WHERE id = ?",
                           (new_deadline, todo_id))
            success = cursor.rowcount > 0
            if success:
                logger.info(f"Updated todo {todo_id} deadline to {new_deadline}")
            return success

    def get_todo_stats(self, chat_id: str) -> dict:
        """获取群组待办统计信息"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            today = date.today().strftime('%Y-%m-%d')

            cursor.execute("SELECT COUNT(*) as cnt FROM todos WHERE chat_id = ? AND sheet_deleted = 0", (chat_id,))
            total = cursor.fetchone()['cnt']

            cursor.execute("SELECT COUNT(*) as cnt FROM todos WHERE chat_id = ? AND sheet_deleted = 0 AND completed = 1",
                           (chat_id,))
            completed = cursor.fetchone()['cnt']

            cursor.execute("""SELECT COUNT(*) as cnt FROM todos
                WHERE chat_id = ? AND sheet_deleted = 0 AND completed = 0
                AND deadline IS NOT NULL AND deadline != ''
                AND date(deadline) < ?""", (chat_id, today))
            overdue = cursor.fetchone()['cnt']

            cursor.execute("""SELECT COUNT(*) as cnt FROM todos
                WHERE chat_id = ? AND sheet_deleted = 0 AND completed = 0
                AND date(deadline) = ?""", (chat_id, today))
            due_today = cursor.fetchone()['cnt']

            cursor.execute("""SELECT user_name, COUNT(*) as total,
                SUM(CASE WHEN completed = 1 THEN 1 ELSE 0 END) as done
                FROM todos WHERE chat_id = ? AND sheet_deleted = 0 AND completed = 0
                GROUP BY user_id, user_name ORDER BY total DESC LIMIT 5""", (chat_id,))
            creators = [dict(r) for r in cursor.fetchall()]

            return {
                'total': total,
                'completed': completed,
                'active': total - completed,
                'overdue': overdue,
                'due_today': due_today,
                'creators': creators,
            }

    def delete_todo(self, todo_id: int) -> bool:
        """删除待办"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("UPDATE todos SET sheet_deleted = 1 WHERE id = ? AND sheet_deleted = 0", (todo_id,))

            success = cursor.rowcount > 0
            if success:
                logger.info(f"Deleted todo {todo_id}")
            return success

    def mark_reminded(self, todo_id: int) -> bool:
        """标记待办已提醒"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE todos
                SET reminded_daily = 1
                WHERE id = ?
            """, (todo_id,))

            return cursor.rowcount > 0

    # ==================== ReminderConfig操作 ====================

    def get_reminder_config(self, chat_id: str) -> ReminderConfig:
        """获取群组的提醒配置"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM reminder_config WHERE chat_id = ?", (chat_id,))
            row = cursor.fetchone()

            if row:
                return ReminderConfig.from_dict(dict(row))
            else:
                # 返回默认配置
                return ReminderConfig(chat_id=chat_id)

    def save_reminder_config(self, config: ReminderConfig) -> bool:
        """保存提醒配置"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO reminder_config
                (chat_id, weekly_day, weekly_hour, weekly_minute,
                 daily_hour, daily_minute, enabled,
                 spreadsheet_token, spreadsheet_url, spreadsheet_sheet_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (config.chat_id, config.weekly_day, config.weekly_hour,
                  config.weekly_minute, config.daily_hour, config.daily_minute,
                  config.enabled, config.spreadsheet_token,
                  config.spreadsheet_url, config.spreadsheet_sheet_id))

            logger.info(f"Saved reminder config for chat {config.chat_id}")
            return True

    def save_spreadsheet_info(self, chat_id: str, token: str, url: str, sheet_id: str) -> bool:
        """保存（或更新）群组关联的飞书表格信息"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            # 确保该群有配置行
            cursor.execute("""
                INSERT OR IGNORE INTO reminder_config (chat_id) VALUES (?)
            """, (chat_id,))
            cursor.execute("""
                UPDATE reminder_config
                SET spreadsheet_token = ?, spreadsheet_url = ?, spreadsheet_sheet_id = ?
                WHERE chat_id = ?
            """, (token, url, sheet_id, chat_id))
            logger.info(f"Saved spreadsheet info for chat {chat_id}: {token}")
            return True

    def get_name_to_open_id_map(self, chat_id: str) -> dict:
        """返回群组内所有已知的 姓名->open_id 映射（从待办记录中收集）"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT user_name, user_id, assignee_name, assignee_id FROM todos WHERE chat_id = ? AND sheet_deleted = 0",
                (chat_id,)
            )
            rows = cursor.fetchall()
            name_map = {}
            for row in rows:
                if row['user_name'] and row['user_id']:
                    name_map[row['user_name']] = row['user_id']
                if row['assignee_name'] and row['assignee_id']:
                    names = str(row['assignee_name']).split(',')
                    ids = str(row['assignee_id']).split(',')
                    for n, i in zip(names, ids):
                        n, i = n.strip(), i.strip()
                        if n and i:
                            name_map[n] = i
            return name_map

    def get_todos_for_spreadsheet_sync(self, chat_id: str) -> List[Todo]:
        """包含软删除的任务，以支持表格撤销删除。"""
        with self.get_connection() as conn:
            rows = conn.execute("SELECT * FROM todos WHERE chat_id = ?", (chat_id,)).fetchall()
            return [Todo.from_dict(dict(row)) for row in rows]

    def mark_spreadsheet_synced(self, chat_id: str, todo_ids: List[int]):
        """记录成功导出的任务，防止把追加失败的新任务误判成表格删除。"""
        with self.get_connection() as conn:
            conn.executemany(
                "UPDATE todos SET spreadsheet_synced = 1 WHERE chat_id = ? AND id = ?",
                [(chat_id, todo_id) for todo_id in todo_ids]
            )

    def get_pending_spreadsheet_todos(self, chat_id: str) -> List[Todo]:
        with self.get_connection() as conn:
            rows = conn.execute("""
                SELECT * FROM todos WHERE chat_id = ? AND sheet_deleted = 0
                AND spreadsheet_synced = 0 ORDER BY id
            """, (chat_id,)).fetchall()
            return [Todo.from_dict(dict(row)) for row in rows]

    def apply_spreadsheet_snapshot(self, chat_id: str, rows: List[dict],
                                   known_ids: set):
        """原子应用已验证的完整快照；只删除读取前已存在且已导出的任务。"""
        seen_ids = {row['task_id'] for row in rows}
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            for row in rows:
                conn.execute("""
                    UPDATE todos SET content = ?, deadline = ?,
                        assignee_name = ?, assignee_id = ?,
                        reminded_daily = CASE
                            WHEN deadline != ? OR (completed = 1 AND ? = 0)
                            THEN 0 ELSE reminded_daily END,
                        completed_at = CASE
                            WHEN ? = 0 THEN NULL
                            WHEN completed = 0 THEN ? ELSE completed_at END,
                        completed = ?, sheet_deleted = ?, spreadsheet_synced = 1
                    WHERE chat_id = ? AND id = ?
                """, (row['content'], row['deadline'], row['assignee_name'],
                      row['assignee_id'], row['deadline'], row['completed'],
                      row['completed'], now, row['completed'], row['deleted'],
                      chat_id, row['task_id']))
            conn.executemany("""
                UPDATE todos SET sheet_deleted = 1
                WHERE chat_id = ? AND id = ? AND spreadsheet_synced = 1
            """, [(chat_id, todo_id) for todo_id in known_ids - seen_ids])

    def get_spreadsheet_chats(self) -> List[str]:
        """包括全部任务已完成/删除的群，以便同步重新打开的任务。"""
        with self.get_connection() as conn:
            rows = conn.execute("""
                SELECT chat_id FROM reminder_config
                WHERE spreadsheet_token IS NOT NULL AND spreadsheet_token != ''
            """).fetchall()
            return [row['chat_id'] for row in rows]

    def get_all_enabled_chats(self) -> List[str]:
        """获取所有启用提醒的群组"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT DISTINCT chat_id FROM reminder_config WHERE enabled = 1
            """)

            rows = cursor.fetchall()
            return [row['chat_id'] for row in rows]

    def get_all_active_chats(self) -> List[str]:
        """获取所有有待办的群组（包括未设置配置的）"""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT DISTINCT chat_id FROM todos WHERE completed = 0 AND sheet_deleted = 0
                UNION
                SELECT chat_id FROM reminder_config
                WHERE spreadsheet_token IS NOT NULL AND spreadsheet_token != ''
            """)

            rows = cursor.fetchall()
            return [row['chat_id'] for row in rows]
