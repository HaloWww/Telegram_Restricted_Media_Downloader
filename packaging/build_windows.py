"""Build a Windows one-file executable using the active Python environment."""
from pathlib import Path
import subprocess
import sys


def build():
    if sys.platform != 'win32':
        raise SystemExit('Run this build on Windows.')
    root = Path(__file__).resolve().parent.parent
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onefile', '--console',
               '--name=TRMD', '--paths=' + str(root),
               '--distpath=' + str(root / 'output'),
               '--workpath=' + str(root / 'output' / 'pyinstaller-build'),
               '--specpath=' + str(root / 'output' / 'pyinstaller-build'),
               '--icon=' + str(root / 'res' / 'icon.ico'),
               '--hidden-import=main', '--hidden-import=readline',
               '--collect-submodules=pyrogram', '--collect-data=pyrogram',
               '--collect-all=pymediainfo', '--hidden-import=pygments.lexers.data',
               '--add-binary=' + str(root / 'res' / 'bin' / 'ttyd.win32.exe') + ';.',
               '--add-binary=' + str(root / 'res' / 'bin' / 'tmux.exe') + ';.',
               str(root / 'packaging' / 'windows_launcher.py')]
    subprocess.run(command, cwd=root, check=True)


if __name__ == '__main__':
    build()
