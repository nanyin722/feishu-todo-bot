"""
飞书API客户端封装
"""
import json
import logging
import re
from typing import Optional, Dict, Any, List, Tuple

import lark_oapi as lark
from lark_oapi.api.im.v1 import *

logger = logging.getLogger(__name__)


class FeishuClient:
    """飞书客户端"""

    def __init__(self, app_id: str, app_secret: str, folder_token: str = ''):
        self.app_id = app_id
        self.app_secret = app_secret
        self.folder_token = folder_token
        self.client = lark.Client.builder() \
            .app_id(app_id) \
            .app_secret(app_secret) \
            .log_level(lark.LogLevel.INFO) \
            .build()
        self._bot_open_id = None  # 机器人自身 open_id，懒加载

    @property
    def bot_open_id(self) -> Optional[str]:
        """获取机器人自身的 open_id（懒加载）"""
        if self._bot_open_id is None:
            self._bot_open_id = self._fetch_bot_open_id()
        return self._bot_open_id

    def _fetch_bot_open_id(self) -> Optional[str]:
        """通过 /bot/v3/info 获取机器人自身的 open_id"""
        try:
            import requests
            token = self._get_tenant_access_token()
            if not token:
                return None
            resp = requests.get(
                "https://open.feishu.cn/open-apis/bot/v3/info",
                headers={"Authorization": f"Bearer {token}"}
            )
            data = resp.json()
            if data.get("code") == 0:
                return data.get("bot", {}).get("open_id")
            logger.warning(f"Failed to get bot info: {data}")
            return None
        except Exception as e:
            logger.error(f"Error fetching bot open_id: {e}")
            return None

    def send_message(self, receive_id: str, msg_type: str, content: str,
                     receive_id_type: str = "chat_id") -> bool:
        """
        发送消息到群组

        Args:
            receive_id: 接收者ID（群组ID或用户ID）
            msg_type: 消息类型（text, post等）
            content: 消息内容（JSON字符串）
            receive_id_type: 接收者ID类型（chat_id, open_id, user_id等）

        Returns:
            是否发送成功
        """
        try:
            request = CreateMessageRequest.builder() \
                .receive_id_type(receive_id_type) \
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(receive_id)
                    .msg_type(msg_type)
                    .content(content)
                    .build()
                ) \
                .build()

            response = self.client.im.v1.message.create(request)

            if not response.success():
                logger.error(f"Failed to send message: {response.code} - {response.msg}")
                return False

            logger.info(f"Message sent successfully to {receive_id}")
            return True

        except Exception as e:
            logger.error(f"Error sending message: {e}")
            return False

    def send_text_message(self, chat_id: str, text: str, at_all: bool = False) -> bool:
        """
        发送文本消息

        Args:
            chat_id: 群组ID
            text: 文本内容
            at_all: 是否@所有人

        Returns:
            是否发送成功
        """
        content = {"text": text}

        # 如果需要@所有人
        if at_all:
            content["text"] = f"<at user_id=\"all\">所有人</at> {text}"

        return self.send_message(chat_id, "text", json.dumps(content))

    def send_text_message_with_at_users(self, chat_id: str, text: str,
                                        at_open_ids: List[str]) -> bool:
        """
        发送文本消息并@指定用户

        Args:
            chat_id: 群组ID
            text: 文本内容
            at_open_ids: 需要@的用户 open_id 列表

        Returns:
            是否发送成功
        """
        if not at_open_ids:
            return self.send_text_message(chat_id, text)

        at_tags = " ".join(
            f"<at user_id=\"{oid}\"></at>" for oid in at_open_ids
        )
        content = {"text": f"{at_tags} {text}"}
        return self.send_message(chat_id, "text", json.dumps(content))

    def send_rich_text_message(self, chat_id: str, title: str,
                               content_lines: list, at_all: bool = False) -> bool:
        """
        发送富文本消息

        Args:
            chat_id: 群组ID
            title: 标题
            content_lines: 内容行列表，每行是一个包含文本元素的列表
            at_all: 是否@所有人

        Returns:
            是否发送成功
        """
        # 如果需要@所有人，在标题前添加
        if at_all:
            at_element = [{
                "tag": "at",
                "user_id": "all"
            }]
            # 在第一行前添加@所有人
            if content_lines:
                content_lines = [at_element] + content_lines
            else:
                content_lines = [at_element]

        post_content = {
            "zh_cn": {
                "title": title,
                "content": content_lines
            }
        }

        content = {"post": post_content}

        return self.send_message(chat_id, "post", json.dumps(content))

    def get_chat_info(self, chat_id: str) -> Optional[Dict[str, Any]]:
        """
        获取群组信息

        Args:
            chat_id: 群组ID

        Returns:
            群组信息字典，失败返回None
        """
        try:
            request = GetChatRequest.builder() \
                .chat_id(chat_id) \
                .build()

            response = self.client.im.v1.chat.get(request)

            if not response.success():
                logger.error(f"Failed to get chat info: {response.code} - {response.msg}")
                return None

            return response.data

        except Exception as e:
            logger.error(f"Error getting chat info: {e}")
            return None

    def get_user_info(self, user_id: str, user_id_type: str = "open_id") -> Optional[Dict[str, Any]]:
        """
        获取用户信息

        Args:
            user_id: 用户ID
            user_id_type: 用户ID类型（open_id, user_id, union_id）

        Returns:
            用户信息字典，失败返回None
        """
        try:
            # 这里需要使用contact API，简化版本先返回None
            # 实际使用时需要添加相应的权限和API调用
            logger.info(f"Get user info for {user_id} (type: {user_id_type})")
            return {"user_id": user_id}

        except Exception as e:
            logger.error(f"Error getting user info: {e}")
            return None

    def read_spreadsheet_todos(self, spreadsheet_token: str, sheet_id: str) -> Optional[list]:
        """读取并校验完整工作表；None 表示失败，[] 才表示已确认的空表。"""
        try:
            import requests
            token = self._get_tenant_access_token()
            if not token:
                return None
            headers = {"Authorization": f"Bearer {token}"}
            base_url = ("https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
                        f"/{spreadsheet_token}")
            meta_resp = requests.get(f"{base_url}/metainfo", headers=headers, timeout=15)
            meta_resp.raise_for_status()
            metadata = meta_resp.json()
            if metadata.get('code') != 0:
                return None
            sheet = next((item for item in metadata.get('data', {}).get('sheets', [])
                          if item.get('sheetId') == sheet_id), None)
            if not sheet or not isinstance(sheet.get('rowCount'), int) or sheet['rowCount'] < 1:
                logger.warning('Missing spreadsheet dimensions; refusing partial snapshot')
                return None

            result = []
            seen_ids = set()
            display_header = ''
            system_id_header = ''
            for start in range(1, sheet['rowCount'] + 1, 500):
                end = min(start + 499, sheet['rowCount'])
                resp = requests.get(
                    f"{base_url}/values/{sheet_id}!A{start}:H{end}",
                    headers=headers, params={'dateTimeRenderOption': 'FormattedString',
                                             'valueRenderOption': 'ToString'},
                    timeout=15
                )
                resp.raise_for_status()
                data = resp.json()
                value_range = data.get('data', {}).get('valueRange')
                if data.get('code') != 0 or not isinstance(value_range, dict):
                    return None
                rows = value_range.get('values', []) or []
                if not isinstance(rows, list):
                    return None
                first_data_row = start
                if start == 1:
                    if not rows or rows[0][:6] != [
                            '任务ID', '内容', '负责人', '创建时间', '截止时间', '状态']:
                        logger.warning('Unexpected spreadsheet header; refusing snapshot')
                        return None
                    display_header = rows[0][0]
                    system_id_header = rows[0][7] if len(rows[0]) > 7 else ''
                    rows = rows[1:]
                    first_data_row = 2
                for offset, row in enumerate(rows):
                    if not isinstance(row, list):
                        return None
                    if not any(cell is not None and cell != '' for cell in row[:7]):
                        continue
                    padded = row + [''] * max(0, 8 - len(row))
                    stable_id = padded[7] if system_id_header == '系统任务ID' else padded[0]
                    raw_id = str(stable_id).strip() if stable_id is not None else ''
                    if not re.fullmatch(r'[1-9]\d*(?:\.0+)?', raw_id):
                        logger.warning('Invalid task ID in spreadsheet; refusing snapshot')
                        return None
                    task_id = int(raw_id.split('.')[0])
                    if task_id in seen_ids:
                        return None
                    seen_ids.add(task_id)
                    # 不将富文本/人员对象错误地转成字符串再覆盖数据库。
                    if any(isinstance(cell, (list, dict)) for cell in padded[:6]):
                        return None
                    result.append({
                        'task_id': task_id,
                        'row_number': first_data_row + offset,
                        'content': str(padded[1] or ''),
                        'assignee_name': str(padded[2] or ''),
                        'deadline': padded[4] if padded[4] is not None else '',
                        'status': str(padded[5] or '进行中'),
                        'display_number': padded[0] if system_id_header == '系统任务ID' else padded[7],
                        'display_header': display_header,
                        'system_id_header': system_id_header,
                    })
            return result
        except Exception:
            logger.exception('Failed to read complete spreadsheet snapshot')
            return None

    def get_first_sheet_id(self, spreadsheet_token: str) -> Optional[str]:
        """从已有表格 token 获取第一个工作表的 sheet_id"""
        try:
            import requests
            token = self._get_tenant_access_token()
            if not token:
                return None
            resp = requests.get(
                f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
                f"/{spreadsheet_token}/metainfo",
                headers={"Authorization": f"Bearer {token}"},
                timeout=15
            )
            data = resp.json()
            if data.get("code") == 0:
                sheets = data.get("data", {}).get("sheets", [])
                return sheets[0].get("sheetId") if sheets else None
            logger.warning(f"Failed to get metainfo for {spreadsheet_token}: {data}")
            return None
        except Exception as e:
            logger.error(f"Error getting sheet_id: {e}")
            return None

    def create_todo_spreadsheet(self, chat_id: str, todos: list,
                                user_id: str = None) -> Optional[Tuple[str, str, str]]:
        """
        创建飞书电子表格并写入待办数据

        Args:
            chat_id: 群组ID（用于表格标题）
            todos: Todo 对象列表

        Returns:
            (spreadsheet_url, spreadsheet_token, sheet_id)，失败返回 None
        """
        try:
            import requests
            from datetime import datetime as dt

            # 获取访问令牌
            token = self._get_tenant_access_token()
            if not token:
                logger.error("Failed to get tenant access token")
                return None

            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8"
            }

            # 1. 创建电子表格
            title = f"待办列表 {dt.now().strftime('%Y-%m-%d %H:%M')}"
            create_body = {"title": title}
            if self.folder_token:
                create_body["folder_token"] = self.folder_token
            create_resp = requests.post(
                "https://open.feishu.cn/open-apis/sheets/v3/spreadsheets",
                headers=headers,
                json=create_body
            )
            try:
                create_data = create_resp.json()
            except Exception as e:
                logger.error(f"Failed to parse create response: {e}, raw: {create_resp.text[:200]}")
                return None

            if create_data.get("code") != 0:
                logger.error(f"Failed to create spreadsheet: {create_data}")
                return None

            spreadsheet_token = create_data["data"]["spreadsheet"]["spreadsheet_token"]
            spreadsheet_url = create_data["data"]["spreadsheet"]["url"]
            logger.info(f"Created spreadsheet: {spreadsheet_token}")

            # 2. 通过 v2 metainfo 接口获取真实 sheetId
            sheet_id = None
            try:
                meta_resp = requests.get(
                    f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
                    f"/{spreadsheet_token}/metainfo",
                    headers=headers
                )
                meta_data = meta_resp.json()
                if meta_data.get("code") == 0:
                    sheets = meta_data.get("data", {}).get("sheets", [])
                    sheet_id = sheets[0].get("sheetId") if sheets else None
                if not sheet_id:
                    logger.error(f"Could not get sheetId from metainfo: {meta_data}")
                    return None
            except Exception as e:
                logger.error(f"Failed to get metainfo: {e}")
                return None

            logger.info(f"Got sheetId: {sheet_id}")

            # 3. 写入表头 + 数据
            if not self._write_spreadsheet_data(spreadsheet_token, sheet_id, todos, headers):
                return None

            # 4. 权限设置（飞书限制，跳过 API 调用，由用户手动分享）
            logger.info(f"Spreadsheet created: {spreadsheet_token}, manual sharing required")

            return (spreadsheet_url, spreadsheet_token, sheet_id)

        except Exception as e:
            logger.error(f"Error creating todo spreadsheet: {e}", exc_info=True)
            return None

    def update_todo_spreadsheet(self, spreadsheet_token: str, sheet_id: str, todos: list) -> bool:
        """
        更新已有飞书电子表格的待办数据（保留用户手动填写的备注列）
        """
        try:
            import requests

            token = self._get_tenant_access_token()
            if not token:
                return False

            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8"
            }

            # 1. 读取现有备注列（G列）
            existing_notes = {}
            try:
                read_range = f"{sheet_id}!A1:H1000"
                read_resp = requests.get(
                    f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
                    f"/{spreadsheet_token}/values/{read_range}",
                    headers=headers
                )
                read_data = read_resp.json()
                if read_data.get("code") == 0:
                    rows = read_data.get("data", {}).get("valueRange", {}).get("values", []) or []
                    system_ids_in_h = bool(rows and len(rows[0]) > 7
                                           and rows[0][7] == '系统任务ID')
                    for row in rows[1:]:
                        if row:
                            try:
                                raw_id = row[7] if system_ids_in_h and len(row) > 7 else row[0]
                                task_id = int(str(raw_id))
                                note = row[6] if len(row) > 6 else ""
                                if task_id:
                                    existing_notes[task_id] = note or ""
                            except (ValueError, TypeError):
                                pass
            except Exception as e:
                logger.warning(f"Failed to read existing notes: {e}")

            # 2. 清除旧数据
            try:
                requests.post(
                    f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
                    f"/{spreadsheet_token}/values_batch_clear",
                    headers=headers,
                    json={"ranges": [f"{sheet_id}!A1:H1000"]}
                )
            except Exception as e:
                logger.warning(f"Failed to clear spreadsheet: {e}")

            # 3. 重写数据
            self._write_spreadsheet_data(spreadsheet_token, sheet_id, todos, headers, existing_notes)

            logger.info(f"Spreadsheet {spreadsheet_token} updated: {len(todos)} todos")
            return True

        except Exception as e:
            logger.error(f"Error updating spreadsheet: {e}", exc_info=True)
            return False

    def update_spreadsheet_display_numbers(self, spreadsheet_token: str, sheet_id: str,
                                           rows: list) -> bool:
        """Store sequential sheet numbers in column A and stable task IDs in H."""
        sorted_rows = sorted(rows, key=lambda row: row['row_number'])
        numbers_are_current = all(
            str(row.get('display_number', '')).strip() in (str(index), f'{index}.0')
            and str(row.get('task_id', '')).strip() == str(row.get('stable_task_id', row.get('task_id', '')))
            and row.get('system_id_header') == '系统任务ID'
            for index, row in enumerate(sorted_rows, 1)
        )
        if numbers_are_current:
            return self.hide_system_id_column(spreadsheet_token, sheet_id)
        try:
            import requests
            token = self._get_tenant_access_token()
            if not token:
                return False
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8"
            }
            last_row = max((row['row_number'] for row in sorted_rows), default=1)
            if last_row < 2:
                for cell, value in (("H1", "系统任务ID"), ("A1", "任务ID")):
                    response = requests.put(
                        f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values",
                        headers=headers,
                        json={"valueRange": {"range": f"{sheet_id}!{cell}", "values": [[value]]}},
                        timeout=15
                    )
                    if response.json().get("code") != 0:
                        return False
                return self.hide_system_id_column(spreadsheet_token, sheet_id)
            numbers_by_row = {row['row_number']: index
                              for index, row in enumerate(sorted_rows, 1)}
            ids_by_row = {row['row_number']: row['task_id'] for row in sorted_rows}
            system_ids = [["系统任务ID"]]
            system_ids.extend([[ids_by_row.get(row_number, "")]
                               for row_number in range(2, last_row + 1)])
            response = requests.put(
                f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values",
                headers=headers,
                json={"valueRange": {"range": f"{sheet_id}!H1:H{last_row}", "values": system_ids}},
                timeout=15
            )
            if response.json().get("code") != 0:
                logger.warning("Failed to preserve stable IDs in spreadsheet column H")
                return False
            display_numbers = [["任务ID"]]
            display_numbers.extend([[numbers_by_row.get(row_number, "")]
                                    for row_number in range(2, last_row + 1)])
            response = requests.put(
                f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values",
                headers=headers,
                json={"valueRange": {"range": f"{sheet_id}!A1:A{last_row}",
                                     "values": display_numbers}},
                timeout=15
            )
            if response.json().get("code") != 0:
                logger.warning("Failed to write sequential IDs in spreadsheet column A")
                return False
            return self.hide_system_id_column(spreadsheet_token, sheet_id)
        except Exception:
            logger.exception("Failed to refresh per-sheet task IDs")
            return False

    def hide_system_id_column(self, spreadsheet_token: str, sheet_id: str) -> bool:
        try:
            import requests
            token = self._get_tenant_access_token()
            if not token:
                return False
            response = requests.put(
                f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/dimension_range",
                headers={"Authorization": f"Bearer {token}",
                         "Content-Type": "application/json; charset=utf-8"},
                json={"dimension": {"sheetId": sheet_id, "majorDimension": "COLUMNS",
                                    "startIndex": 8, "endIndex": 8},
                      "dimensionProperties": {"visible": False}},
                timeout=15
            )
            if response.json().get("code") != 0:
                logger.warning("Could not hide system task ID column H")
                return False
            return True
        except Exception:
            logger.exception("Failed to hide system task ID column H")
            return False

    def append_todo_row(self, spreadsheet_token: str, sheet_id: str,
                        todo, todo_id: int) -> bool:
        """在表格末尾追加一行待办（不覆盖已有数据）"""
        try:
            import requests

            token = self._get_tenant_access_token()
            if not token:
                return False

            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8"
            }

            # 完整读取并确认末行，读取失败绝不从第二行覆盖已有任务。
            rows = self.read_spreadsheet_todos(spreadsheet_token, sheet_id)
            if rows is None:
                return False
            if any(row['task_id'] == todo_id for row in rows):
                return True  # 上次写入成功但响应丢失，重试不能产生重复任务。
            if not self.update_spreadsheet_display_numbers(spreadsheet_token, sheet_id, rows):
                return False
            next_row = max((row['row_number'] for row in rows), default=1) + 1
            display_number = len(rows) + 1

            # 写入新行
            status = "完成" if todo.completed else "进行中"
            row_data = [
                display_number,
                todo.content or "",
                todo.assignee_name or todo.user_name or "",
                todo.created_at and self._to_cst(todo.created_at) or "",
                todo.deadline or "未设置",
                status,
                "",
                str(todo_id)
            ]

            range_str = f"{sheet_id}!A{next_row}:H{next_row}"
            write_resp = requests.put(
                f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
                f"/{spreadsheet_token}/values",
                headers=headers,
                json={"valueRange": {"range": range_str, "values": [row_data]}},
                timeout=15
            )
            try:
                write_data = write_resp.json()
            except Exception as e:
                logger.error(f"Failed to parse append response: {e}, raw: {write_resp.text[:200]}")
                return False

            if write_data.get("code") != 0:
                logger.error(f"Failed to append todo row: {write_data}")
                return False

            logger.info(f"Appended todo {todo_id} to row {next_row}")
            if not self.set_status_dropdown(spreadsheet_token, sheet_id, next_row, next_row):
                logger.warning('Task appended, but status dropdown setup failed')
            return True

        except Exception as e:
            logger.error(f"Error appending todo row: {e}", exc_info=True)
            return False

    def update_todo_content_row(self, spreadsheet_token: str, sheet_id: str,
                                todo_id: int, new_content: str) -> bool:
        """更新表格中指定任务的内容列（B列）"""
        return self._update_todo_column(spreadsheet_token, sheet_id, todo_id, 'B', new_content)

    def update_todo_deadline_row(self, spreadsheet_token: str, sheet_id: str,
                                 todo_id: int, new_deadline: str) -> bool:
        """更新表格中指定任务的截止时间列（E列）"""
        return self._update_todo_column(spreadsheet_token, sheet_id, todo_id, 'E', new_deadline)

    def _update_todo_column(self, spreadsheet_token: str, sheet_id: str,
                            todo_id: int, column: str, value: str) -> bool:
        """更新表格中指定任务的某一列"""
        try:
            import requests

            token = self._get_tenant_access_token()
            if not token:
                return False

            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8"
            }

            rows = self.read_spreadsheet_todos(spreadsheet_token, sheet_id)
            if rows is None:
                return False
            target_row = next((row['row_number'] for row in rows
                               if row['task_id'] == todo_id), None)

            if not target_row:
                logger.warning(f"Todo {todo_id} not found in spreadsheet, skipping column update")
                return False

            range_str = f"{sheet_id}!{column}{target_row}:{column}{target_row}"
            write_resp = requests.put(
                f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
                f"/{spreadsheet_token}/values",
                headers=headers,
                json={"valueRange": {"range": range_str, "values": [[value]]}},
                timeout=15
            )
            try:
                write_data = write_resp.json()
            except Exception as e:
                logger.error(f"Failed to parse column update response: {e}")
                return False

            if write_data.get("code") != 0:
                logger.error(f"Failed to update column {column} for todo {todo_id}: {write_data}")
                return False

            logger.info(f"Updated todo {todo_id} column {column} at row {target_row}")
            return True

        except Exception as e:
            logger.error(f"Error updating todo column: {e}", exc_info=True)
            return False

    def update_todo_status_row(self, spreadsheet_token: str, sheet_id: str,
                               todo_id: int, status: str) -> bool:
        """仅更新状态单元格，保留手动编辑的其他列和备注。"""
        return self._update_todo_column(spreadsheet_token, sheet_id, todo_id, 'F', status)

    def _write_spreadsheet_data(self, spreadsheet_token: str, sheet_id: str,
                                todos: list, headers: dict,
                                existing_notes: dict = None) -> bool:
        """写入表头和待办数据"""
        try:
            import requests

            if existing_notes is None:
                existing_notes = {}

            header = [["任务ID", "内容", "负责人", "创建时间", "截止时间", "状态", "备注", "系统任务ID"]]
            rows = []
            for todo in todos:
                status = "完成" if todo.completed else "进行中"
                note = existing_notes.get(todo.id, "")
                rows.append([
                    len(rows) + 1,
                    todo.content or "",
                    todo.assignee_name or todo.user_name or "",
                    self._to_cst(todo.created_at or ""),
                    todo.deadline or "未设置",
                    status,
                    note,
                    str(todo.id)
                ])

            all_rows = header + rows
            end_row = max(len(all_rows), 1)
            range_str = f"{sheet_id}!A1:H{end_row}"

            write_resp = requests.put(
                f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets"
                f"/{spreadsheet_token}/values",
                headers=headers,
                json={
                    "valueRange": {
                        "range": range_str,
                        "values": all_rows
                    }
                }
            )
            try:
                write_data = write_resp.json()
            except Exception as e:
                logger.error(f"Failed to parse write response: {e}, raw: {write_resp.text[:200]}")
                return False

            if write_data.get("code") != 0:
                logger.error(f"Failed to write spreadsheet data: {write_data}")
                return False

            logger.info(f"Spreadsheet data written: {len(rows)} rows")
            return True

        except Exception as e:
            logger.error(f"Error writing spreadsheet data: {e}", exc_info=True)
            return False

    def set_status_dropdown(self, spreadsheet_token: str, sheet_id: str,
                            start_row: int = 2, end_row: int = None) -> bool:
        try:
            import requests
            token = self._get_tenant_access_token()
            if not token:
                return False
            headers = {'Authorization': f'Bearer {token}',
                       'Content-Type': 'application/json; charset=utf-8'}
            base_url = ('https://open.feishu.cn/open-apis/sheets/v2/spreadsheets'
                        f'/{spreadsheet_token}')
            if end_row is None:
                response = requests.get(f'{base_url}/metainfo', headers=headers, timeout=15)
                response.raise_for_status()
                metadata = response.json()
                if metadata.get('code') != 0:
                    return False
                sheet = next((sheet for sheet in metadata.get('data', {}).get('sheets', [])
                              if sheet.get('sheetId') == sheet_id), None)
                if not sheet or not isinstance(sheet.get('rowCount'), int):
                    return False
                end_row = sheet['rowCount']
            if start_row < 2 or end_row < start_row:
                return False
            for batch_start in range(start_row, end_row + 1, 5000):
                batch_end = min(batch_start + 4999, end_row)
                response = requests.post(
                    f'{base_url}/dataValidation', headers=headers,
                    json={'range': f'{sheet_id}!F{batch_start}:F{batch_end}',
                          'dataValidationType': 'list',
                          'dataValidation': {'conditionValues': ['完成', '进行中'],
                                             'options': {'multipleValues': False,
                                                         'highlightValidData': True,
                                                         'colors': ['#34C759', '#FFCC00']}}},
                    timeout=15
                )
                response.raise_for_status()
                data = response.json()
                if data.get('code') != 0:
                    logger.warning('Status dropdown setup rejected: code=%s, http_status=%s',
                                   data.get('code'), response.status_code)
                    return False
            return True
        except Exception:
            logger.warning('Failed to configure status dropdown')
            return False

    @staticmethod
    def _to_cst(utc_str: str) -> str:
        """将 UTC 时间字符串转为北京时间（UTC+8）显示"""
        if not utc_str:
            return utc_str
        try:
            from datetime import datetime, timedelta
            dt = datetime.strptime(str(utc_str)[:19], '%Y-%m-%d %H:%M:%S')
            return (dt + timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            return utc_str

    def _get_tenant_access_token(self) -> Optional[str]:
        """获取租户访问令牌"""
        try:
            import requests
            resp = requests.post(
                "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                json={"app_id": self.app_id, "app_secret": self.app_secret},
                timeout=15
            )
            data = resp.json()
            if data.get("code") == 0:
                return data.get("tenant_access_token")
            logger.error(f"Failed to get tenant access token: {data}")
            return None
        except Exception as e:
            logger.error(f"Error getting tenant access token: {e}")
            return None
