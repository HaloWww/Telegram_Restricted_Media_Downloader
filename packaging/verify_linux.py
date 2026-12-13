"""Verify the Linux release offline and create its portable archive."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile

from PyInstaller.archive.readers import CArchiveReader


def verify():
    root = Path(__file__).resolve().parent.parent
    executable = root / 'output/TRMD'
    binary = executable.read_bytes()
    assert binary[:5] == b'\x7fELF\x02' and binary[18:20] == b'\x3e\x00', 'Expected ELF64 x86_64'
    archive = CArchiveReader(str(executable))
    assert not any(name.endswith(('.session', 'config.yaml')) for name in archive.toc)
    glibc_versions = set()
    for match in re.findall(rb'GLIBC_(\d+\.\d+)', binary[:archive._start_offset]):
        glibc_versions.add(tuple(map(int, match.split(b'.'))))
    for name in archive.toc:
        data = archive.extract(name)
        if data and data.startswith(b'\x7fELF'):
            glibc_versions.update(tuple(map(int, match.split(b'.'))) for match in re.findall(rb'GLIBC_(\d+\.\d+)', data))
    maximum = max(glibc_versions)
    assert maximum <= (2, 31), f'Unexpected glibc requirement: {maximum}'
    outputs = {}
    with tempfile.TemporaryDirectory(prefix='trmd-release-check-') as folder:
        folder = Path(folder)
        copy = folder / 'TRMD'
        shutil.copy2(executable, copy)
        copy.chmod(0o755)
        env = dict(os.environ, XDG_CONFIG_HOME=str(folder / 'config'))
        for option in ('--version', '--help', '--check-runtime'):
            result = subprocess.run([str(copy), option], cwd=folder, env=env,
                                    input='', text=True, capture_output=True, timeout=60)
            assert result.returncode == 0, result.stdout + result.stderr
            outputs[option] = (result.stdout + result.stderr).strip()
        result = subprocess.run([str(copy)], cwd=folder, env=env, input='', text=True,
                                capture_output=True, timeout=60)
        startup = result.stdout + result.stderr
        assert result.returncode != 0 and 'EOFError' in startup and 'api_id' in startup, startup
        assert 'ModuleNotFoundError' not in startup and 'ImportError' not in startup, startup
        outputs['first_run'] = 'Reached initial configuration prompt without a missing import; EOF input exits with diagnostics.'
    readme = root / 'output/README_Linux.txt'
    readme.write_text('''TRMD Linux x86_64 portable executable

适用于 Debian x86_64，要求 glibc 2.31 或更新（Debian 11 及更新版本）。
无需安装 Python。包含 TgCrypto 加速模块、下载并发与启动修复。

在 NAS 的 SSH 终端中运行：
  tar -xzf TRMD_Linux_x86_64.tar.gz
  chmod +x TRMD
  ./TRMD --check-runtime
  ./TRMD

首次运行按提示填写 Telegram 配置。迁移旧配置时，请自行将 config.yaml
和 session 文件放到相应目录；本压缩包不包含账号、密码或个人配置。
查看参数：./TRMD --help
后台使用可在 NAS 的 screen/tmux 会话中启动。
启动异常会写入程序旁的 TRMD_STARTUP_ERROR.log，无法写入时尝试 /tmp。
请放到允许执行程序的共享目录；noexec 挂载目录无法运行程序。

构建测试在 glibc 2.31 的隔离环境内完成。
''', encoding='utf-8')
    release = root / 'output/TRMD_Linux_x86_64.tar.gz'
    with tarfile.open(release, 'w:gz') as bundle:
        info = bundle.gettarinfo(str(executable), arcname='TRMD')
        info.mode = 0o755
        with executable.open('rb') as source:
            bundle.addfile(info, source)
        bundle.add(readme, arcname='README_Linux.txt')
    report = {'architecture': 'Linux ELF64 x86_64', 'max_required_glibc': '.'.join(map(str, maximum)),
              'executable_sha256': hashlib.sha256(binary).hexdigest(),
              'archive_sha256': hashlib.sha256(release.read_bytes()).hexdigest(), 'checks': outputs}
    (root / 'output/linux-build-verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    verify()
