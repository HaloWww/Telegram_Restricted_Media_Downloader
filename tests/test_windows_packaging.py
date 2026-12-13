import sys
import unittest
from unittest.mock import patch

with patch.object(sys, 'argv', ['trmd-tests']):
    from module import util


class PackagedRuntimeTests(unittest.TestCase):
    def test_frozen_subprocess_reexecutes_the_executable_without_python_script(self):
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, 'executable', 'C:/TRMD/TRMD.exe'), \
                patch.object(sys, 'argv', ['relative-name.exe']):
            self.assertEqual(util.get_subprocess_args('C:/bundle/main.py'), ['C:/TRMD/TRMD.exe'])
            self.assertTrue(util.is_nuitka())

    def test_source_subprocess_still_uses_python_and_script(self):
        with patch.object(sys, 'frozen', False, create=True), \
                patch.object(sys, 'executable', 'C:/Python/python.exe'):
            self.assertEqual(util.get_subprocess_args('main.py'), ['C:/Python/python.exe', 'main.py'])


if __name__ == '__main__':
    unittest.main()
