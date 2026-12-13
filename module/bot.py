# coding=UTF-8
# Author:Gentlesprite
# Software:PyCharm
# Time:2025/1/24 21:27
# File:bot.py
import os
import copy
import asyncio
import datetime
import calendar
from functools import partial
from typing import List, Dict, Union, Optional, Callable

import pyrogram
from pyrogram.types.messages_and_media import ReplyParameters
from pyrogram.handlers import MessageHandler, CallbackQueryHandler
from pyrogram.errors import (
    FloodWait,
    FloodPremiumWait
)
from pyrogram.errors.exceptions.bad_request_400 import (
    MessageNotModified,
    AccessTokenInvalid
)
from pyrogram.types.bots_and_keyboards import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    CallbackQuery
)

from module import (
    __version__,
    __copyright__,
    __license__,
    console,
    log,
    SOFTWARE_FULL_NAME,
    LINK_PREVIEW_OPTIONS
)
from module.language import _t
from module.stdio import MetaData
from module.task import DownloadTask, UploadTask
from module.config import GlobalConfig
from module.path_tool import safe_scan_directory_file
from module.util import (
    parse_link,
    safe_index,
    safe_message,
    is_allow_upload,
    get_valid_chat_id
)
from module.enums import (
    CalenderKeyboard,
    UploadStatus,
    DownloadType,
    BotCommandText,
    BotMessage,
    BotCallbackText,
    BotButton,
    KeyWord
)


