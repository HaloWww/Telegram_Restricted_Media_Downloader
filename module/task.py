# coding=UTF-8
# Author:Gentlesprite
# Software:PyCharm
# Time:2025/2/27 17:38
# File:task.py
import os
import sys
import json
import math

from functools import wraps
from typing import Union, Optional, Callable

import pyrogram

from module import console, log
from module.language import _t
from module.stdio import MetaData
from module.parser import PARSE_ARGS
from module.enums import (
    DownloadStatus,
    UploadStatus,
    KeyWord
)


class DownloadTask:
    LINK_INFO: dict = {}
    COMPLETE_LINK: set = set()

    def __init__(
            self,
            link: str,
            link_type: Union[str, None],
            member_num: int,
            complete_num: int,
            file_name: set,
            error_msg: dict
    ):
        DownloadTask.COMPLETE_LINK.discard(link)
        DownloadTask.LINK_INFO[link] = {
            'link_type': link_type,
            'member_num': member_num,
            'complete_num': complete_num,
            'file_name': file_name,
            'error_msg': error_msg
        }

    def on_create_task(func):
        @wraps(func)
        async def wrapper(self, *args, **kwargs):
            message_ids = kwargs.get('message_ids') if 'message_ids' in kwargs else (args[0] if args else None)
            link = message_ids
            if isinstance(message_ids, pyrogram.types.Message):
                chat_id = getattr(getattr(message_ids, 'chat', None), 'id', None)
                message_link = getattr(message_ids, 'link', None)
                link = message_link if message_link else f'{chat_id}/{message_ids.id}'
            retry = kwargs.get('retry') or (args[1] if len(args) > 1 else None)
            if not retry or not retry.get('count') or link not in DownloadTask.LINK_INFO:
                DownloadTask(link=link, link_type=None, member_num=0, complete_num=0, file_name=set(), error_msg={})
            res: dict = await func(self, *args, **kwargs)
            if res['status'] == DownloadStatus.FAILURE:
                e_code = res['e_code']
                DownloadTask.set(link=link, key='error_msg', value=e_code)
                self.bot_task_link.discard(link)
                reason: str = e_code.get('error_msg')
                if reason:
                    log.error(
                        f'{_t(KeyWord.DOWNLOAD_TASK)}'
                        f'{_t(KeyWord.LINK)}:"{link}"{reason},'
                        f'{_t(KeyWord.REASON)}:"{e_code.get("all_member")}",'
                        f'{_t(KeyWord.STATUS)}:{_t(DownloadStatus.FAILURE)}。'
                    )
                else:
                    log.warning(
                        f'{_t(KeyWord.DOWNLOAD_TASK)}'
                        f'{_t(KeyWord.LINK)}:"{link}"{e_code.get("all_member")},'
                        f'{_t(KeyWord.STATUS)}:{_t(DownloadStatus.FAILURE)}。'
                    )
            return res

        return wrapper

    def on_complete(func):
        @wraps(func)
        async def wrapper(self, *args, **kwargs):
            res = await func(self, *args, **kwargs)
            if all(i is None for i in res):
                return None
            link, file_name = res
            info = DownloadTask.LINK_INFO[link]
            info['file_name'].add(file_name)
            info['complete_num'] = len(info['file_name'])
            if info['member_num'] == info['complete_num']:
                self.bot_task_link.discard(link)
                if link in DownloadTask.COMPLETE_LINK:
                    return res
                console.log(
                    f'{_t(KeyWord.DOWNLOAD_TASK)}'
                    f'{_t(KeyWord.LINK)}:"{link}",'
                    f'{_t(KeyWord.STATUS)}:{_t(DownloadStatus.SUCCESS)}。'
                )
                info['error_msg'] = {}
                DownloadTask.COMPLETE_LINK.add(link)
                self.create_background_task(self.done_notice(
                    f'"{link}"下载完成。', chat_id=info.get('request_user_id'), link=link))
            return res

        return wrapper

    @staticmethod
    def snapshot() -> dict:
        """Copy mutable link records before a report runs on a worker thread."""
        return {
            link: dict(info, file_name=info['file_name'].copy(), error_msg=info['error_msg'].copy())
            for link, info in DownloadTask.LINK_INFO.items()
        }

    @staticmethod
    def get(link: str, key: str) -> Union[str, int, set, dict, None]:
        return DownloadTask.LINK_INFO.get(link).get(key)

    @staticmethod
    def set(link: str, key: str, value):
        DownloadTask.LINK_INFO.get(link)[key] = value

    @staticmethod
    def set_error(link: str, value, key: Union[str, None] = None):
        DownloadTask.LINK_INFO.get(link).get('error_msg')[key if key else 'all_member'] = value


