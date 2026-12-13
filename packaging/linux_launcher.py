"""Linux executable entry point with offline diagnostics."""
import asyncio
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import traceback


def check_runtime():
    sys.argv.remove('--check-runtime')
    import main
    import pyrogram
    import tgcrypto
    from pyrogram.crypto import aes
    from pymediainfo import MediaInfo
    from module.ttyd import TTYD
    from module.tmux import TMUX
    from module.util import get_subprocess_args

    if getattr(aes, 'tgcrypto', None) is not tgcrypto:
        raise RuntimeError('Pyrogram is not using native TgCrypto')
    block = bytes(range(32))
    if aes.ige256_decrypt(aes.ige256_encrypt(block, block, block), block, block) != block:
        raise RuntimeError('TgCrypto round trip failed')
    if not MediaInfo.can_parse():
        raise RuntimeError('Bundled libmediainfo.so.0 could not be loaded')
    for tool in (TTYD(main.__file__), TMUX(main.__file__)):
        path = Path(tool.ttyd_path if isinstance(tool, TTYD) else tool.tmux_path)
        with path.open('rb') as binary:
            if binary.read(4) != b'\x7fELF':
                raise RuntimeError(f'Not a Linux executable: {path.name}')
        subprocess_args = [str(path), '--version' if isinstance(tool, TTYD) else '-V']
        subprocess.run(subprocess_args, check=True, timeout=15)
    if get_subprocess_args(main.__file__)[0] != sys.executable:
        raise RuntimeError('Packaged subprocess entry point is incorrect')
    client = pyrogram.Client('trmd_package_selftest', api_id=1, api_hash='0' * 32,
                             in_memory=True, no_updates=True)
    client.executor.shutdown(wait=False)
    print('Runtime check OK: imports, TgCrypto, MediaInfo, Linux tools, subprocess path, asyncio/client construction.')


def launch():
    asyncio.set_event_loop(asyncio.new_event_loop())
    os.environ['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    if '--check-runtime' in sys.argv:
        check_runtime()
    else:
        runpy.run_module('main', run_name='__main__')


if __name__ == '__main__':
    try:
        launch()
    except Exception:
        details = traceback.format_exc()
        print(details, file=sys.stderr)
        for folder in (Path(sys.executable).parent, Path(tempfile.gettempdir())):
            try:
                error_path = folder / 'TRMD_STARTUP_ERROR.log'
                error_path.write_text(details, encoding='utf-8')
                print(f'Startup error saved to: {error_path}', file=sys.stderr)
                break
            except OSError:
                pass
        raise SystemExit(1)
