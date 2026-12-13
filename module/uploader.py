# coding=UTF-8
# Author:Gentlesprite
# Software:PyCharm
# Time:2025/9/6 23:00
# File:uploader.py
import os
import hashlib
import asyncio
import inspect
from weakref import WeakValueDictionary

from functools import partial
from typing import (
    List,
    Dict,
    Union,
    Callable
)

import pyrogram
from pyrogram import raw
from pyrogram.errors.exceptions import (
    FilePartMissing,
    ChatAdminRequired,
    PhotoInvalidDimensions,
    PhotoSaveFileInvalid
)
from pyrogram.errors.exceptions.bad_request_400 import ChannelPrivate as ChannelPrivate_400
from pyrogram.errors.exceptions.not_acceptable_406 import ChannelPrivate as ChannelPrivate_406
from pymediainfo import MediaInfo

from module import console, log
from module.language import _t

from module.task import UploadTask
from module.path_tool import get_mime_from_extension

from module.stdio import (
    MetaData,
    ProgressBar
)
from module.path_tool import (
    split_path,
    calc_sha256
)
from module.enums import (
    KeyWord,
    UploadStatus
)
from module.util import (
    parse_link,
    truncate_display_filename,
    get_chat_with_notify,
    is_allow_upload
)


class TelegramUploader:
    def __init__(
            self,
            download_object
    ):
        self.app = download_object.app
        self.create_background_task = download_object.create_background_task
        self.client: pyrogram.Client = self.app.client
        self.loop: asyncio.AbstractEventLoop = download_object.loop
        self.pb: ProgressBar = download_object.pb
        self.is_premium: bool = self.client.me.is_premium
        self.current_task_num: int = 0
        self.max_upload_task = max(1, self.app.max_upload_task)
        self.max_upload_retries = max(1, self.app.max_upload_retries)
        self.slots = asyncio.Semaphore(self.max_upload_task)
        self.cache_locks = WeakValueDictionary()
        self.downloads = (download_object.pending_download_tasks, download_object.active_download_tasks)
        self.valid_link_cache = {}
        self.done_notice = download_object.done_notice
        self.owner = download_object.my_id
        UploadTask.NOTIFY = self._notify
        self.cache_dir = os.path.join(UploadTask.DIRECTORY_NAME, str(download_object.my_id))
        self.groups = {}
        self.pending_groups = {}
        self.group_workers = {}

    def _notify(self, text, request_user_id):
        if self.done_notice:
            self.create_background_task(self.done_notice(text, chat_id=request_user_id or self.owner))

    async def stop(self):
        tasks = list(self.group_workers.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def resume_upload(
            self,
            upload_task: UploadTask,
            progress: Callable = None,
            progress_args: tuple = ()
    ):
        missing_parts = await self._cache_io(upload_task.get_missing_parts)
        chat_id = upload_task.chat_id
        path = upload_task.file_path
        file_id = upload_task.file_id
        file_size: int = upload_task.file_size
        file_total_parts: int = upload_task.file_total_parts
        is_big = file_size > 10 * 1024 * 1024
        if not missing_parts:
            # 所有分片都已上传,准备发送消息。
            log.info(f'所有分片已上传完成,正在发送消息...')
        else:
            log.info(f'需要上传的分片:{len(missing_parts)}/{file_total_parts}')
            session = await self.client.get_session(is_media=True)

        def read_part(index):
            with open(path, 'rb') as stream:
                stream.seek(index * UploadTask.PART_SIZE)
                return stream.read(UploadTask.PART_SIZE)

        # 上传缺失的分片。
        for part_index in missing_parts:
            try:
                # Kurigram save_file workers log failed RPCs and return normally.
                # Persist only parts explicitly acknowledged by Telegram.
                part_size = UploadTask.PART_SIZE
                chunk = await asyncio.to_thread(read_part, part_index)
                if len(chunk) != min(part_size, file_size - part_index * part_size):
                    raise OSError('上传文件大小已变化')
                if is_big:
                    rpc = raw.functions.upload.SaveBigFilePart(
                        file_id=file_id, file_part=part_index, file_total_parts=file_total_parts, bytes=chunk)
                else:
                    rpc = raw.functions.upload.SaveFilePart(file_id=file_id, file_part=part_index, bytes=chunk)
                if await session.invoke(rpc) is not True:
                    raise OSError(f'服务器未确认分片 {part_index}')
                await self._cache_io(upload_task.update_file_part, part_index)
                # 调用进度回调。
                if progress:
                    current_size = len(upload_task.file_part) * part_size
                    if file_total_parts - 1 in upload_task.file_part:
                        current_size -= file_total_parts * part_size - file_size
                    func = partial(
                        progress,
                        current_size,
                        file_size,
                        *progress_args
                    )

                    if inspect.iscoroutinefunction(progress):
                        await func()
                    else:
                        await self.loop.run_in_executor(self.client.executor, func)

            except Exception as e:
                log.error(
                    f'{_t(KeyWord.UPLOAD_FILE_PART)}:{part_index},'
                    f'{_t(KeyWord.STATUS)}:{_t(UploadStatus.FAILURE)},'
                    f'{_t(KeyWord.REASON)}:"{e}"'
                )
                raise  # 重新抛出异常,由重试机制处理。

        # 检查是否所有分片都上传完成。
        if len(upload_task.file_part) != file_total_parts:
            raise Exception(f'分片上传不完整:{len(upload_task.file_part)}/{file_total_parts}')

        if is_big:
            file = raw.types.InputFileBig(
                id=file_id,
                parts=file_total_parts,
                name=os.path.basename(path)
            )
        else:
            def checksum():
                md5_hash = hashlib.md5()
                with open(path, 'rb') as f:
                    for chunk in iter(lambda: f.read(8192), b''):
                        md5_hash.update(chunk)
                return md5_hash.hexdigest()
            md5_sum = await asyncio.to_thread(checksum)

            file = raw.types.InputFile(
                id=file_id,
                parts=file_total_parts,
                name=os.path.basename(path),
                md5_checksum=md5_sum
            )

        file_path: Union[str, None] = getattr(file, 'name', '')
        if not file_path:
            file_path = str(path) if isinstance(path, str) else ''

        mime_type = self.client.guess_mime_type(file_path) or get_mime_from_extension(file_path)
        file_name = split_path(file_path).get('file_name', 'file')

        if file_path.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')):
            try:
                media = raw.types.InputMediaUploadedPhoto(
                    file=file,
                    spoiler=False
                )
                media = await self.client.invoke(
                    raw.functions.messages.UploadMedia(
                        peer=await self.client.resolve_peer(chat_id),
                        media=media
                    )
                )
                media = raw.types.InputMediaPhoto(
                    id=raw.types.InputPhoto(
                        id=media.photo.id,
                        access_hash=media.photo.access_hash,
                        file_reference=media.photo.file_reference
                    ),
                    spoiler=False
                )
            except (PhotoInvalidDimensions, PhotoSaveFileInvalid) as e:
                obj: str = ''
                if isinstance(e, PhotoInvalidDimensions):
                    obj: str = '尺寸'
                elif isinstance(e, PhotoSaveFileInvalid):
                    obj: str = '大小'
                p = f'[图片]:"{file_path}"因来自Telegram的{obj}限制,回退为文档格式进行上传,{_t(KeyWord.REASON)}:"{e}"'
                log.info(p)
                console.log(p, style='#FF4689')
                attributes = [raw.types.DocumentAttributeFilename(file_name=file_name)]
                media = await self.get_input_media_document(
                    chat_id=chat_id,
                    file=file,
                    attributes=attributes,
                    mime_type=mime_type
                )
        else:
            attributes = [raw.types.DocumentAttributeFilename(file_name=file_name)]
            if file_path.lower().endswith(('.mp4', '.mov', '.avi', '.mkv')):
                video_meta: Union[dict, None] = await asyncio.to_thread(self.get_video_info, path)
                if video_meta:
                    attributes.append(raw.types.DocumentAttributeVideo(
                        supports_streaming=True,
                        duration=video_meta.get('duration'),
                        w=video_meta.get('width'),
                        h=video_meta.get('height')
                    ))
                    log.info(f'视频"{file_path}"将以原本格式进行上传。')
                else:
                    p = f'[视频]:"{file_path}"获取视频元数据失败,回退为文档格式进行上传。'
                    log.info(p)
                    console.log(p, style='#FF4689')
            media = await self.get_input_media_document(
                chat_id=chat_id,
                file=file,
                attributes=attributes,
                mime_type=mime_type
            )
        return media

    @staticmethod
    def _file_version(path):
        stat = os.stat(path)
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    def _finish_sent(self, task):
        # This runs only after Telegram has accepted the final message.
        if task.with_delete:
            try:
                if self._file_version(task.file_path) == task.source_version:
                    os.remove(task.file_path)
                else:
                    log.warning('文件已变化，保留本地文件 "%s"', task.file_path)
            except OSError as error:
                log.warning('无法删除本地文件 "%s"：%s', task.file_path, error)

    async def _send(self, items):
        items.sort(key=lambda item: item[0].message_id or 0)
        chat_id = items[0][0].chat_id
        try:
            peer = await self.client.resolve_peer(chat_id)
            if len(items) == 1:
                query = raw.functions.messages.SendMedia(
                    peer=peer, media=items[0][1], random_id=self.client.rnd_id(), message='')
            else:
                query = raw.functions.messages.SendMultiMedia(
                    peer=peer, multi_media=[
                        raw.types.InputSingleMedia(media=media, random_id=self.client.rnd_id(), message='')
                        for _, media in items
                    ])
            result = await self.client.invoke(query, sleep_threshold=60)
            if not isinstance(result, raw.base.Updates):
                raise RuntimeError('未收到 Telegram 发送确认')
        except Exception as error:
            for task, _ in items:
                task.error_msg = str(error)
                task.status = UploadStatus.FAILURE
            return
        self.valid_link_cache = {k: v for k, v in self.valid_link_cache.items() if v != chat_id}
        for task, _ in items:
            task.status = UploadStatus.SENT
            if task.with_delete:
                await asyncio.to_thread(self._finish_sent, task)

    async def _send_group(self, key):
        # Include downloads that have not produced their UploadTask yet.
        try:
            while True:
                await asyncio.sleep(1)
                if self.pending_groups.get(key):
                    continue
                if not any(meta.get('upload_group') in (key, (key[0], None))
                           for registry in self.downloads for meta in registry.values()):
                    break
        finally:
            self.group_workers.pop(key, None)
            items = self.groups.pop(key, [])
        if items:
            async with self.slots:
                await self._send(items)

    def _queue_group(self, key, task, media):
        self.groups.setdefault(key, []).append((task, media))
        if key not in self.group_workers:
            self.group_workers[key] = self.create_background_task(self._send_group(key))

    @staticmethod
    def get_video_info(video_path: str) -> Union[Dict[str, int], None]:
        try:
            media_info = MediaInfo.parse(video_path)
            video_track = media_info.video_tracks[0]
            meta = {
                'width': video_track.width,
                'height': video_track.height,
                'duration': round(video_track.duration / 1000)
            }
            if all(meta.values()):
                return meta
        except Exception as e:
            log.error(f'获取视频元数据失败,{_t(KeyWord.REASON)}:"{e}"')

    async def get_input_media_document(
            self,
            chat_id: Union[int, str],
            file: Union[raw.types.InputFile, raw.types.InputFileBig],
            attributes: List[raw.types.DocumentAttributeFilename],
            mime_type: str,
    ) -> raw.types.InputMediaDocument:
        media = raw.types.InputMediaUploadedDocument(
            mime_type=mime_type,
            file=file,
            attributes=attributes,
            force_file=False,
            thumb=None
        )
        media = await self.client.invoke(
            raw.functions.messages.UploadMedia(
                peer=await self.client.resolve_peer(chat_id),
                media=media
            )
        )
        return raw.types.InputMediaDocument(
            id=raw.types.InputDocument(
                id=media.document.id,
                access_hash=media.document.access_hash,
                file_reference=media.document.file_reference
            )
        )

    async def _target_chat(self, link):
        if not isinstance(link, str) or not link.startswith('https://t.me/'):
            return link
        if link not in self.valid_link_cache:
            meta = await parse_link(client=self.client, link=link)
            chat_id = meta.get('chat_id')
            if not await get_chat_with_notify(user_client=self.client, chat_id=chat_id):
                raise ValueError('无法获取目标频道')
            self.valid_link_cache[link] = chat_id
        return self.valid_link_cache[link]

    async def create_upload_task(self, link: Union[str, int], upload_task: UploadTask) -> None:
        try:
            async with self.slots:
                upload_task.chat_id = await self._target_chat(link)
                path = upload_task.file_path
                upload_task.source_version = await asyncio.to_thread(self._file_version, path)
                size = upload_task.source_version[2]
                if not is_allow_upload(size, self.is_premium):
                    raise ValueError('上传大小超过限制(普通用户2000MiB,会员用户4000MiB)')
                if not upload_task.sha256:
                    upload_task.sha256 = await asyncio.to_thread(calc_sha256, path)
                if not upload_task.sha256:
                    raise ValueError('无法读取上传文件')
                if not size:
                    raise ValueError('上传文件大小为0')
                if size != upload_task.file_size:
                    raise ValueError('上传文件大小已变化')

                # Equal files share the same resume journal. Serialize their
                # updates, including the last write when a task is cancelled.
                lock = self.cache_locks.setdefault(upload_task.sha256, asyncio.Lock())
                async with lock:
                    await self._cache_io(upload_task.load_json, self.cache_dir)
                    media = await self._upload_with_retries(upload_task)
                    if size <= 10 * 1024 * 1024:
                        try:
                            await self._cache_io(os.remove, upload_task.upload_manager_path)
                        except OSError as error:
                            log.warning('无法清理上传缓存：%s', error)
                upload_task.status = UploadStatus.SUCCESS
                if upload_task.send_as_media_group and upload_task.media_group_id:
                    self._queue_group((link, upload_task.media_group_id), upload_task, media)
                else:
                    await self._send([(upload_task, media)])
        except Exception as error:
            upload_task.error_msg = str(error)
            upload_task.status = UploadStatus.FAILURE

    @staticmethod
    async def _cache_io(func, *args):
        write = asyncio.create_task(asyncio.to_thread(func, *args))
        try:
            return await asyncio.shield(write)
        except asyncio.CancelledError:
            await asyncio.gather(write, return_exceptions=True)
            raise

    async def _upload_with_retries(self, upload_task):
        for attempt in range(1, self.max_upload_retries + 1):
            try:
                return await self.__add_task(upload_task)
            except (ChatAdminRequired, ChannelPrivate_400, ChannelPrivate_406):
                raise
            except Exception as error:
                if isinstance(error, FilePartMissing) and error.value in upload_task.file_part:
                    upload_task.file_part.remove(error.value)
                    await self._cache_io(upload_task.save_json)
                if attempt == self.max_upload_retries:
                    raise
                log.info('重试上传 "%s" (%d/%d)：%s', upload_task.file_path, attempt,
                         self.max_upload_retries, error)
                await asyncio.sleep(1)

    async def __add_task(self, upload_task: UploadTask):
        upload_task.status = UploadStatus.UPLOADING
        task_id = self.pb.progress.add_task(
            description='📤',
            filename=truncate_display_filename(split_path(upload_task.file_path).get('file_name')),
            info=f'0.00B/{MetaData.suitable_units_display(upload_task.file_size)}',
            total=upload_task.file_size
        )
        self.current_task_num += 1
        try:
            MetaData.print_current_task_num(
                prompt=_t(KeyWord.CURRENT_UPLOAD_TASK), num=self.current_task_num)
            return await self.resume_upload(
                upload_task=upload_task,
                progress=self.pb.upload,
                progress_args=(self.pb.progress, task_id, upload_task)
            )
        finally:
            self.current_task_num -= 1
            self.pb.progress.remove_task(task_id=task_id)
            MetaData.print_current_task_num(
                prompt=_t(KeyWord.CURRENT_UPLOAD_TASK), num=self.current_task_num)

    def download_upload(self, with_upload: dict, file_path: str):
        link = with_upload['link']
        task = UploadTask(
            chat_id=None,
            file_path=file_path,
            file_id=self.client.rnd_id(),
            file_size=with_upload['file_size'],
            file_part=[],
            status=UploadStatus.PENDING,
            with_delete=with_upload.get('with_delete'),
            request_user_id=with_upload.get('request_user_id'),
            media_group_id=with_upload.get('media_group_id'),
            message_id=with_upload.get('message_id'),
            send_as_media_group=with_upload.get('send_as_media_group', False)
        )
        upload = self.create_background_task(self.create_upload_task(link, task))
        if task.send_as_media_group and task.media_group_id:
            key = (link, task.media_group_id)
            pending = self.pending_groups.setdefault(key, set())
            pending.add(upload)

            def finished(done):
                pending.discard(done)
                if not pending:
                    self.pending_groups.pop(key, None)

            upload.add_done_callback(finished)
