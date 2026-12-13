# coding=UTF-8
# Author:Gentlesprite
# Software:PyCharm
# Time:2025/2/25 1:32
# File:config.py
import errno
import os
import shutil
import stat
import sys
import logging
import datetime
import subprocess
import tempfile
from copy import deepcopy

from typing import Union

from module import (
    yaml,
    CustomDumper,
    GLOBAL_CONFIG_NAME,
    GLOBAL_CONFIG_PATH,
    FILE_LOG_LEVEL,
    CONSOLE_LOG_LEVEL,
    log,
    console,
    PLATFORM
)
from module.language import _t
from module.parser import PARSE_ARGS
from module.path_tool import safe_scan_directory_file
from module.enums import (
    KeyWord,
    GetStdioParams,
    ProcessConfig
)


def _write_yaml(path: str, config: dict) -> None:
    """先写同目录的临时文件，避免更新中断时截断现有配置。"""
    target = os.path.realpath(path)
    data = yaml.dump(config, Dumper=CustomDumper, allow_unicode=True).encode('utf-8')
    try:
        previous = os.stat(target)
    except FileNotFoundError:
        previous = None

    with tempfile.NamedTemporaryFile(dir=os.path.dirname(target), delete_on_close=False) as temp:
        temp.write(data)
        temp.flush()
        if previous is not None:
            if hasattr(os, 'fchown') and (previous.st_uid, previous.st_gid) != (os.geteuid(), os.getegid()):
                os.fchown(temp.fileno(), previous.st_uid, previous.st_gid)
            os.chmod(temp.name, stat.S_IMODE(previous.st_mode))
        os.fsync(temp.fileno())
        temp.close()
        try:
            os.replace(temp.name, target)
        except OSError as exc:
            if exc.errno != errno.EBUSY or previous is None:
                raise
            # Docker 单文件挂载点不能替换 inode。仅在这种情况下原地更新。
            with open(target, 'r+b') as mounted:
                mounted.write(data)
                mounted.truncate()
                mounted.flush()
                os.fsync(mounted.fileno())


class BaseConfig:
    FILE_NAME: str = 'base_config.yaml'
    PATH: str = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), FILE_NAME)
    TEMPLATE: dict = {}

    def __init__(self):
        self.config: dict = deepcopy(self.TEMPLATE)
        self.config_path: str = self.PATH
        self._loaded_version = None

    @staticmethod
    def add_missing_keys(target, template, log_message) -> None:
        """添加缺失的配置文件参数。"""
        for key, value in template.items():
            if key not in target:
                target[key] = deepcopy(value)
                console.log(log_message.format(key))

    @staticmethod
    def remove_extra_keys(target, template, log_message) -> None:
        """删除多余的配置文件参数。"""
        keys_to_remove: list = [key for key in target.keys() if key not in template]
        for key in keys_to_remove:
            target.pop(key)
            console.log(log_message.format(key))

    def process_nesting(self, param_name: str, config: dict, **kwargs):
        if param_name in config:
            param_template = self.TEMPLATE.get(param_name)
            param_config = config.get(param_name)
            if not isinstance(param_config, dict):
                param_config: dict = {}
                config[param_name] = param_config
            self.add_missing_keys(
                target=param_config,
                template=param_template,
                log_message='"{}"'
                            f'不在{param_name}配置文件中,已添加。',
                **kwargs
            )
            self.remove_extra_keys(
                target=param_config,
                template=param_template,
                log_message='"{}"'
                            f'不在{param_name}配置文件中,已删除。',
                **kwargs
            )

    @staticmethod
    def _version(info):
        return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def load_config(self) -> bool:
        """全局设置支持运行时修改，连续完成多项下载时只解析一次未变化的文件。"""
        try:
            try:
                version = self._version(os.stat(self.PATH))
            except FileNotFoundError:
                _write_yaml(self.PATH, self.config)
                return False
            if self._loaded_version == version:
                return False
            # Compare path metadata consistently. On Windows fstat and stat
            # can disagree on the file ID even when the file has not changed.
            # A replacement after the stat triggers another read next time.
            with open(file=self.PATH, mode='r', encoding='UTF-8') as f:
                config = yaml.safe_load(f)
            if not isinstance(config, dict):
                raise ValueError('The file is empty or has invalid format.')
            self.config = config
            self._loaded_version = version
            return True
        except (OSError, ValueError, yaml.YAMLError) as e:
            log.error(f'读取全局配置文件失败，继续使用当前配置。{_t(KeyWord.REASON)}:"{e}"')
            return False

    def save_config(self, config: dict) -> None:
        """保存配置文件。"""
        try:
            _write_yaml(self.config_path, config)
            log.info('全局配置文件已保存。')
        except Exception as e:
            log.error(f'保存全局配置文件失败,{_t(KeyWord.REASON)}:"{e}"')
        finally:
            self.config = config

    def get_config(self, param, error_param=None) -> Union[str, None]:
        """获取实时的配置文件。"""
        self.load_config()
        return self.config.get(param, error_param)