class Bot:
    BOT_NAME: str = 'TRMD_BOT'
    COMMANDS: List[BotCommand] = [
        BotCommand(BotCommandText.HELP[0], BotCommandText.HELP[1]),
        BotCommand(BotCommandText.DOWNLOAD[0], BotCommandText.DOWNLOAD[1].replace('`', '')),
        BotCommand(BotCommandText.TASKS[0], BotCommandText.TASKS[1].replace('`', '')),
        BotCommand(BotCommandText.TABLE[0], BotCommandText.TABLE[1]),
        BotCommand(BotCommandText.FORWARD[0], BotCommandText.FORWARD[1].replace('`', '')),
        BotCommand(BotCommandText.EXIT[0], BotCommandText.EXIT[1]),
        BotCommand(BotCommandText.LISTEN_DOWNLOAD[0], BotCommandText.LISTEN_DOWNLOAD[1].replace('`', '')),
        BotCommand(BotCommandText.LISTEN_FORWARD[0], BotCommandText.LISTEN_FORWARD[1].replace('`', '')),
        BotCommand(BotCommandText.LISTEN_INFO[0], BotCommandText.LISTEN_INFO[1]),
        BotCommand(BotCommandText.UPLOAD[0], BotCommandText.UPLOAD[1].replace('`', '')),
        BotCommand(BotCommandText.UPLOAD_R[0], BotCommandText.UPLOAD_R[1].replace('`', '')),
        BotCommand(BotCommandText.DOWNLOAD_CHAT[0], BotCommandText.DOWNLOAD_CHAT[1].replace('`', ''))
    ]

    def __init__(self):
        self.application = None
        self.user: Union[pyrogram.Client, None] = None
        self.bot: Union[pyrogram.Client, None] = None
        self.is_bot_running: bool = False
        self.bot_task_link: set = set()
        self.gc = GlobalConfig()
        self.root: list = []
        self.last_client: Union[pyrogram.Client, None] = None
        self.listen_download_chat: dict = {}
        self.listen_forward_chat: dict = {}
        self.handle_media_groups: dict = {}
        self.download_chat_filter: dict = {}
        self.adding_keywords: list = []  # 用于跟踪正在添加的关键词列表。
        self.keyword_handler: Union[MessageHandler, None] = None  # 关键词输入模式的handler。
        self.bot_user_input_handler: Union[MessageHandler, None] = None
        self.background_tasks: set = set()
        self.background_changed = asyncio.Event()

    def create_background_task(self, coroutine) -> asyncio.Task:
        """Own background work and always observe its outcome."""
        task = asyncio.create_task(coroutine)
        self.background_tasks.add(task)
        task.add_done_callback(self._background_task_done)
        self.background_changed.set()
        return task

    def _background_task_done(self, task: asyncio.Task) -> None:
        self.background_tasks.discard(task)
        self.background_changed.set()
        if not task.cancelled():
            error = task.exception()
            if error:
                log.error('后台任务失败', exc_info=(type(error), error, error.__traceback__))

    def background_handler(self, callback):
        """Release the dispatcher worker before starting long operations."""
        async def handler(client, update):
            self.create_background_task(callback(client, update))
        return handler

    def get_bot_allowed_users(self) -> list:
        application = getattr(self, 'application', None) or getattr(self, 'app', None)
        return getattr(application, 'bot_allowed_users', []) or []

    def get_bot_admin_users(self) -> list:
        application = getattr(self, 'application', None) or getattr(self, 'app', None)
        return getattr(application, 'bot_admin_users', []) or []

    def is_bot_admin_user(self, user_id: Union[int, None]) -> bool:
        return user_id is not None and (user_id in self.root or user_id in self.get_bot_admin_users())

    def is_authorized_bot_user(self, user_id: Union[int, None]) -> bool:
        return user_id is not None and (self.is_bot_admin_user(user_id) or user_id in self.get_bot_allowed_users())

    def bot_admin_filter(self):
        return pyrogram.filters.create(
            lambda _, __, m: self.is_bot_admin_user(getattr(getattr(m, 'from_user', None), 'id', None)),
            name='BotAdminFilter'
        )

    @staticmethod
    def private_callback_filter():
        def _private_callback(_, __, callback_query):
            message = getattr(callback_query, 'message', None)
            chat = getattr(message, 'chat', None)
            return bool(
                chat and getattr(chat, 'type', None) in {
                    pyrogram.enums.ChatType.PRIVATE,
                    pyrogram.enums.ChatType.BOT
                }
            )

        return pyrogram.filters.create(_private_callback, name='PrivateCallbackFilter')

    def add_handler(self, handler, group: int = 0):
        """添加handler到指定的group。直接操作dispatcher.groups以确保正确添加。"""
        if group not in self.bot.dispatcher.groups:
            self.bot.dispatcher.groups[group] = []
        self.bot.dispatcher.groups[group].append(handler)
        log.info(f'添加handler到group={group},当前handler数量:{len(self.bot.dispatcher.groups[group])}')

    def remove_handler(self, handler, group: int = 0):
        """从指定的group中移除handler。直接操作dispatcher.groups以确保正确移除。"""
        if group in self.bot.dispatcher.groups and handler in self.bot.dispatcher.groups[group]:
            self.bot.dispatcher.groups[group].remove(handler)
            log.info(f'从group={group}移除handler,剩余handler数量:{len(self.bot.dispatcher.groups[group])}')

    def add_keyword_mode_handler(
            self,
            chat_id,
            callback_query: CallbackQuery,
            callback_prompt: Callable,
            enable: bool,
    ):
        """添加或移除关键词输入模式的handler。"""
        if enable:
            # 先创建 handler 对象，然后添加。
            self.keyword_handler = MessageHandler(
                partial(self.handle_keyword_input, chat_id, callback_query, callback_prompt),
                filters=self.bot_admin_filter() & pyrogram.filters.user(callback_query.from_user.id) & pyrogram.filters.text & (
                    lambda client, m: isinstance(
                        m,
                        pyrogram.types.Message
                    ) and m.text and m.text.strip() and not m.text.startswith(
                        '/') and not m.text.startswith('http')
                )
            )
            # 使用group=-1确保在process_error_message(group=0)之前处理。
            self.add_handler(self.keyword_handler, group=-1)
            log.info(f'用户输入模式已打开,Handler:"{self.keyword_handler}"。')
        else:
            if self.keyword_handler:
                self.remove_handler(self.keyword_handler, group=-1)
                log.info('用户输入模式已关闭,Handler已清空。')
                self.keyword_handler = None

    async def process_error_message(self, client: pyrogram.Client, message: pyrogram.types.Message) -> None:
        if self.keyword_handler or self.bot_user_input_handler:
            return
        text = (message.text or '').strip()
        if text.startswith('/'):
            log.debug(f'跳过命令兜底处理:user_id={message.from_user.id},text={text}')
            return None
        if not self.is_authorized_bot_user(message.from_user.id):
            log.info(f'未授权用户尝试使用机器人:user_id={message.from_user.id},text={message.text}')
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text=f'⚠️无权使用此机器人,请联系管理员添加用户ID:`{message.from_user.id}`。',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None
        await self.help(client, message)
        await client.send_message(
            chat_id=message.from_user.id,
            reply_parameters=ReplyParameters(message_id=message.id),
            text='⚠️⚠️⚠️未知命令⚠️⚠️⚠️\n请查看帮助后重试。',
            link_preview_options=LINK_PREVIEW_OPTIONS
        )

    async def handle_keyword_input(
            self,
            chat_id: Union[str, int],
            callback_query: CallbackQuery,
            callback_prompt: Callable,
            _client: pyrogram.Client,
            message: pyrogram.types.Message
    ) -> None:
        """处理用户输入的关键词。"""

        text: str = message.text.strip()

        if not text:
            return None

        # 以空格分隔关键词。
        keywords = [kw.strip() for kw in text.split() if kw.strip()]
        for keyword in keywords:
            if keyword in self.adding_keywords:
                try:
                    await callback_query.message.edit_text(
                        text=f'🚛`{keyword}`已被添加,选择处理方式后继续。',
                        reply_markup=InlineKeyboardMarkup([
                            [
                                InlineKeyboardButton(
                                    BotButton.DROP,
                                    callback_data=f'{BotCallbackText.DROP_KEYWORD}_{keyword}'
                                ),
                                InlineKeyboardButton(
                                    BotButton.IGNORE,
                                    callback_data=f'{BotCallbackText.IGNORE_KEYWORD}_{keyword}'
                                )
                            ]
                        ]
                        )
                    )
                    return None
                except MessageNotModified:
                    pass
            else:
                self.download_chat_filter[chat_id]['keyword'][keyword] = True
                self.adding_keywords.append(keyword)  # 添加到正在添加的关键词列表。
                try:
                    await callback_query.message.edit_text(
                        text=callback_prompt(),
                        reply_markup=KeyboardButton.keyword_filter_button(self.adding_keywords)
                    )
                except MessageNotModified:
                    pass

    @staticmethod
    async def check_download_range(
            start_id: int,
            end_id: int,
            client: pyrogram.Client,
            message: pyrogram.types.Message
    ) -> bool:
        if end_id != -1:
            if start_id > end_id:
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text='❌❌❌起始ID>结束ID❌❌❌'
                )
                return False
        if start_id == -1 or end_id == -1:
            text: str = '未知错误'
            if start_id == -1:
                text: str = '没有指定起始ID'
            if end_id == -1:
                text: str = '没有指定结束ID'
            if start_id == end_id:
                text: str = '没有指定起始ID和结束ID'
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text=f'❌❌❌{text}❌❌❌'
            )
            return False
        return True

    async def get_download_link_from_bot(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message,
            with_upload: Union[dict, None] = None
    ) -> Union[Dict[str, Union[set, pyrogram.types.Message]], None]:
        text: str = message.text
        if text.startswith('https://t.me/'):
            if text[len('https://t.me/'):].count('/') >= 1:
                text = f'/download {text}'
            else:
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text=f'⬇️⬇️⬇️请使用以下命令分配下载任务⬇️⬇️⬇️\n`/download https://t.me/x/x`',
                    link_preview_options=LINK_PREVIEW_OPTIONS
                )
                return None
        if text == '/download':
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='⚠️⚠️⚠️请提供下载链接⚠️⚠️⚠️语法:\n`/download https://t.me/x/x`',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
        elif len(text) <= 25 or text == '/download https://t.me/x/x' or text.endswith('.txt'):
            await self.help(client, message)
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='❌❌❌链接错误❌❌❌\n请查看帮助后重试。',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
        else:
            link: list = text.split()
            link.remove('/download') if '/download' in link else None
            link = [_.rstrip('/') for _ in link]
            if (
                    safe_index(link, 0, '').startswith('https://t.me/') and
                    not safe_index(link, 1, 'https://t.me/').startswith('https://t.me/') and
                    len(link) == 3
            ):
                # v1.5.1 支持范围下载。
                try:
                    start_id, end_id = int(link[1]), int(link[2])
                except ValueError:
                    await client.send_message(
                        chat_id=message.from_user.id,
                        reply_parameters=ReplyParameters(message_id=message.id),
                        text='起始和结束消息 ID 必须是整数。'
                    )
                    return None
                if not await self.check_download_range(
                        start_id=start_id,
                        end_id=end_id,
                        client=client,
                        message=message
                ):
                    return None
                right_link: set = set()
                invalid_link: set = set()
                for i in range(start_id, end_id + 1):
                    right_link.add(f'{link[0]}/{i}?single')  # v1.6.7 修复范围下载链接为组时,重复下载问题。
                    if (i - start_id + 1) % 512 == 0:
                        await asyncio.sleep(0)
            else:
                right_link: set = set([_ for _ in link if _.startswith('https://t.me/')])
                invalid_link: set = set([_ for _ in link if not _.startswith('https://t.me/')])
            if right_link:
                return {
                    'right_link': right_link,
                    'invalid_link': invalid_link,
                    'last_bot_message': await self.safe_process_message(
                        client=client, message=message,
                        text=self.update_text(
                            right_link=right_link,
                            invalid_link=invalid_link if invalid_link else None
                        )
                    )
                }
            else:
                return None

    async def get_download_chat_link_from_bot(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message,
    ):
        if BotCallbackText.DOWNLOAD_CHAT_ID != 'download_chat_id':
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='⚠️⚠️⚠️请执行或取消上一次频道下载任务设置⚠️⚠️⚠️',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None
        text: str = message.text
        if text == '/download_chat':
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='⚠️⚠️⚠️请提供下载链接⚠️⚠️⚠️语法:\n`/download_chat https://t.me/x/x`',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None
        command = text.split()
        if len(command) != 2:
            await self.help(client, message)
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='❌❌❌命令语法错误❌❌❌\n请查看帮助后重试。',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None
        chat_link = command[1]
        try:
            meta = await parse_link(client=self.user, link=chat_link)
        except ValueError:
            meta = None
        if not isinstance(meta, dict):
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='❌❌❌找不到频道❌❌❌',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None
        chat_id = meta.get('chat_id')
        if not chat_id:
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='❌❌❌无法获取频道名❌❌❌',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None
        chat_id = str(chat_id)
        # Another request may have completed parse_link while we were waiting.
        if BotCallbackText.DOWNLOAD_CHAT_ID != 'download_chat_id':
            await client.send_message(
                chat_id=message.from_user.id,
                text='请先执行或取消上一次频道下载设置。'
            )
            return None
        if chat_id in self.download_chat_filter:
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='⚠️⚠️⚠️该频道已在下载中⚠️⚠️⚠️\n'
                     f'{chat_link}',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None
        BotCallbackText.DOWNLOAD_CHAT_ID = chat_id
        self.download_chat_filter[chat_id] = {
            'owner_id': message.from_user.id,
            'date_range':
                {
                    'start_date': None,
                    'end_date': None,
                    'adjust_step': 1
                },
            'download_type':
                {
                    'video': True,
                    'photo': True,
                    'document': True,
                    'audio': True,
                    'voice': True,
                    'animation': True,
                    'video_note': True
                },
            'keyword': {},
            'title': {},
            'comment': False
        }
        log.info(f'已添加频道下载设置 "{chat_id}"。')
        format_dtype = ','.join([_t(_) for _ in DownloadType()])
        include_comment = self.download_chat_filter[BotCallbackText.DOWNLOAD_CHAT_ID]['comment']
        comment: str = '开' if include_comment else '关'
        try:
            prompt = await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text=f'💬下载频道:`{chat_id}`\n'
                     f'⏮️当前选择的起始日期为:未定义\n'
                     f'⏭️当前选择的结束日期为:未定义\n'
                     f'📝当前选择的下载类型为:{format_dtype}\n'
                     f'🔑当前匹配的关键词为:未定义\n'
                     f'👥包含评论区:{comment}',
                reply_markup=KeyboardButton.download_chat_filter_button(include_comment),
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            self.download_chat_filter[chat_id]['prompt_id'] = prompt.id
        except (Exception, asyncio.CancelledError):
            self.download_chat_filter.pop(chat_id, None)
            BotCallbackText.DOWNLOAD_CHAT_ID = 'download_chat_id'
            raise

    @staticmethod
    async def safe_process_message(
            client: pyrogram.Client,
            message: pyrogram.types.Message,
            text: list, last_message_id: int = -1,
            reply_markup: Union[pyrogram.types.InlineKeyboardMarkup, None] = None
    ) -> pyrogram.types.Message:
        if len(text) == 1 and last_message_id != -1:
            last_bot_message = await client.edit_message_text(
                chat_id=message.from_user.id,
                message_id=last_message_id,
                text=text[0],
                link_preview_options=LINK_PREVIEW_OPTIONS,
                reply_markup=reply_markup
            )
            return last_bot_message

        last_bot_messages: list = []
        for t in text:
            last_bot_message: pyrogram.types.Message = await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text=t, link_preview_options=LINK_PREVIEW_OPTIONS
            )
            if last_bot_message not in last_bot_messages:
                last_bot_messages.append(last_bot_message)
        return last_bot_messages[-1]

    async def help(
            self,
            client: Union[pyrogram.Client, None] = None,
            message: Union[pyrogram.types.Message, None] = None,
            request_user_id: Union[int, None] = None
    ) -> Union[None, dict]:  # client与message都为None时,返回keyboard与text。
        if request_user_id is None and message:
            request_user_id = message.from_user.id
        is_admin = self.is_bot_admin_user(request_user_id) if request_user_id is not None else True
        is_authorized = self.is_authorized_bot_user(request_user_id) if request_user_id is not None else True
        if not is_authorized:
            text = f'⚠️无权使用此机器人,请联系管理员添加用户ID:`{request_user_id}`。'
            keyboard = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(
                        BotButton.PAY,
                        callback_data=BotCallbackText.PAY
                    )
                ]
            ])
            if not all([client, message]):
                return {
                    'keyboard': keyboard,
                    'text': text
                }
            await client.send_message(
                chat_id=message.from_user.id,
                text=text,
                link_preview_options=LINK_PREVIEW_OPTIONS,
                reply_markup=keyboard
            )
            return None
        keyboard_rows = [
            [
                InlineKeyboardButton(
                    BotButton.GITHUB,
                    url='https://github.com/Gentlesprite/Telegram_Restricted_Media_Downloader/releases'
                ),
                InlineKeyboardButton(
                    BotButton.SUBSCRIBE_CHANNEL,
                    url='https://t.me/RestrictedMediaDownloader'
                )
            ],
            [
                InlineKeyboardButton(
                    BotButton.VIDEO_TUTORIAL,
                    url='https://www.youtube.com/watch?v=ucwKJu-MrBw'
                ),
                InlineKeyboardButton(
                    BotButton.PAY,
                    callback_data=BotCallbackText.PAY
                )
            ]
        ]
        if is_admin:
            keyboard_rows.append([
                InlineKeyboardButton(
                    BotButton.DOWNLOAD_TASKS,
                    callback_data=BotCallbackText.DOWNLOAD_TASKS
                ),
                InlineKeyboardButton(
                    BotButton.SETTING,
                    callback_data=BotCallbackText.SETTING
                )
            ])
        else:
            keyboard_rows.append([
                InlineKeyboardButton(
                    BotButton.DOWNLOAD_TASKS,
                    callback_data=BotCallbackText.DOWNLOAD_TASKS
                )
            ])
        keyboard = InlineKeyboardMarkup(keyboard_rows)

        text = (
            f'`\n💎 {SOFTWARE_FULL_NAME} v{__version__} 💎\n'
            f'©️ {__copyright__.replace(" <https://github.com/Gentlesprite>", ".")}\n'
            f'📖 Licensed under the terms of the {__license__}.`\n\n'
            f'🎮️ 可用命令:\n'
            f'🛎️ {BotCommandText.with_description(BotCommandText.HELP)}\n'
            f'📁 {BotCommandText.with_description(BotCommandText.DOWNLOAD)}\n'
            f'📥 {BotCommandText.with_description(BotCommandText.TASKS)}\n'
            f'{("📝 " + BotCommandText.with_description(BotCommandText.TABLE) + chr(10)) if is_admin else ""}'
            f'{("↗️ " + BotCommandText.with_description(BotCommandText.FORWARD) + chr(10)) if is_admin else ""}'
            f'{("❌ " + BotCommandText.with_description(BotCommandText.EXIT) + chr(10)) if is_admin else ""}'
            f'{("🕵️ " + BotCommandText.with_description(BotCommandText.LISTEN_DOWNLOAD) + chr(10)) if is_admin else ""}'
            f'{("📲 " + BotCommandText.with_description(BotCommandText.LISTEN_FORWARD) + chr(10)) if is_admin else ""}'
            f'{("🔍 " + BotCommandText.with_description(BotCommandText.LISTEN_INFO) + chr(10)) if is_admin else ""}'
            f'{("📤 " + BotCommandText.with_description(BotCommandText.UPLOAD) + chr(10)) if is_admin else ""}'
            f'{("🌳 " + BotCommandText.with_description(BotCommandText.UPLOAD_R) + chr(10)) if is_admin else ""}'
            f'{("💬 " + BotCommandText.with_description(BotCommandText.DOWNLOAD_CHAT) + chr(10)) if is_admin else ""}'
            f'\n✨ 其他功能:\n'
            f'📨 发送Telegram消息链接或直接发送/转发媒体给我,即可创建下载任务。\n'
        )
        if not all([client, message]):
            return {
                'keyboard': keyboard,
                'text': text
            }
        await client.send_message(
            chat_id=message.from_user.id,
            text=text,
            link_preview_options=LINK_PREVIEW_OPTIONS,
            reply_markup=keyboard
        )

    async def start(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message
    ):
        await self.help(client, message)

    @staticmethod
    async def _answer_callback(callback_query):
        try:
            await callback_query.answer()
        except Exception as error:
            log.debug('无法确认按钮点击：%s', error)

    async def callback_data(self, client: pyrogram.Client, callback_query: CallbackQuery) -> Union[str, None]:
        # A delayed or expired acknowledgement must not block a local cancellation.
        self.create_background_task(self._answer_callback(callback_query))
        data = callback_query.data
        if not data:
            return None
        if isinstance(data, str):
            return data

    @staticmethod
    async def table(
            client: Union[pyrogram.Client, None] = None,
            message: Union[pyrogram.types.Message, None] = None
    ) -> Union[None, dict]:
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        BotButton.LINK_TABLE,
                        callback_data=BotCallbackText.LINK_TABLE
                    ),
                    InlineKeyboardButton(
                        BotButton.COUNT_TABLE,
                        callback_data=BotCallbackText.COUNT_TABLE
                    )
                ],
                [
                    InlineKeyboardButton(
                        BotButton.UPLOAD_TABLE,
                        callback_data=BotCallbackText.UPLOAD_TABLE
                    )
                ],
                [
                    InlineKeyboardButton(
                        BotButton.HELP_PAGE,
                        callback_data=BotCallbackText.BACK_HELP
                    )
                ]
            ]
        )
        text: str = '🧐🧐🧐请选择输出「统计表」的类型:'
        if not all([client, message]):
            return {
                'keyboard': keyboard,
                'text': text
            }
        await client.send_message(
            chat_id=message.from_user.id,
            text=text,
            link_preview_options=LINK_PREVIEW_OPTIONS,
            reply_markup=keyboard
        )

    async def get_forward_link_from_bot(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message
    ) -> Union[Dict[str, Union[list, str]], None]:

        text: str = message.text
        args: list = text.split(maxsplit=5)
        if text == '/forward':
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='❌❌❌命令语法无效❌❌❌\n'
                     '⬇️⬇️⬇️语法如下⬇️⬇️⬇️\n'
                     '`/forward 原始频道 目标频道 起始ID 结束ID`\n'
                     '⬇️⬇️⬇️请使用⬇️⬇️⬇️\n'
                     '`/forward https://t.me/A https://t.me/B 1 100`\n'
            )
            return None
        try:
            start_id: int = int(safe_index(args, 3, -1))
            end_id: int = int(safe_index(args, 4, -1))
            if not await self.check_download_range(
                    start_id=start_id,
                    end_id=end_id,
                    client=client,
                    message=message):
                return None
        except Exception as e:
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text=f'❌❌❌命令错误❌❌❌\n{e}\n请使用`/forward https://t.me/A https://t.me/B 1 100`'
            )
            return None
        return {
            'origin_link': args[1],
            'target_link': args[2],
            'message_range': [start_id, end_id]
        }

    async def get_upload_link_from_bot(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message,
            delete: bool = False,
            save_directory: str = None,
            recursion: bool = False,
            valid_link_cache: dict = None
    ):
        if not recursion:
            valid_link_cache = {}

        text: str = message.text
        if text == '/upload' or text == '/upload_r':
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='⚠️⚠️⚠️请提供参数⚠️⚠️⚠️语法:\n`/upload 本地文件 目标频道`或`/upload_r 本地文件夹 目标频道`',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None

        if text.startswith('/upload '):
            remaining_text = text[len('/upload '):].strip()
            command = '/upload'
        elif text.startswith('/upload_r '):
            remaining_text = text[len('/upload_r '):].strip()
            command = '/upload_r'
        else:
            return None

        parts = remaining_text.rsplit(maxsplit=1)

        if len(parts) == 2:
            file_path = parts[0]  # 文件名部分（可能包含空格）。
            target_link = parts[1]  # URL部分。
            if not recursion:
                if target_link not in valid_link_cache:
                    valid_link_cache[target_link] = await get_valid_chat_id(
                        link=target_link,
                        user_client=self.user,
                        bot_client=self.bot,
                        bot_message=message,
                        error_msg=f'⬇️⬇️⬇️目标频道不存在⬇️⬇️⬇️\n{target_link}'
                    )
                if not valid_link_cache[target_link]:
                    return None
            if not recursion and await asyncio.to_thread(os.path.isdir, file_path):
                def scan():
                    if command == '/upload_r':
                        return [os.path.join(root, name) for root, _, files in os.walk(file_path) for name in files]
                    return [os.path.join(file_path, name) for name in safe_scan_directory_file(file_path)]

                upload_files = await asyncio.to_thread(scan)
                if upload_files:
                    await client.send_message(
                        chat_id=message.from_user.id,
                        reply_parameters=ReplyParameters(message_id=message.id),
                        text=f'📤📤📤上传任务已创建,请耐心等待📤📤📤\n`{file_path}`',
                        link_preview_options=LINK_PREVIEW_OPTIONS
                    )
                    pending = iter(upload_files)

                    async def upload_worker():
                        for path in pending:
                            new_message = copy.copy(message)
                            new_message.text = f'/upload {path} {target_link}'
                            try:
                                await self.get_upload_link_from_bot(
                                    client=client,
                                    message=new_message,
                                    delete=delete,
                                    save_directory=save_directory,
                                    recursion=True,
                                    valid_link_cache=valid_link_cache
                                )
                            except Exception:
                                log.exception('无法上传文件 "%s"', path)

                    workers = min(len(upload_files), max(1, self.application.max_upload_task))
                    async with asyncio.TaskGroup() as group:
                        for _ in range(workers):
                            group.create_task(upload_worker())
                else:
                    await client.send_message(
                        chat_id=message.from_user.id,
                        reply_parameters=ReplyParameters(message_id=message.id),
                        text=f'⚠️⚠️⚠️文件夹为空⚠️⚠️⚠️\n`{file_path}`',
                        link_preview_options=LINK_PREVIEW_OPTIONS
                    )
                return None
            def get_size():
                return os.path.getsize(file_path) if os.path.isfile(file_path) else None

            file_size = await asyncio.to_thread(get_size)
            if file_size is None:
                log.error(f'上传出错,{_t(KeyWord.REASON)}:"{file_path}"不存在。')
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text=f'⚠️⚠️⚠️上传文件不存在⚠️⚠️⚠️\n`{file_path}`',
                    link_preview_options=LINK_PREVIEW_OPTIONS
                )
                return None
            if file_size == 0:
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text=f'⚠️⚠️⚠️上传文件大小为0⚠️⚠️⚠️\n`{file_path}`',
                    link_preview_options=LINK_PREVIEW_OPTIONS
                )
                return None

            if not is_allow_upload(file_size=file_size, is_premium=self.user.me.is_premium):
                format_file_size: str = MetaData.suitable_units_display(file_size, unit='MiB', mebibyte=True)
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text=f'⚠️⚠️⚠️上传大小超过限制({format_file_size})⚠️⚠️⚠️\n'
                         f'`{file_path}`\n'
                         f'(普通用户2000MiB,会员用户4000MiB)',
                    link_preview_options=LINK_PREVIEW_OPTIONS
                )
                return None
            if not recursion:
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text=f'📤📤📤上传任务已创建,请耐心等待📤📤📤\n`{file_path}`',
                    link_preview_options=LINK_PREVIEW_OPTIONS
                )
            log.info(f'上传文件:"{file_path}",上传频道:"{target_link}"。')
            if target_link.startswith('https://t.me/') or target_link in ('me', 'self'):  # 验证目标链接格式。
                return {
                    'target_link': target_link,
                    'valid_link_cache': valid_link_cache,
                    'upload_task': UploadTask(
                        chat_id=None,
                        file_path=file_path,
                        file_id=self.user.rnd_id(),
                        file_size=file_size,
                        file_part=[],
                        request_user_id=message.from_user.id,
                        status=UploadStatus.PENDING
                    )
                }
        if not recursion:
            await self.help(client, message)
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                text='❌❌❌命令错误❌❌❌\n请查看帮助后重试。',
                link_preview_options=LINK_PREVIEW_OPTIONS
            )
            return None

    async def exit(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message
    ) -> None:
        last_message = await client.send_message(
            chat_id=message.from_user.id,
            text='🚧已收到退出命令。',
            reply_parameters=ReplyParameters(message_id=message.id),
            link_preview_options=LINK_PREVIEW_OPTIONS
        )
        self.is_bot_running = False
        self.background_changed.set()
        await self.safe_edit_message(
            client=client,
            message=message,
            last_message_id=last_message.id,
            text='✅退出成功。'
        )

    async def on_listen(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message
    ) -> Union[Dict[str, list], None]:
        text: str = message.text
        args: list = text.split()
        command: str = args[0]
        links: list = args[1:]
        if text.startswith('/listen_download'):
            if len(args) == 1:
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text='❌❌❌命令语法错误❌❌❌\n'
                         '⬇️⬇️⬇️语法如下⬇️⬇️⬇️\n'
                         f'`/listen_download 监听频道1 监听频道2 监听频道n`\n'
                         '⬇️⬇️⬇️请使用⬇️⬇️⬇️\n'
                         f'`/listen_download https://t.me/A https://t.me/B https://t.me/n`\n'
                )
                return None
            last_message: Union[pyrogram.types.Message, str, None] = None
            invalid_links: list = []
            for link in links:
                if not link.startswith('https://t.me/'):
                    invalid_links.append(link)
                    if not last_message:
                        last_message = await client.send_message(
                            chat_id=message.from_user.id,
                            reply_parameters=ReplyParameters(message_id=message.id),
                            text=BotMessage.INVALID
                        )
                    last_message: Union[pyrogram.types.Message, str, None] = await self.safe_edit_message(
                        client=client,
                        message=message,
                        last_message_id=last_message.id,
                        text=safe_message(f'{last_message.text}\n{link}')
                    )
                for meta in self.listen_forward_chat:
                    listen_link, target_link = meta.split()
                    if listen_link == link:
                        invalid_links.append(listen_link)
                        if not last_message:
                            last_message = await client.send_message(
                                chat_id=message.from_user.id,
                                reply_parameters=ReplyParameters(message_id=message.id),
                                text='❌同一频道不能同时存在两个监听\n(您已使用`/listen_forward`创建了以下链接的监听转发)'
                            )
                        last_message: Union[pyrogram.types.Message, str, None] = await self.safe_edit_message(
                            client=client,
                            message=message,
                            last_message_id=last_message.id,
                            text=safe_message(f'{last_message.text}\n{listen_link}')
                        )

            if invalid_links:
                for ivl in invalid_links:
                    if ivl in links:
                        links.remove(ivl)
                if not links:
                    await self.safe_edit_message(
                        client=client,
                        message=message,
                        last_message_id=last_message.id,
                        text='❌❌❌没有找到有效的链接❌❌❌'
                    )
                    return None
            links: list = list(set(links))

        elif text.startswith('/listen_forward'):
            e: str = ''
            len_args: int = len(args)
            if len_args != 3:
                if len_args == 1:
                    e: str = '命令缺少监听频道与转发频道'
                elif len_args == 2:
                    e: str = '命令缺少转发频道'
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text=f'❌❌❌{e}❌❌❌\n'
                         '⬇️⬇️⬇️语法如下⬇️⬇️⬇️\n'
                         f'`/listen_forward 监听频道 转发频道`\n'
                         '⬇️⬇️⬇️请使用⬇️⬇️⬇️\n'
                         f'`/listen_forward https://t.me/A https://t.me/B`\n'
                )
                return None
            listen_link: str = args[1]
            target_link: str = args[2]
            if listen_link in self.listen_download_chat:
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text='❌同一频道不能同时存在两个监听\n(您已使用`/listen_download`创建了以下链接的监听下载)\n'
                         f'{listen_link}'
                )
                return None
            if not listen_link.startswith('https://t.me/'):
                e = '监听频道链接错误'
            if not target_link.startswith('https://t.me/'):
                e = '转发频道链接错误'
            if e != '':
                await client.send_message(
                    chat_id=message.from_user.id,
                    reply_parameters=ReplyParameters(message_id=message.id),
                    text=f'❌❌❌{e}❌❌❌\n'
                         '⬇️⬇️⬇️语法如下⬇️⬇️⬇️\n'
                         f'`/listen_forward 监听频道 转发频道`\n'
                         '⬇️⬇️⬇️请使用⬇️⬇️⬇️\n'
                         f'`/listen_forward https://t.me/A https://t.me/B`\n'
                )
                return None
        return {'command': command, 'links': links}

    @staticmethod
    async def listen_download(
            client: pyrogram.Client,
            message: pyrogram.types.Message
    ):
        pass

    @staticmethod
    async def listen_forward(
            client: pyrogram.Client,
            message: pyrogram.types.Message
    ):
        pass

    async def cancel_listen(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message,
            link: str,
            command: str
    ):
        pass

    async def listen_info(
            self,
            client: pyrogram.Client,
            message: pyrogram.types.Message
    ):
        async def __listen_info(_listen_chat: dict, _text: str):
            last_message = await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                link_preview_options=LINK_PREVIEW_OPTIONS,
                text=_text
            )
            for link in _listen_chat:
                args: list = link.split()
                len_args: int = len(args)
                if len_args == 1:
                    last_message = await self.safe_edit_message(
                        client=client,
                        message=message,
                        last_message_id=last_message.id,
                        text=safe_message(f'{last_message.text}\n{link}')
                    )
                elif len_args == 2:
                    forward_emoji = ' ➡️ '
                    last_message = await self.safe_edit_message(
                        client=client,
                        message=message,
                        last_message_id=last_message.id,
                        text=safe_message(f'{last_message.text}\n{args[0]}{forward_emoji}{args[1]}')
                    )

        if not self.listen_forward_chat and not self.listen_download_chat:
            await client.send_message(
                chat_id=message.from_user.id,
                reply_parameters=ReplyParameters(message_id=message.id),
                link_preview_options=LINK_PREVIEW_OPTIONS,
                text='😲目前没有正在监听的频道。'
            )
        else:
            if self.listen_download_chat:
                await __listen_info(self.listen_download_chat, '🕵️以下链接为已创建的`监听下载`频道:\n')
            if self.listen_forward_chat:
                await __listen_info(self.listen_forward_chat, '📲以下链接为已创建的`监听转发`频道:\n')

    async def handle_forwarded_media(
            self,
            user_client: pyrogram.Client,
            user_message: pyrogram.types.Message
    ):
        pass

    async def done_notice(
            self,
            text,
            chat_id: Union[int, None] = None,
            link: Union[str, None] = None
    ):
        if self.gc.get_config(BotCallbackText.NOTICE):
            if chat_id is None and link is not None:
                try:
                    chat_id = DownloadTask.get(link=link, key='request_user_id')
                except Exception:
                    chat_id = None
            if chat_id is None and self.root:
                # The last command may belong to an unrelated user.
                chat_id = self.root[0]
            notice_client = self.bot or self.last_client
            if notice_client and chat_id:
                while True:
                    try:
                        await notice_client.send_message(
                            chat_id=chat_id,
                            text=f'📢通知:\n{text}',
                            link_preview_options=LINK_PREVIEW_OPTIONS
                        )
                        break
                    except (FloodWait, FloodPremiumWait) as e:
                        amount = e.value
                        client_name = getattr(notice_client, 'name', 'bot')
                        console.log(
                            f'[{client_name}]发送消息请求频繁,要求等待{amount}秒后继续运行。',
                            style='#FF4689'
                        )
                        await asyncio.sleep(amount)
                    except Exception as e:
                        log.error(f'无法发送通知,{_t(KeyWord.REASON)}:"{e}"')
                        return

    async def start_bot(
            self,
            application,
            user_client_obj: pyrogram.Client,
            bot_client_obj: pyrogram.Client,
    ) -> str:
        """启动机器人。"""
        try:
            self.application = application
            self.bot = bot_client_obj
            self.user = user_client_obj
            root = await self.user.get_me()
            self.root.append(root.id)
            await bot_client_obj.start()
            await self.bot.set_bot_commands(self.COMMANDS)
            bot = await self.bot.get_me()
            bot_username = getattr(bot, 'username', None)
            public_filter = pyrogram.filters.private
            root_filter = pyrogram.filters.user(self.root)
            admin_filter = self.bot_admin_filter()
            private_callback_filter = self.private_callback_filter()
            media_filter = (
                    pyrogram.filters.video
                    | pyrogram.filters.photo
                    | pyrogram.filters.audio
                    | pyrogram.filters.voice
                    | pyrogram.filters.animation
                    | pyrogram.filters.document
                    | pyrogram.filters.video_note
            )

            self.bot.add_handler(
                MessageHandler(
                    self.start,
                    filters=pyrogram.filters.command(['start']) & public_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.help,
                    filters=pyrogram.filters.command(['help']) & public_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.get_download_link_from_bot),
                    filters=pyrogram.filters.command(['download']) & public_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.download_tasks),
                    filters=pyrogram.filters.command(['tasks']) & public_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.get_download_chat_link_from_bot),
                    filters=pyrogram.filters.command(['download_chat']) & admin_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.get_upload_link_from_bot),
                    filters=pyrogram.filters.command(['upload']) & admin_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.get_upload_link_from_bot),
                    filters=pyrogram.filters.command(['upload_r']) & admin_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.table,
                    filters=pyrogram.filters.command(['table']) & admin_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.get_forward_link_from_bot),
                    filters=pyrogram.filters.command(['forward']) & admin_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.exit,
                    filters=pyrogram.filters.command(['exit']) & admin_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.on_listen),
                    filters=pyrogram.filters.command(['listen_download', 'listen_forward']) & admin_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.listen_info,
                    filters=pyrogram.filters.command(['listen_info']) & admin_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.get_download_link_from_bot),
                    filters=pyrogram.filters.regex(r'^https://t.me.*') & public_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.background_handler(self.handle_forwarded_media),
                    filters=public_filter & media_filter & ~(root_filter & pyrogram.filters.forwarded)
                )
            )
            self.user.add_handler(
                MessageHandler(
                    self.background_handler(self.handle_forwarded_media),
                    filters=root_filter & pyrogram.filters.forwarded & pyrogram.filters.chat(
                        bot_username) & (
                                    pyrogram.filters.video
                                    | pyrogram.filters.photo
                                    | pyrogram.filters.audio
                                    | pyrogram.filters.voice
                                    | pyrogram.filters.animation
                                    | pyrogram.filters.document
                                    | pyrogram.filters.video_note
                            )
                )
            )
            self.bot.add_handler(
                CallbackQueryHandler(
                    self.background_handler(self.callback_data),
                    filters=private_callback_filter
                )
            )
            self.bot.add_handler(
                MessageHandler(
                    self.process_error_message,
                    filters=public_filter & ~(
                            pyrogram.filters.video
                            | pyrogram.filters.photo
                            | pyrogram.filters.audio
                            | pyrogram.filters.voice
                            | pyrogram.filters.animation
                            | pyrogram.filters.document
                            | pyrogram.filters.video_note
                    )
                )
            )
            self.is_bot_running: bool = True
            await self.send_message_to_bot(text='/start')
            return f'🤖「机器人」启动成功。({BotButton.OPEN_NOTICE if self.gc.config.get(BotCallbackText.NOTICE) else BotButton.CLOSE_NOTICE})'
        except AccessTokenInvalid as e:
            self.is_bot_running: bool = False
            return f'🤖「机器人」启动失败,「bot_token」错误,{_t(KeyWord.REASON)}:"{e}"'
        except Exception as e:
            self.is_bot_running: bool = False
            return f'🤖「机器人」启动失败,{_t(KeyWord.REASON)}:"{e}"'

    async def send_message_to_bot(self, text: str, catch: bool = False):
        try:
            bot_username = getattr(await self.bot.get_me(), 'username', None)
            if bot_username:
                return await self.user.send_message(
                    chat_id=bot_username,
                    text=text,
                    link_preview_options=LINK_PREVIEW_OPTIONS
                )
        except Exception as e:
            if catch:
                raise Exception(str(e))
            else:
                return e

    @staticmethod
    def update_text(right_link: set, invalid_link: set, exist_link: Union[set, None] = None) -> list:
        # Keep a range request to one editable reply, even for thousands of IDs.
        groups = ((BotMessage.RIGHT, right_link), (BotMessage.EXIST, exist_link),
                  (BotMessage.INVALID, invalid_link))
        if sum(len(links) for _, links in groups if links) <= 100:
            text = '\n'.join(title + '\n'.join(sorted(links)) for title, links in groups if links)
            if invalid_link:
                text += '\n(具体原因请前往终端查看报错信息)'
            if text and len(text.encode('utf-16-le')) <= 2 * 3969:
                return [text]
        return [f'📥 已创建 {len(right_link)} 个任务，已存在 {len(exist_link or ())} 个，'
                f'无效 {len(invalid_link or ())} 个。\n使用 /tasks 查看进度或取消。']

    async def safe_edit_message(
            self, client: pyrogram.Client,
            message: pyrogram.types.Message,
            last_message_id: int,
            text: Union[str, List[str]],
            reply_markup: Union[pyrogram.types.InlineKeyboardMarkup, None] = None
    ) -> Union[pyrogram.types.Message, None]:
        while True:
            try:
                if isinstance(text, list):
                    last_message: pyrogram.types.Message = await self.safe_process_message(
                        client=client,
                        message=message,
                        last_message_id=last_message_id,
                        text=text,
                        reply_markup=reply_markup
                    )
                    return last_message
                elif isinstance(text, str):
                    await client.edit_message_text(
                        chat_id=message.from_user.id,
                        message_id=last_message_id,
                        text=text,
                        link_preview_options=LINK_PREVIEW_OPTIONS,
                        reply_markup=reply_markup
                    )
                    return None
            except MessageNotModified:
                return None
            except (FloodWait, FloodPremiumWait) as e:
                amount = e.value
                console.log(
                    f'[{self.bot.name}]编辑消息请求频繁,要求等待{amount}秒后继续运行。',
                    style='#FF4689'
                )
                await asyncio.sleep(amount)
            except Exception:
                raise


