"""Windows executable entry point; preserve diagnostics when startup fails."""
import asyncio
import os
from pathlib import Path
import runpy
import sys
import traceback


def check_runtime():
    # This check never loads account configuration or connects to Telegram.
    sys.argv.remove('--check-runtime')
    import main
    import pyrogram
    from pymediainfo import MediaInfo
    from module.ttyd import TTYD
    from module.tmux import TMUX
    from module.util import get_subprocess_args

    if not MediaInfo.can_parse():
        raise RuntimeError('MediaInfo.dll could not be loaded')
    for tool in (TTYD(main.__file__), TMUX(main.__file__)):
        path = Path(tool.ttyd_path if isinstance(tool, TTYD) else tool.tmux_path)
        with path.open('rb') as binary:
            if binary.read(2) != b'MZ':
                raise RuntimeError(f'Not a Windows executable: {path.name}')
    if get_subprocess_args(main.__file__)[0] != sys.executable:
        raise RuntimeError('Packaged subprocess entry point is incorrect')
    client = pyrogram.Client('trmd_package_selftest', api_id=1, api_hash='0' * 32,
                             in_memory=True, no_updates=True)
    client.executor.shutdown(wait=False)
    print('Runtime check OK: imports, MediaInfo, Windows tools, subprocess path, asyncio/client construction.')


def launch():
    # Kurigram and the application constructor need a current event loop.
    asyncio.set_event_loop(asyncio.new_event_loop())
    # A re-executed one-file child must own its extraction directory.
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
        error_path = Path(sys.executable).parent / 'TRMD_STARTUP_ERROR.log'
        try:
            error_path.write_text(details, encoding='utf-8')
            print(f'启动失败，详细信息已保存至：{error_path}', file=sys.stderr)
        except OSError:
            error_path = Path(os.environ.get('TEMP', '.')) / 'TRMD_STARTUP_ERROR.log'
            try:
                error_path.write_text(details, encoding='utf-8')
                print(f'启动失败，详细信息已保存至：{error_path}', file=sys.stderr)
            except OSError:
                pass
        if sys.stdin and sys.stdin.isatty():
            try:
                input('按回车关闭窗口…')
            except (EOFError, KeyboardInterrupt):
                pass
        raise SystemExit(1)