class UserConfig(BaseConfig):
    DIRECTORY_NAME: str = os.path.dirname(os.path.abspath(sys.argv[0]))  # 获取软件工作绝对目录。
    FILE_NAME: str = 'config.yaml'  # 配置文件名。
    PATH: str = os.path.join(DIRECTORY_NAME, FILE_NAME)
    TEMPLATE: dict = {
        'api_id': None,
        'api_hash': None,
        'bot_token': None,
        'bot_admin_users': [],  # 机器人管理员用户ID列表,登录主账号始终为管理员。
        'bot_allowed_users': [],  # 机器人普通用户ID列表,仅允许使用下载相关功能。
        'session_directory': None,
        'proxy': {
            'enable_proxy': None,
            'scheme': None,
            'hostname': None,
            'port': None,
            'username': None,
            'password': None
        },
        'links': None,
        'save_directory': None,  # v1.3.0 将配置文件中save_path的参数名修改为save_directory。
        'temp_directory': None,
        'download_file_mode': '0777',  # 下载完成后的文件权限,使用八进制字符串。
        'memory_download_limit': 0,  # 内存下载容量上限(MB),0为关闭。
        'video_filename_default_mode': 'new',  # 视频命名默认逻辑:new或old。
        'video_filename_prompt_timeout': 5,  # 视频命名选择等待秒数,0为不等待。
        'max_tasks': {
            'download': None,
            'upload': None
        },
        'is_shutdown': None,
        'download_type': None,
        'max_retries': {
            'download': None,
            'upload': None
        }
    }
    TEMP_DIRECTORY: str = os.path.join(os.getcwd(), 'temp')
    BACKUP_DIRECTORY: str = 'ConfigBackup'
    ABSOLUTE_BACKUP_DIRECTORY: str = os.path.join(DIRECTORY_NAME, BACKUP_DIRECTORY)
    WORK_DIRECTORY: str = os.path.join(os.getcwd(), 'sessions')

    def __init__(self):
        super().__init__()
        self.config_path: str = PARSE_ARGS.config if PARSE_ARGS.config.endswith('.yaml') else UserConfig.PATH
        self.platform: str = PLATFORM
        self.history_timestamp: dict = {}
        self.input_link: list = []
        self.last_record: dict = {}
        self.difference_timestamp: dict = {}
        self.download_type: list = []
        self.record_dtype: set = set()
        self.record_flag: bool = False
        self.modified: bool = False
        if not PARSE_ARGS.quiet or (sys.stdin and sys.stdin.isatty()):
            self.get_last_history_record()
        self.is_change_account: bool = True
        self.re_config: bool = False
        self.config = self.config_guide()
        self.api_hash = self.config.get('api_hash')
        self.api_id = self.config.get('api_id')
        self.bot_token = self.config.get('bot_token')
        self.bot_admin_users: list = self.normalize_bot_allowed_users(self.config.get('bot_admin_users'))
        self.bot_allowed_users: list = [
            user_id for user_id in self.normalize_bot_allowed_users(self.config.get('bot_allowed_users'))
            if user_id not in self.bot_admin_users
        ]
        self.download_type: list = self.config.get('download_type')
        self.is_shutdown: bool = self.config.get('is_shutdown')
        self.links: str = self.config.get('links')
        self.max_download_task: int = self.config['max_tasks']['download']
        self.max_download_retries: int = self.config['max_retries']['download']
        self.max_upload_task: int = self.config['max_tasks']['upload']
        self.max_upload_retries: int = self.config['max_retries']['upload']
        self.proxy: dict = self.config.get('proxy', {})
        self.enable_proxy: bool = self.proxy.get('enable_proxy', False)
        self.save_directory: str = self.config.get('save_directory')
        self.work_directory: str = PARSE_ARGS.session or (
                self.config.get('session_directory') or UserConfig.WORK_DIRECTORY)
        self.temp_directory: str = PARSE_ARGS.temp or (self.config.get('temp_directory') or UserConfig.TEMP_DIRECTORY)
        self.download_file_mode: int = self.normalize_download_file_mode(self.config.get('download_file_mode'))
        self.memory_download_limit: int = self.normalize_memory_download_limit(
            self.config.get('memory_download_limit'))
        self.memory_download_limit_bytes: int = self.memory_download_limit * 1024 * 1024
        self.video_filename_default_mode: str = self.normalize_video_filename_default_mode(
            self.config.get('video_filename_default_mode'))
        self.video_filename_prompt_timeout: int = self.normalize_video_filename_prompt_timeout(
            self.config.get('video_filename_prompt_timeout'))

    @staticmethod
    def normalize_download_file_mode(value) -> int:
        try:
            if isinstance(value, int) and 0 <= value <= 0o777:
                mode = value
            else:
                mode = int(str(value or '0777').strip(), 8)
        except (TypeError, ValueError):
            return 0o777
        return mode if 0 <= mode <= 0o7777 else 0o777

    @staticmethod
    def normalize_memory_download_limit(value) -> int:
        """规范化内存下载容量上限(MB),0表示关闭。"""
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def normalize_video_filename_default_mode(value) -> str:
        value = str(value or 'new').strip().lower()
        return value if value in ('new', 'old') else 'new'

    @staticmethod
    def normalize_video_filename_prompt_timeout(value) -> int:
        try:
            return max(0, int(value if value is not None else 5))
        except (TypeError, ValueError):
            return 5

    @staticmethod
    def normalize_bot_allowed_users(value) -> list:
        if value is None:
            return []
        if not isinstance(value, list):
            value = [value]
        user_ids = []
        for user_id in value:
            try:
                user_id = int(str(user_id).strip())
            except (TypeError, ValueError):
                continue
            if user_id not in user_ids:
                user_ids.append(user_id)
        return user_ids

    def get_last_history_record(self) -> None:
        """获取最近一次保存的历史配置文件。"""
        # 首先判断是否存在目录文件。
        try:
            res: list = safe_scan_directory_file(UserConfig.ABSOLUTE_BACKUP_DIRECTORY)
        except FileNotFoundError:
            return
        except Exception as e:
            log.error(f'读取历史文件时发生错误,{_t(KeyWord.REASON)}:"{e}"')
            return
        file_start: str = 'history_'
        file_end: str = '_config.yaml'

        now_timestamp: float = datetime.datetime.now().timestamp()  # 获取当前的时间戳。
        if res:
            for i in res:  # 找出离当前时间最近的配置文件。
                try:
                    if i.startswith(file_start) and i.endswith(file_end):
                        format_date_str = i.replace(file_start, '').replace(file_end, '').replace('_', ' ')
                        to_datetime_obj = datetime.datetime.strptime(format_date_str, '%Y-%m-%d %H-%M-%S')
                        timestamp = to_datetime_obj.timestamp()
                        self.history_timestamp[timestamp] = i
                except ValueError:
                    pass
                except Exception as _:
                    pass
            for i in self.history_timestamp.keys():
                self.difference_timestamp[now_timestamp - i] = i
            if self.history_timestamp:  # 如果有符合条件的历史配置文件。
                self.last_record: dict = self.__find_history_config()

        else:
            return

    def __find_history_config(self) -> dict:
        """找到历史配置文件。"""
        if not self.history_timestamp:
            return {}
        if not self.difference_timestamp:
            return {}
        try:
            min_key: int = min(self.difference_timestamp.keys())
            min_diff_timestamp: str = self.difference_timestamp.get(min_key)
            min_config_file: str = self.history_timestamp.get(min_diff_timestamp)
            if not min_config_file:
                return {}
            last_config_file: str = os.path.join(UserConfig.ABSOLUTE_BACKUP_DIRECTORY, min_config_file)  # 拼接文件路径。
            with open(file=last_config_file, mode='r', encoding='UTF-8') as f:
                config: dict = yaml.safe_load(f)
            last_record: dict = self.__check_params(config, history=True)  # v1.1.6修复读取历史如果缺失字段使得flag置True。

            if last_record == UserConfig.TEMPLATE:
                # 从字典中删除当前文件。
                self.history_timestamp.pop(min_diff_timestamp, None)
                self.difference_timestamp.pop(min_key, None)
                # 递归调用。
                return self.__find_history_config()
            else:
                return last_record
        except Exception as _:
            return {}

    def add_missing_keys(self, target, template, log_message, history=False) -> None:
        """添加缺失的配置文件参数。"""
        for key, value in template.items():
            if key not in target:
                target[key] = deepcopy(value)
                if not history:
                    console.log(log_message.format(key))
                    self.modified = True
                    self.record_flag = True

    def remove_extra_keys(self, target, template, log_message, history=False) -> None:
        """删除多余的配置文件参数。"""
        keys_to_remove: list = [key for key in target.keys() if key not in template]
        for key in keys_to_remove:
            target.pop(key)
            if not history:
                console.log(log_message.format(key))
                self.modified = True
                self.record_flag = True

    def __check_params(self, config: dict, history=False) -> dict:
        """检查配置文件的参数是否完整。"""
        # 如果 config 为 None，初始化为一个空字典。
        if config is None:
            config = {}

        # 处理父级参数。
        self.add_missing_keys(
            target=config,
            template=UserConfig.TEMPLATE,
            log_message='"{}"不在配置文件中,已添加。',
            history=history
        )

        for name in ('proxy', 'max_tasks', 'max_retries'):
            self.process_nesting(param_name=name, config=config, history=history)

        # 删除父级模板中没有的字段。
        self.remove_extra_keys(
            target=config,
            template=UserConfig.TEMPLATE,
            log_message='"{}"不在模板中,已删除。',
            history=history
        )

        return config

    def load_config(self) -> dict:
        """升级缺失的字段，保留现有设置。损坏的文件不自动覆盖。"""
        try:
            with open(self.config_path, 'r', encoding='UTF-8') as f:
                config = yaml.safe_load(f)
        except FileNotFoundError:
            config = deepcopy(self.TEMPLATE)
            _write_yaml(self.config_path, config)
            console.log('未找到配置文件,已生成新的模板文件。')
        except (UnicodeDecodeError, yaml.YAMLError):
            raise ValueError(f'无法解析配置文件 "{self.config_path}"，请检查 UTF-8 编码和 YAML 格式。') from None
        if config is not None and not isinstance(config, dict):
            raise ValueError(f'配置文件 "{self.config_path}" 的顶层必须是键值映射。')
        config = self.__check_params(config)
        self.re_config = config == self.TEMPLATE
        return config

    def backup_config(
            self,
            backup_config: dict,
            error_config: bool = False,
            force: bool = False
    ) -> None:  # v1.2.9 更正backup_config参数类型。
        """备份当前的配置文件。"""
        if backup_config != UserConfig.TEMPLATE or force:  # v1.2.9 修复比较变量错误的问题。
            # 备份时保留原文件与软链接，避免中断交互后找不到原配置。
            os.makedirs(UserConfig.ABSOLUTE_BACKUP_DIRECTORY, exist_ok=True)
            prefix = 'error_history_' if error_config else 'history_'
            timestamp = datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
            backup_path = os.path.join(UserConfig.ABSOLUTE_BACKUP_DIRECTORY, f'{prefix}{timestamp}_config.yaml')
            shutil.copy2(self.config_path, backup_path)
            console.log(f'原来的配置文件已备份至"{backup_path}"', style='#B1DB74')
        else:
            console.log('配置文件与模板文件完全一致,无需备份。')

    def config_guide(self) -> dict:
        """引导用户以交互式的方式修改、保存配置文件。"""
        exit_flag: bool = False
        pre_load_config: dict = self.load_config()
        initial = deepcopy(pre_load_config)
        if (PARSE_ARGS.quiet or not sys.stdin or not sys.stdin.isatty()) and not self.re_config:
            # 旧版本缺少这些可选项时沿用交互向导的默认值。
            if pre_load_config['max_tasks']['download'] is None:
                pre_load_config['max_tasks']['download'] = 3
            if pre_load_config['max_retries']['download'] is None:
                pre_load_config['max_retries']['download'] = 5
            if pre_load_config['is_shutdown'] is None:
                pre_load_config['is_shutdown'] = False
        gsp = GetStdioParams()
        # v1.1.0 更替api_id和api_hash位置,与telegram申请的api位置对应以免输错。
        try:
            if not self.modified and pre_load_config != UserConfig.TEMPLATE:
                re_config: bool = False if PARSE_ARGS.quiet else gsp.get_is_re_config().get('is_re_config')
                self.re_config = re_config
                if re_config:
                    # 缓存原有的session_directory，防止重新配置时丢失。
                    origin_session_directory = pre_load_config.get('session_directory')
                    self.backup_config(backup_config=pre_load_config, error_config=False, force=True)
                    pre_load_config = deepcopy(UserConfig.TEMPLATE)
                    self.get_last_history_record()  # 更新到上次填写的记录。
                    if not PARSE_ARGS.session:
                        self.is_change_account = gsp.get_is_change_account(valid_format='y|n').get(
                            'is_change_account')
                        if self.is_change_account:
                            pre_load_config['session_directory'] = gsp.get_session_directory().get('session_directory')
                        else:
                            pre_load_config['session_directory'] = origin_session_directory
            _api_id: Union[str, None] = pre_load_config.get('api_id')
            _api_hash: Union[str, None] = pre_load_config.get('api_hash')
            _bot_token: Union[str, None] = pre_load_config.get('bot_token')
            _bot_admin_users: list = self.normalize_bot_allowed_users(pre_load_config.get('bot_admin_users'))
            _bot_allowed_users: list = [
                user_id for user_id in self.normalize_bot_allowed_users(pre_load_config.get('bot_allowed_users'))
                if user_id not in _bot_admin_users
            ]
            _links: Union[str, None] = pre_load_config.get('links')
            _save_directory: Union[str, None] = pre_load_config.get('save_directory')
            _max_download_task: Union[int, None] = pre_load_config.get('max_tasks', {'download': 3}).get('download')
            _max_download_retries: Union[int, None] = pre_load_config.get('max_retries', {'download': 5}).get(
                'download')
            _download_type: Union[list, None] = pre_load_config.get('download_type')
            _is_shutdown: Union[bool, None] = pre_load_config.get('is_shutdown')
            _download_file_mode: int = self.normalize_download_file_mode(pre_load_config.get('download_file_mode'))
            _memory_download_limit: int = self.normalize_memory_download_limit(
                pre_load_config.get('memory_download_limit'))
            _video_filename_default_mode: str = self.normalize_video_filename_default_mode(
                pre_load_config.get('video_filename_default_mode'))
            _video_filename_prompt_timeout: int = self.normalize_video_filename_prompt_timeout(
                pre_load_config.get('video_filename_prompt_timeout'))
            _proxy_config: dict = pre_load_config.get('proxy', {})
            _enable_proxy: Union[str, bool] = _proxy_config.get('enable_proxy', False)
            _proxy_scheme: Union[str, bool] = _proxy_config.get('scheme', False)
            _proxy_hostname: Union[str, bool] = _proxy_config.get('hostname', False)
            _proxy_port: Union[str, bool] = _proxy_config.get('port', False)
            _proxy_username: Union[str, bool] = _proxy_config.get('username', False)
            _proxy_password: Union[str, bool] = _proxy_config.get('password', False)
            proxy_record: dict = self.last_record.get('proxy', {})  # proxy的历史记录。
            enable_bot: bool = False  # 是否打开机器人。
            if any([not _api_id, not _api_hash, not _save_directory, not _max_download_task, not _download_type]):
                console.print('「注意」直接回车代表使用上次的记录。',
                              style='#B1DB74')
            if self.is_change_account or _api_id is None or _api_hash is None or self.re_config:
                if not _api_id:
                    api_id, record_flag = gsp.get_api_id(
                        last_record=self.last_record.get('api_id')).values()
                    if record_flag:
                        self.record_flag = record_flag
                        pre_load_config['api_id'] = api_id
                if not _api_hash:
                    api_hash, record_flag = gsp.get_api_hash(
                        last_record=self.last_record.get('api_hash'),
                        valid_length=32).values()
                    if record_flag:
                        self.record_flag = record_flag
                        pre_load_config['api_hash'] = api_hash
            if not _bot_token and self.re_config:
                enable_bot: bool = gsp.get_enable_bot(valid_format='y|n').get('enable_bot')
                if enable_bot:
                    bot_token, record_flag = gsp.get_bot_token(
                        last_record=self.last_record.get('bot_token'),
                        valid_format=':').values()
                    if record_flag:
                        self.record_flag = record_flag
                        pre_load_config['bot_token'] = bot_token
            if not _links and not _bot_token:
                links, record_flag = gsp.get_links(
                    last_record=self.last_record.get('links'),
                    valid_format='.txt',
                    enable_bot=True if enable_bot else False).values()
                if record_flag:
                    self.record_flag = record_flag
                    pre_load_config['links'] = links
            if not _save_directory or self.re_config:
                save_directory, record_flag = gsp.get_save_directory(
                    last_record=self.last_record.get('save_directory')).values()
                if record_flag:
                    self.record_flag = record_flag
                    pre_load_config['save_directory'] = save_directory
            if not _max_download_task or self.re_config:
                max_download_task, record_flag = gsp.get_max_download_task(
                    last_record=self.last_record.get('max_tasks', {'download': 3}).get('download')).values()
                if record_flag:
                    self.record_flag = record_flag
                    pre_load_config.get('max_tasks')['download'] = max_download_task
            if _max_download_retries is None or self.re_config:
                max_retry_count, record_flag = gsp.get_max_retry_count(
                    last_record=self.last_record.get('max_retries', {'download': 5}).get('download')).values()
                if record_flag:
                    self.record_flag = record_flag
                    pre_load_config.get('max_retries')['download'] = max_retry_count
            if not _download_type or self.re_config:
                download_type, record_flag = gsp.get_download_type(
                    last_record=self.last_record.get('download_type')).values()
                if record_flag:
                    self.record_flag = record_flag
                    pre_load_config['download_type'] = download_type
            if _is_shutdown is None or self.re_config:
                is_shutdown, _is_shutdown_record_flag = gsp.get_is_shutdown(
                    last_record=self.last_record.get('is_shutdown'),
                    valid_format='y|n').values()
                if _is_shutdown_record_flag:
                    self.record_flag = True
                    pre_load_config['is_shutdown'] = is_shutdown
            # 是否开启代理
            if not _enable_proxy and self.re_config:
                valid_format: str = 'y|n'
                is_enable_proxy, is_ep_record_flag = gsp.get_enable_proxy(
                    last_record=proxy_record.get('enable_proxy', False),
                    valid_format=valid_format).values()
                if is_ep_record_flag:
                    self.record_flag = True
                    _proxy_config['enable_proxy'] = is_enable_proxy
            # 如果需要使用代理。
            # 如果上面配置的enable_proxy为True或本来配置文件中的enable_proxy就为True。
            if _proxy_config.get('enable_proxy') is True or _enable_proxy is True:
                if ProcessConfig.is_proxy_input(proxy_config=_proxy_config):
                    if not _proxy_scheme:
                        scheme, record_flag = gsp.get_scheme(
                            last_record=proxy_record.get('scheme'),
                            valid_format=['http', 'socks4',
                                          'socks5']
                        ).values()
                        if record_flag:
                            self.record_flag = True
                            _proxy_config['scheme'] = scheme
                    if not _proxy_hostname:
                        hostname, record_flag = gsp.get_hostname(
                            proxy_config=_proxy_config,
                            last_record=proxy_record.get('hostname'),
                            valid_format='x.x.x.x').values()
                        if record_flag:
                            self.record_flag = True
                            _proxy_config['hostname'] = hostname
                    if not _proxy_port:
                        port, record_flag = gsp.get_port(
                            proxy_config=_proxy_config,
                            last_record=proxy_record.get('port'),
                            valid_format='0~65535').values()
                        if record_flag:
                            self.record_flag = True
                            _proxy_config['port'] = port
                    if not all([_proxy_username, _proxy_password]):
                        username, password, record_flag = gsp.get_proxy_authentication().values()
                        if record_flag:
                            self.record_flag = True
                            _proxy_config['username'] = username
                            _proxy_config['password'] = password
        except KeyboardInterrupt:
            n: bool = True
            try:
                if self.record_flag:
                    print('\n')
                    if gsp.get_is_ki_save_config().get('is_ki_save_config'):
                        self.save_config(pre_load_config)
                        console.log('配置已保存!')
                    else:
                        console.log('不保存当前填写参数。')
                else:
                    raise SystemExit(0)
            except KeyboardInterrupt:
                n: bool = False
                print('\n')
                console.log('不保存当前填写参数(用户手动终止配置参数)。')
            finally:
                if n:
                    print('\n')
                    console.log('用户手动终止配置参数。')
                self.ctrl_c()
                exit_flag: bool = True
        if exit_flag:
            raise SystemExit(0)
        for name in ('max_tasks', 'max_retries'):
            settings = pre_load_config[name]
            if not settings['upload']:
                settings['upload'] = 3
            for direction in ('download', 'upload'):
                minimum = 0 if (name, direction) == ('max_retries', 'download') else 1
                value = settings[direction]
                if not str(value).strip().isdecimal() or int(value) < minimum:
                    raise ValueError(f'配置项 {name}.{direction} 必须是大于等于 {minimum} 的整数。')
                settings[direction] = int(value)
        if not PARSE_ARGS.session:
            _session_directory = pre_load_config.get(
                'session_directory',
                UserConfig.WORK_DIRECTORY) or UserConfig.WORK_DIRECTORY
            pre_load_config['session_directory'] = _session_directory
        else:
            pre_load_config['session_directory'] = PARSE_ARGS.session

        if not PARSE_ARGS.temp:
            _temp_directory = pre_load_config.get(
                'temp_directory',
                UserConfig.TEMP_DIRECTORY) or UserConfig.TEMP_DIRECTORY
            pre_load_config['temp_directory'] = _temp_directory
        else:
            pre_load_config['temp_directory'] = PARSE_ARGS.temp
        pre_load_config['memory_download_limit'] = self.normalize_memory_download_limit(
            PARSE_ARGS.memory if PARSE_ARGS.memory is not None else _memory_download_limit)
        pre_load_config['download_file_mode'] = f'{_download_file_mode:04o}'
        pre_load_config['bot_admin_users'] = _bot_admin_users
        pre_load_config['bot_allowed_users'] = _bot_allowed_users
        pre_load_config['video_filename_default_mode'] = _video_filename_default_mode
        pre_load_config['video_filename_prompt_timeout'] = _video_filename_prompt_timeout
        if self.modified or pre_load_config != initial:
            self.save_config(pre_load_config)
        return pre_load_config

    def save_config(self, config: dict) -> None:
        """保存配置文件。"""
        try:
            _write_yaml(self.config_path, config)
            log.info('配置文件已保存。')
        except Exception as e:
            log.error(f'保存配置文件失败,{_t(KeyWord.REASON)}:"{e}"')

    def ctrl_c(self):
        if not sys.stdin or not sys.stdin.isatty():
            return None
        if self.platform == 'Windows':
            subprocess.run('pause', shell=True)
        else:
            try:
                console.input('请按「Enter」键继续. . .')
            except (KeyboardInterrupt, EOFError):
                pass


