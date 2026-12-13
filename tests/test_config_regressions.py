"""Exercise configuration migrations and headless startup without signing in."""
from copy import deepcopy
import errno
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

with patch.object(sys, 'argv', ['trmd-tests']):
    from module.config import GetStdioParams, GlobalConfig, UserConfig, _write_yaml
    from module.parser import PARSE_ARGS


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'config.yaml'
        self.enterContext(patch.multiple(PARSE_ARGS, quiet=True, config=str(self.path),
                                         session='', temp='', memory=None))
        self.enterContext(patch.object(UserConfig, 'ABSOLUTE_BACKUP_DIRECTORY', str(self.root / 'backups')))
        self.enterContext(patch.object(sys, 'stdin', io.StringIO()))
        self.enterContext(patch('module.config.console.log'))
        self.input = self.enterContext(patch('module.enums.console.input', side_effect=EOFError))
        self.legacy = {
            'api_id': '123456', 'api_hash': 'a' * 32, 'bot_token': '1:test',
            'download_type': ['video'], 'save_directory': str(self.root),
            'max_tasks': {'download': '8'}, 'max_retries': {'download': 0},
            'proxy': {'enable_proxy': True, 'hostname': 'localhost', 'port': 8123, 'scheme': 'socks5'},
        }

    def test_headless_upgrade_keeps_limits_and_proxy_without_prompt_or_second_write(self):
        self.path.write_text(yaml.safe_dump(self.legacy), encoding='utf-8')
        app = UserConfig()
        self.input.assert_not_called()
        self.assertEqual((app.max_download_task, app.max_upload_task), (8, 3))
        self.assertEqual(app.max_download_retries, 0)
        self.assertFalse(app.is_shutdown)
        self.assertEqual(app.proxy['hostname'], 'localhost')
        self.assertTrue(app.enable_proxy)
        self.assertEqual(yaml.safe_load(self.path.read_text(encoding='utf-8')), app.config)
        # A second run should preserve comments and work on read-only mounts.
        with self.path.open('a', encoding='utf-8') as stream:
            stream.write('# preserve me\n')
        with patch('module.config._write_yaml') as writer:
            self.assertEqual(UserConfig().config, app.config)
            writer.assert_not_called()
        self.input.assert_not_called()

    def test_global_upgrade_preserves_existing_flags_and_isolates_defaults(self):
        self.path.write_text('upload:\n  delete: true\nforward_type:\n  video: false\n', encoding='utf-8')
        defaults = deepcopy(GlobalConfig.TEMPLATE)
        with patch.object(GlobalConfig, 'PATH', str(self.path)):
            config = GlobalConfig()
            self.assertTrue(config.upload_delete)
            self.assertFalse(config.forward_type['video'])
            config.config['export_table']['count'] = True
            self.assertEqual(GlobalConfig.TEMPLATE, defaults)
            self.assertFalse(GlobalConfig().config['export_table']['count'])

    def test_finished_downloads_reuse_settings_until_edited_externally(self):
        values = deepcopy(GlobalConfig.TEMPLATE)
        self.path.write_text(yaml.safe_dump(values), encoding='utf-8')
        with patch.object(GlobalConfig, 'PATH', str(self.path)):
            config = GlobalConfig()
            with patch('module.config.yaml.safe_load', wraps=yaml.safe_load) as parse:
                for _ in range(10):
                    self.assertTrue(config.get_config('notice'))
                parse.assert_not_called()
                values['notice'] = False
                values['upload']['delete'] = True
                self.path.write_text(yaml.safe_dump(values) + '# changed\n', encoding='utf-8')
                self.assertFalse(config.get_config('notice'))
                self.assertTrue(config.upload_delete)
                parse.assert_called_once()

    def test_missing_user_settings_do_not_mutate_other_instances(self):
        self.legacy.pop('max_tasks')
        self.legacy.pop('proxy')
        self.path.write_text(yaml.safe_dump(self.legacy), encoding='utf-8')
        defaults = deepcopy(UserConfig.TEMPLATE)
        app = UserConfig()
        app.config['proxy']['enable_proxy'] = True
        app.config['bot_allowed_users'].append(42)
        self.assertEqual(UserConfig.TEMPLATE, defaults)
        self.assertEqual((app.max_download_task, app.max_upload_task), (3, 3))

    def test_invalid_yaml_left_intact(self):
        for data in ('api_id: [', '- invalid', 'a string'):
            with self.subTest(data=data):
                self.path.write_text(data, encoding='utf-8')
                with self.assertRaises(ValueError):
                    UserConfig()
                self.assertEqual(self.path.read_text(encoding='utf-8'), data)

    def test_input_eof_is_not_retried(self):
        for get_input in (GetStdioParams.get_links, GetStdioParams.get_max_download_task,
                          GetStdioParams.get_max_retry_count, GetStdioParams.get_is_shutdown):
            with self.subTest(method=get_input.__name__):
                self.input.side_effect = [EOFError, KeyboardInterrupt]
                with self.assertRaises(EOFError):
                    get_input(None)
        self.assertFalse(GetStdioParams.get_is_re_config()['is_re_config'])

    def test_failed_replacement_preserves_previous_file_and_cleans_up(self):
        self.path.write_bytes(b'initial: true\n')
        with patch('module.config.os.replace', side_effect=OSError(errno.ENOSPC, 'disk full')):
            with self.assertRaises(OSError):
                _write_yaml(str(self.path), {'updated': True})
        self.assertEqual(self.path.read_bytes(), b'initial: true\n')
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_bind_mount_rewrite_truncates_old_contents(self):
        self.path.write_bytes(b'original_key: previous contents\n')
        with patch('module.config.os.replace', side_effect=OSError(errno.EBUSY, 'mounted')):
            _write_yaml(str(self.path), {'value': 1})
        self.assertEqual(yaml.safe_load(self.path.read_bytes()), {'value': 1})
        self.assertEqual(list(self.root.iterdir()), [self.path])

    @unittest.skipUnless(os.name == 'posix', 'POSIX permissions and symlinks')
    def test_symlink_target_is_updated_in_place_with_original_permissions(self):
        target = self.root / 'real.yaml'
        target.write_bytes(b'value: 1\n')
        target.chmod(0o640)
        self.path.symlink_to(target.name)
        _write_yaml(str(self.path), {'value': 2})
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(yaml.safe_load(target.read_bytes()), {'value': 2})
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)


if __name__ == '__main__':
    unittest.main()