class KeyboardButton:
    def __init__(self, callback_query: pyrogram.types.CallbackQuery):
        self.callback_query = callback_query

    async def choice_export_table_button(
            self,
            choice: Union[BotCallbackText, str]
    ) -> None:
        export_callback_data: str = ''
        if choice == BotCallbackText.EXPORT_LINK_TABLE:
            export_callback_data = BotCallbackText.EXPORT_LINK_TABLE
        elif choice == BotCallbackText.EXPORT_COUNT_TABLE:
            export_callback_data = BotCallbackText.EXPORT_COUNT_TABLE
        elif choice == BotCallbackText.EXPORT_UPLOAD_TABLE:
            export_callback_data = BotCallbackText.EXPORT_UPLOAD_TABLE
        try:
            await self.callback_query.message.edit_reply_markup(InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            text=BotButton.EXPORT_TABLE,
                            callback_data=export_callback_data
                        ),
                        InlineKeyboardButton(
                            text=BotButton.RESELECT,
                            callback_data=BotCallbackText.BACK_TABLE
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text=BotButton.HELP_PAGE,
                            callback_data=BotCallbackText.BACK_HELP
                        )
                    ]
                ]
            )
            )
        except MessageNotModified:
            pass

    async def toggle_setting_button(
            self,
            global_config: dict,
            user_config: dict
    ) -> None:
        try:
            await self.callback_query.message.edit_reply_markup(
                InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton(
                            text=BotButton.CLOSE_NOTICE if global_config.get(
                                BotCallbackText.NOTICE) else BotButton.OPEN_NOTICE,
                            callback_data=BotCallbackText.NOTICE
                        ),
                        InlineKeyboardButton(
                            text=BotButton.EXPORT_TABLE,
                            callback_data=BotCallbackText.EXPORT_TABLE
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text=BotButton.CLOSE_EXIT_SHUTDOWN if user_config.get(
                                'is_shutdown') else BotButton.OPEN_EXIT_SHUTDOWN,
                            callback_data=BotCallbackText.SHUTDOWN
                        ),
                        InlineKeyboardButton(
                            text=BotButton.FORWARD_SETTING,
                            callback_data=BotCallbackText.FORWARD_SETTING
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text=BotButton.DOWNLOAD_SETTING,
                            callback_data=BotCallbackText.DOWNLOAD_SETTING
                        ),
                        InlineKeyboardButton(
                            text=BotButton.UPLOAD_SETTING,
                            callback_data=BotCallbackText.UPLOAD_SETTING
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text=BotButton.BOT_USER_SETTING,
                            callback_data=BotCallbackText.BOT_USER_SETTING
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text=BotButton.HELP_PAGE,
                            callback_data=BotCallbackText.BACK_HELP
                        )
                    ]
                ])
            )
        except MessageNotModified:
            pass
        except Exception as e:
            await self.callback_query.message.reply_text('切换按钮状态失败\n(具体原因请前往终端查看报错信息)')
            log.error(f'切换按钮状态失败,{_t(KeyWord.REASON)}:"{e}"')

    async def toggle_upload_setting_button(
            self,
            global_config: dict
    ):
        try:
            await self.callback_query.message.edit_reply_markup(
                InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                text=BotButton.CLOSE_UPLOAD_DOWNLOAD if global_config.get('upload').get(
                                    'download_upload') else BotButton.OPEN_UPLOAD_DOWNLOAD,
                                callback_data=BotCallbackText.UPLOAD_DOWNLOAD
                            ),
                            InlineKeyboardButton(
                                text=BotButton.CLOSE_UPLOAD_DOWNLOAD_DELETE if global_config.get('upload').get(
                                    'delete') else BotButton.OPEN_UPLOAD_DOWNLOAD_DELETE,
                                callback_data=BotCallbackText.UPLOAD_DOWNLOAD_DELETE
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.RETURN,
                                callback_data=BotCallbackText.SETTING
                            )
                        ]
                    ]
                )
            )
        except MessageNotModified:
            pass

    async def toggle_download_setting_button(
            self,
            user_config: dict
    ):
        try:
            await self.callback_query.message.edit_reply_markup(
                InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                text=BotButton.VIDEO_ON if DownloadType.VIDEO in user_config.get(
                                    'download_type') else BotButton.VIDEO_OFF,
                                callback_data=BotCallbackText.TOGGLE_DOWNLOAD_VIDEO
                            ),
                            InlineKeyboardButton(
                                text=BotButton.PHOTO_ON if DownloadType.PHOTO in user_config.get(
                                    'download_type') else BotButton.PHOTO_OFF,
                                callback_data=BotCallbackText.TOGGLE_DOWNLOAD_PHOTO
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.AUDIO_ON if DownloadType.AUDIO in user_config.get(
                                    'download_type') else BotButton.AUDIO_OFF,
                                callback_data=BotCallbackText.TOGGLE_DOWNLOAD_AUDIO
                            ),
                            InlineKeyboardButton(
                                text=BotButton.VOICE_ON if DownloadType.VOICE in user_config.get(
                                    'download_type') else BotButton.VOICE_OFF,
                                callback_data=BotCallbackText.TOGGLE_DOWNLOAD_VOICE
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.ANIMATION_ON if DownloadType.ANIMATION in user_config.get(
                                    'download_type') else BotButton.ANIMATION_OFF,
                                callback_data=BotCallbackText.TOGGLE_DOWNLOAD_ANIMATION
                            ),
                            InlineKeyboardButton(
                                text=BotButton.DOCUMENT_ON if DownloadType.DOCUMENT in user_config.get(
                                    'download_type') else BotButton.DOCUMENT_OFF,
                                callback_data=BotCallbackText.TOGGLE_DOWNLOAD_DOCUMENT
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.VIDEO_NOTE_ON if DownloadType.VIDEO_NOTE in user_config.get(
                                    'download_type') else BotButton.VIDEO_NOTE_OFF,
                                callback_data=BotCallbackText.TOGGLE_DOWNLOAD_VIDEO_NOTE
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.RETURN,
                                callback_data=BotCallbackText.SETTING
                            )
                        ]
                    ]
                )
            )
        except MessageNotModified:
            pass

    async def toggle_forward_setting_button(
            self,
            global_config: dict
    ):
        try:
            await self.callback_query.message.edit_reply_markup(
                InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                text=BotButton.VIDEO_ON if global_config.get('forward_type').get(
                                    'video') else BotButton.VIDEO_OFF,
                                callback_data=BotCallbackText.TOGGLE_FORWARD_VIDEO
                            ),
                            InlineKeyboardButton(
                                text=BotButton.PHOTO_ON if global_config.get('forward_type').get(
                                    'photo') else BotButton.PHOTO_OFF,
                                callback_data=BotCallbackText.TOGGLE_FORWARD_PHOTO
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.AUDIO_ON if global_config.get('forward_type').get(
                                    'audio') else BotButton.AUDIO_OFF,
                                callback_data=BotCallbackText.TOGGLE_FORWARD_AUDIO
                            ),
                            InlineKeyboardButton(
                                text=BotButton.VOICE_ON if global_config.get('forward_type').get(
                                    'voice') else BotButton.VOICE_OFF,
                                callback_data=BotCallbackText.TOGGLE_FORWARD_VOICE
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.ANIMATION_ON if global_config.get('forward_type').get(
                                    'animation') else BotButton.ANIMATION_OFF,
                                callback_data=BotCallbackText.TOGGLE_FORWARD_ANIMATION
                            ),
                            InlineKeyboardButton(
                                text=BotButton.DOCUMENT_ON if global_config.get('forward_type').get(
                                    'document') else BotButton.DOCUMENT_OFF,
                                callback_data=BotCallbackText.TOGGLE_FORWARD_DOCUMENT
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.TEXT_ON if global_config.get('forward_type').get(
                                    'text') else BotButton.TEXT_OFF,
                                callback_data=BotCallbackText.TOGGLE_FORWARD_TEXT
                            ),
                            InlineKeyboardButton(
                                text=BotButton.VIDEO_NOTE_ON if global_config.get('forward_type').get(
                                    'video_note') else BotButton.VIDEO_NOTE_OFF,
                                callback_data=BotCallbackText.TOGGLE_FORWARD_VIDEO_NOTE
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.RETURN,
                                callback_data=BotCallbackText.SETTING
                            )
                        ]
                    ]
                )
            )
        except MessageNotModified:
            pass

    @staticmethod
    def toggle_download_chat_type_filter_button(
            download_chat_filter: dict
    ):
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        text=BotButton.VIDEO_ON if
                        download_chat_filter[BotCallbackText.DOWNLOAD_CHAT_ID]['download_type'][
                            DownloadType.VIDEO] else BotButton.VIDEO_OFF,
                        callback_data=BotCallbackText.TOGGLE_DOWNLOAD_CHAT_DTYPE_VIDEO
                    ),
                    InlineKeyboardButton(
                        text=BotButton.PHOTO_ON if
                        download_chat_filter[BotCallbackText.DOWNLOAD_CHAT_ID]['download_type'][
                            DownloadType.PHOTO] else BotButton.PHOTO_OFF,
                        callback_data=BotCallbackText.TOGGLE_DOWNLOAD_CHAT_DTYPE_PHOTO
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.AUDIO_ON if
                        download_chat_filter[BotCallbackText.DOWNLOAD_CHAT_ID]['download_type'][
                            DownloadType.AUDIO] else BotButton.AUDIO_OFF,
                        callback_data=BotCallbackText.TOGGLE_DOWNLOAD_CHAT_DTYPE_AUDIO
                    ),
                    InlineKeyboardButton(
                        text=BotButton.VOICE_ON if
                        download_chat_filter[BotCallbackText.DOWNLOAD_CHAT_ID]['download_type'][
                            DownloadType.VOICE] else BotButton.VOICE_OFF,
                        callback_data=BotCallbackText.TOGGLE_DOWNLOAD_CHAT_DTYPE_VOICE
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.ANIMATION_ON if
                        download_chat_filter[BotCallbackText.DOWNLOAD_CHAT_ID]['download_type'][
                            DownloadType.ANIMATION] else BotButton.ANIMATION_OFF,
                        callback_data=BotCallbackText.TOGGLE_DOWNLOAD_CHAT_DTYPE_ANIMATION
                    ),
                    InlineKeyboardButton(
                        text=BotButton.DOCUMENT_ON if
                        download_chat_filter[BotCallbackText.DOWNLOAD_CHAT_ID]['download_type'][
                            DownloadType.DOCUMENT] else BotButton.DOCUMENT_OFF,
                        callback_data=BotCallbackText.TOGGLE_DOWNLOAD_CHAT_DTYPE_DOCUMENT
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.VIDEO_NOTE_ON if
                        download_chat_filter[BotCallbackText.DOWNLOAD_CHAT_ID]['download_type'][
                            DownloadType.VIDEO_NOTE] else BotButton.VIDEO_NOTE_OFF,
                        callback_data=BotCallbackText.TOGGLE_DOWNLOAD_CHAT_DTYPE_VIDEO_NOTE
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.RETURN,
                        callback_data=BotCallbackText.DOWNLOAD_CHAT_FILTER
                    )
                ]
            ]
        )

    async def toggle_table_button(
            self,
            config: dict,
            choice: Union[str, None] = None
    ) -> None:
        try:
            await self.callback_query.message.edit_reply_markup(
                InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                text=BotButton.CLOSE_LINK_TABLE if config.get(
                                    'export_table').get('link') else BotButton.OPEN_LINK_TABLE,
                                callback_data=BotCallbackText.TOGGLE_LINK_TABLE
                            ),
                            InlineKeyboardButton(
                                text=BotButton.CLOSE_COUNT_TABLE if config.get(
                                    'export_table').get('count') else BotButton.OPEN_COUNT_TABLE,
                                callback_data=BotCallbackText.TOGGLE_COUNT_TABLE
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.CLOSE_UPLOAD_TABLE if config.get(
                                    'export_table').get('upload') else BotButton.OPEN_UPLOAD_TABLE,
                                callback_data=BotCallbackText.TOGGLE_UPLOAD_TABLE
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.RETURN,
                                callback_data=BotCallbackText.SETTING
                            )
                        ]
                    ]
                )
            )
        except MessageNotModified:
            pass
        except Exception as _e:
            if choice:
                if choice == 'link':
                    prompt: str = '链接'
                elif choice == 'count':
                    prompt: str = '计数'
                elif choice == 'upload':
                    prompt: str = '上传'
                else:
                    prompt: str = ''
                await self.callback_query.message.reply_text(
                    f'设置启用或禁用导出{prompt}统计表失败\n(具体原因请前往终端查看报错信息)'
                )
                log.error(f'设置启用或禁用导出{prompt}统计表失败,{_t(KeyWord.REASON)}:"{_e}"')
            else:
                log.error(f'设置启用或禁用导出统计表失败,{_t(KeyWord.REASON)}:"{_e}"')

    async def back_table_button(self):
        try:
            await self.callback_query.message.edit_reply_markup(
                InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                text=BotButton.RESELECT,
                                callback_data=BotCallbackText.BACK_TABLE
                            )
                        ],
                        [
                            InlineKeyboardButton(
                                text=BotButton.HELP_PAGE,
                                callback_data=BotCallbackText.BACK_HELP
                            )
                        ]
                    ]
                ))
        except MessageNotModified:
            pass

    async def task_assign_button(self):
        try:
            await self.callback_query.message.edit_reply_markup(
                InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                text=BotButton.TASK_ASSIGN,
                                callback_data=BotCallbackText.NULL
                            )
                        ]
                    ]
                )
            )
        except MessageNotModified:
            pass

    @staticmethod
    def restrict_forward_button():
        return (
            InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            BotButton.DOWNLOAD,
                            callback_data=BotCallbackText.DOWNLOAD
                        ),
                        InlineKeyboardButton(
                            BotButton.DOWNLOAD_UPLOAD,
                            callback_data=BotCallbackText.DOWNLOAD_UPLOAD
                        ),
                    ]
                ]
            )
        )

    @staticmethod
    def single_button(text: str, callback_data: str):
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        text=text,
                        callback_data=callback_data
                    )
                ]
            ]
        )

    @staticmethod
    def download_chat_filter_button(
            include_comment: bool
    ):
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        text=BotButton.DATE_RANGE_SETTING,
                        callback_data=BotCallbackText.DOWNLOAD_CHAT_DATE_FILTER
                    ),
                    InlineKeyboardButton(
                        text=BotButton.DOWNLOAD_DTYPE_SETTING,
                        callback_data=BotCallbackText.DOWNLOAD_CHAT_DTYPE_FILTER
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.KEYWORD_FILTER_SETTING,
                        callback_data=BotCallbackText.DOWNLOAD_CHAT_KEYWORD_FILTER
                    ),
                    InlineKeyboardButton(
                        text=BotButton.INCLUDE_COMMENT if include_comment else BotButton.IGNORE_COMMENT,
                        callback_data=BotCallbackText.TOGGLE_DOWNLOAD_CHAT_COMMENT
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.EXECUTE_TASK,
                        callback_data=BotCallbackText.DOWNLOAD_CHAT_ID
                    ),
                    InlineKeyboardButton(
                        text=BotButton.CANCEL_TASK,
                        callback_data=BotCallbackText.DOWNLOAD_CHAT_ID_CANCEL
                    )
                ]
            ]
        )

    @staticmethod
    def filter_date_range_button():
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        text=BotButton.SELECT_START_DATE,
                        callback_data=BotCallbackText.FILTER_START_DATE
                    ),
                    InlineKeyboardButton(
                        text=BotButton.SELECT_END_DATE,
                        callback_data=BotCallbackText.FILTER_END_DATE
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.RETURN,
                        callback_data=BotCallbackText.DOWNLOAD_CHAT_FILTER
                    )
                ]
            ]
        )

    async def calendar_keyboard(
            self,
            dtype: Union[CalenderKeyboard, str],
            year: Optional[int] = datetime.datetime.now().year,
            month: Optional[int] = datetime.datetime.now().month
    ):
        keyboard: list = []
        prev_month: int = month - 1 if month > 1 else 12
        prev_year: int = year if month > 1 else year - 1
        next_month: int = month + 1 if month < 12 else 1
        next_year: int = year if month < 12 else year + 1
        if dtype == CalenderKeyboard.START_TIME_BUTTON:
            _dtype = 'start'
        elif dtype == CalenderKeyboard.END_TIME_BUTTON:
            _dtype = 'end'
        else:
            return None
        nav_row = [
            InlineKeyboardButton('◀️', callback_data=f'time_dec_month_{_dtype}_{prev_year}_{prev_month}'),
            InlineKeyboardButton(f'{year}-{month:02d}', callback_data=BotCallbackText.NULL),
            InlineKeyboardButton('▶️', callback_data=f'time_inc_month_{_dtype}_{next_year}_{next_month}')
        ]
        keyboard.append(nav_row)

        week_days = ['一', '二', '三', '四', '五', '六', '日']
        week_row = [InlineKeyboardButton(day, callback_data=BotCallbackText.NULL) for day in week_days]
        keyboard.append(week_row)

        cal = calendar.monthcalendar(year, month)
        for week in cal:
            row = []
            for day in week:
                if day == 0:
                    row.append(InlineKeyboardButton(' ', callback_data=BotCallbackText.NULL))
                else:
                    date_str = f'{year}-{month:02d}-{day:02d} 00:00:00'
                    row.append(InlineKeyboardButton(str(day), callback_data=f'set_specific_time_{_dtype}_{date_str}'))
            keyboard.append(row)

        keyboard.append(
            [
                InlineKeyboardButton(
                    text=BotButton.CONFIRM_AND_RETURN,
                    callback_data=BotCallbackText.DOWNLOAD_CHAT_DATE_FILTER
                ),
                InlineKeyboardButton(
                    text=BotButton.CANCEL_TASK,
                    callback_data=BotCallbackText.DOWNLOAD_CHAT_ID_CANCEL
                )
            ]
        )
        try:
            await self.callback_query.message.edit_reply_markup(InlineKeyboardMarkup(keyboard))
        except MessageNotModified:
            pass

    @staticmethod
    def time_keyboard(
            dtype: Union[CalenderKeyboard, str],
            date: str,
            adjust_step: Optional[int] = 1
    ):
        dt = datetime.datetime.strptime(date, '%Y-%m-%d %H:%M:%S')
        _dtype = dtype if isinstance(dtype, str) else 'start' if dtype == CalenderKeyboard.START_TIME_BUTTON else 'end'
        hour, minute, second = 'hour', 'minute', 'second'

        def _get_updated_time(field: str, delta: int) -> str:
            new_dt = dt.replace(
                hour=(dt.hour + delta) % 24 if field == hour else dt.hour,
                minute=(dt.minute + delta) % 60 if field == minute else dt.minute,
                second=(dt.second + delta) % 60 if field == second else dt.second
            )
            return new_dt.strftime('%Y-%m-%d %H:%M:%S')

        time_keyboard = [
            [
                InlineKeyboardButton(
                    text=f'步进值:{adjust_step}',
                    callback_data=f'adjust_step_{dtype}_{adjust_step}'
                )
            ],
            [
                InlineKeyboardButton(
                    text='◀️',
                    callback_data=f'set_time_{_dtype}_{_get_updated_time(hour, -adjust_step)}'
                ),
                InlineKeyboardButton(
                    text='时', callback_data=BotCallbackText.NULL
                ),
                InlineKeyboardButton(
                    text='▶️',
                    callback_data=f'set_time_{_dtype}_{_get_updated_time(hour, adjust_step)}'
                )
            ],
            [
                InlineKeyboardButton(
                    text='◀️',
                    callback_data=f'set_time_{_dtype}_{_get_updated_time(minute, -adjust_step)}'
                ),
                InlineKeyboardButton(
                    text='分', callback_data=BotCallbackText.NULL
                ),
                InlineKeyboardButton(
                    text='▶️',
                    callback_data=f'set_time_{_dtype}_{_get_updated_time(minute, adjust_step)}'
                )
            ],
            [
                InlineKeyboardButton(
                    text='◀️',
                    callback_data=f'set_time_{_dtype}_{_get_updated_time(second, -adjust_step)}'
                ),
                InlineKeyboardButton(
                    text='秒', callback_data=BotCallbackText.NULL
                ),
                InlineKeyboardButton(
                    text='▶️',
                    callback_data=f'set_time_{_dtype}_{_get_updated_time(second, adjust_step)}'
                )
            ],
            [
                InlineKeyboardButton(
                    text=BotButton.CONFIRM_AND_RETURN,
                    callback_data=BotCallbackText.DOWNLOAD_CHAT_DATE_FILTER
                ),
                InlineKeyboardButton(
                    text=BotButton.CANCEL_TASK,
                    callback_data=BotCallbackText.DOWNLOAD_CHAT_ID_CANCEL
                )
            ]
        ]

        return InlineKeyboardMarkup(time_keyboard)

    @staticmethod
    def keyword_filter_button(
            adding_keywords: Optional[list] = None
    ):
        """关键词过滤设置按钮。"""
        if adding_keywords:
            keyword_buttons = [
                [
                    InlineKeyboardButton(
                        text=BotButton.INPUT_KEYWORD,
                        callback_data=BotCallbackText.NULL
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.CONFIRM_KEYWORD,
                        callback_data=BotCallbackText.CONFIRM_KEYWORD
                    ),
                    InlineKeyboardButton(
                        text=BotButton.CANCEL,
                        callback_data=BotCallbackText.CANCEL_KEYWORD_INPUT
                    )
                ]
            ]
        else:
            keyword_buttons = [
                [
                    InlineKeyboardButton(
                        text=BotButton.INPUT_KEYWORD,
                        callback_data=BotCallbackText.NULL
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=BotButton.RETURN,
                        callback_data=BotCallbackText.CANCEL_KEYWORD_INPUT
                    )
                ]
            ]
        return InlineKeyboardMarkup(keyword_buttons)


class CallbackData:
    """One-shot prompts scoped to the requesting user and bot reply."""
    def __init__(self):
        self._prompts = {}

    def remember(self, owner_id: int, prompt_id: int, **settings):
        self._prompts[owner_id, prompt_id] = settings
        if len(self._prompts) > 256:
            self._prompts.pop(next(iter(self._prompts)))

    def take(self, query: CallbackQuery) -> Union[dict, None]:
        return self._prompts.pop((query.from_user.id, query.message.id), None)