class GlobalConfig(BaseConfig):
    FILE_NAME: str = GLOBAL_CONFIG_NAME
    PATH: str = GLOBAL_CONFIG_PATH
    TEMPLATE: dict = {
        'notice': True,
        'file_log_level': logging.getLevelName(FILE_LOG_LEVEL),
        'console_log_level': logging.getLevelName(CONSOLE_LOG_LEVEL),
        'export_table': {
            'link': False,
            'count': False,
            'upload': False
        },
        'upload':
            {
                'download_upload': True,
                'delete': False
            },
        'forward_type':
            {
                'video': True,
                'photo': True,
                'audio': True,
                'document': True,
                'voice': True,
                'text': True,
                'animation': True,
                'video_note': True
            }
    }

    def __init__(self):
        super().__init__()
        self.default_upload_nesting = deepcopy(self.TEMPLATE['upload'])
        self.default_forward_type_nesting = deepcopy(self.TEMPLATE['forward_type'])
        if not self.load_config():
            self._update_settings()

    def load_config(self) -> bool:
        if not super().load_config():
            return False
        self.__check_params(deepcopy(self.config))
        self._update_settings()
        return True

    def get_nesting_config(self, default_nesting, param, nesting_param):
        return self.config.get(param, default_nesting).get(nesting_param)

    def save_config(self, config: dict) -> None:
        super().save_config(config)
        self._update_settings()
        p = '全局配置文件已重新加载。'
        console.log(p, style='#FF4689')
        log.info(f'{p}{self.config}')

    def _update_settings(self):
        self.download_upload = self.get_nesting_config(
            default_nesting=self.default_upload_nesting,
            param='upload',
            nesting_param='download_upload'
        )
        self.upload_delete = self.get_nesting_config(
            default_nesting=self.default_upload_nesting,
            param='upload',
            nesting_param='delete'
        )
        self.forward_type: dict = self.config.get('forward_type')

    def __check_params(self, config: dict) -> None:
        if config is None:
            config = {}

        # 处理父级参数。
        self.add_missing_keys(
            target=config,
            template=self.TEMPLATE,
            log_message='"{}"不在全局配置文件中,已添加。'
        )
        # 处理嵌套参数。
        self.process_nesting(param_name='export_table', config=config)
        self.process_nesting(param_name='upload', config=config)
        self.process_nesting(param_name='forward_type', config=config)
        # 删除父级模板中没有的字段。
        self.remove_extra_keys(
            target=config,
            template=self.TEMPLATE,
            log_message='"{}"不在模板中,已删除。'
        )

        if config != self.config:
            self.config = config
            self.save_config(self.config)