class UploadTask:
    DIRECTORY_NAME: str = PARSE_ARGS.temp or os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), 'temp')
    PART_SIZE: int = 512 * 1024
    TASKS: set = set()
    TASK_COUNTER: int = 0
    NOTIFY: Optional[Callable] = None

    def __init__(
            self,
            chat_id: Union[str, int, None],
            file_path: str,
            file_id: int,
            file_size: int,
            file_part: Union[list],
            status: Union[UploadStatus, str],
            error_msg: Union[str, None] = None,
            with_delete: bool = False,
            media_group_id: Optional[int] = None,
            message_id: Optional[int] = None,
            send_as_media_group: bool = False,
            request_user_id: Optional[int] = None
    ):
        UploadTask.TASKS.add(self)
        UploadTask.TASK_COUNTER += 1
        self.chat_id: Union[str, int, None] = chat_id
        self.file_path: str = file_path
        self.file_name: str = os.path.basename(file_path)
        self.file_id: int = file_id
        self.file_size: int = file_size
        self.file_part: list = file_part
        self.status: Union[UploadStatus, str] = status
        self.error_msg: Union[str, None] = error_msg
        self.with_delete: bool = with_delete
        self.file_total_parts = int(math.ceil(file_size / UploadTask.PART_SIZE))
        self.media_group_id = media_group_id
        self.message_id: Optional[int] = message_id
        self.request_user_id = request_user_id
        self.send_as_media_group: bool = send_as_media_group
        self.sha256: str = ''  # Computed off the event loop before uploading.
        self.prompt: str = ''

    def __setattr__(self, name, value):
        if name.startswith('_'):
            super().__setattr__(name, value)
        else:
            if hasattr(self, name):
                old_value = getattr(self, name)
                if old_value != value:
                    super().__setattr__(name, value)
                    if name == 'status':
                        if value == UploadStatus.PENDING:
                            pass
                        elif value == UploadStatus.UPLOADING:
                            console.log(
                                f'{_t(KeyWord.UPLOAD_TASK)}'
                                f'{_t(KeyWord.CHANNEL)}:"{self.chat_id}",'
                                f'{_t(KeyWord.FILE)}:"{self.file_path}",'
                                f'{_t(KeyWord.SIZE)}:{MetaData.suitable_units_display(self.file_size)},'
                                f'{_t(KeyWord.STATUS)}:{_t(UploadStatus.UPLOADING)}。'
                            )
                        elif value == UploadStatus.SUCCESS:
                            more = '(等待媒体组发送)' if self.media_group_id and self.send_as_media_group else ''
                            console.log(
                                f'{_t(KeyWord.UPLOAD_TASK)}'
                                f'{_t(KeyWord.CHANNEL)}:"{self.chat_id}",'
                                f'{_t(KeyWord.FILE)}:"{self.file_path}",'
                                f'{_t(KeyWord.SIZE)}:{MetaData.suitable_units_display(self.file_size)},'
                                f'{_t(KeyWord.STATUS)}:{_t(UploadStatus.SUCCESS)}{more}。',
                            )
                        elif value == UploadStatus.SENT:
                            self.notice(f'"{self.file_path}" ⬆️ "{self.chat_id}"发送完成。')
                        elif value == UploadStatus.FAILURE:
                            log.error(
                                f'{_t(KeyWord.UPLOAD_TASK)}'
                                f'{_t(KeyWord.CHANNEL)}:"{self.chat_id}",'
                                f'{_t(KeyWord.FILE)}:"{self.file_path}",'
                                f'{_t(KeyWord.SIZE)}:{MetaData.suitable_units_display(self.file_size)},'
                                f'{_t(KeyWord.REASON)}:"{self.error_msg}",'
                                f'{_t(KeyWord.STATUS)}:{_t(str(value))}。'
                            )
                            self.notice(f'"{self.file_path}" ⬆️ "{self.chat_id}"上传失败。')
                    elif name == 'prompt':
                        self.notice(self.prompt)

            else:
                super().__setattr__(name, value)

    def notice(self, message: str):
        if self.NOTIFY:
            self.NOTIFY(message, self.request_user_id)

    @property
    def complete_task(self) -> int:
        complete = []
        for task in UploadTask.TASKS:
            if task.status in (UploadStatus.SUCCESS, UploadStatus.SENT):
                complete.append(task)
        return len(complete)

    def save_json(self):
        temp = self.upload_manager_path + '.tmp'
        with open(file=temp, mode='w', encoding='UTF-8') as f:
            json.dump(
                obj={
                    'file_id': self.file_id,
                    'file_size': self.file_size,
                    'file_part': self.file_part,
                    'file_total_parts': self.file_total_parts
                },
                fp=f,
                ensure_ascii=False
            )
        os.replace(temp, self.upload_manager_path)

    def load_json(self, directory):
        os.makedirs(directory, exist_ok=True)
        self.upload_manager_path = os.path.join(directory, f'{self.sha256}.json')
        try:
            with open(self.upload_manager_path, encoding='UTF-8') as f:
                state = json.load(f)
            if (isinstance(state, dict) and state.get('file_size') == self.file_size
                    and state.get('file_total_parts') == self.file_total_parts
                    and isinstance(state.get('file_id'), int) and isinstance(state.get('file_part'), list)):
                self.file_id = state['file_id']
                self.file_part = state['file_part']
                return
        except (FileNotFoundError, ValueError):
            pass
        self.save_json()

    def update_file_part(self, file_part: int):
        if file_part not in self.file_part and file_part < self.file_total_parts:
            self.file_part.append(file_part)
            self.save_json()

    def get_missing_parts(self) -> list:
        """获取缺失的分片索引。"""
        valid_parts = set()
        for part in self.file_part:
            if isinstance(part, int) and 0 <= part < self.file_total_parts:
                valid_parts.add(part)
            else:
                log.info(f'过滤无效分片索引:{part}(有效范围:0-{self.file_total_parts - 1})。')

        if len(valid_parts) != len(self.file_part):
            self.file_part = sorted(valid_parts)
            self.save_json()
            log.info(f'清理后的分片索引:{valid_parts}。')

        return [part for part in range(self.file_total_parts) if part not in valid_parts]
