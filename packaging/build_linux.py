"""Build a Linux x86_64 one-file executable on an older glibc baseline."""
from pathlib import Path
import platform
import subprocess
import sys


def build():
    if sys.platform != 'linux' or platform.machine() != 'x86_64':
        raise SystemExit('Run this build on Linux x86_64.')
    root = Path(__file__).resolve().parent.parent
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--console',
               '--name=TRMD', '--paths=' + str(root),
               '--distpath=' + str(root / 'output'),
               '--workpath=' + str(root / 'output' / 'pyinstaller-linux-build'),
               '--specpath=' + str(root / 'output' / 'pyinstaller-linux-build'),
               '--hidden-import=main', '--hidden-import=pygments.lexers.data',
               '--collect-submodules=pyrogram', '--collect-data=pyrogram',
               '--collect-all=pymediainfo', '--exclude-module=pyreadline3',
               '--add-binary=' + str(root / 'res/bin/libmediainfo.so.0') + ':pymediainfo',
               '--add-binary=' + str(root / 'res/bin/ttyd.x86_64') + ':.',
               '--add-binary=' + str(root / 'res/bin/tmux.linux-amd64') + ':.',
               str(root / 'packaging/linux_launcher.py')]
    subprocess.run(command, cwd=root, check=True)


if __name__ == '__main__':
    build()
