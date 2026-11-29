"""Verified, resumable native artifact downloads."""
import hashlib
from pathlib import Path
import os
import re
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
from http.client import IncompleteRead
from management_common.installation_progress import report


MAX_DOWNLOAD = 256 * 1024 * 1024


DISPLAY_NAMES = {'postgres': 'PostgreSQL 数据库', 'nats': 'NATS 消息服务', 'node': 'Node.js 运行环境', 'git': 'Git 版本管理'}


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def download(entry, destination, *, attempts=3, offline=False):
    """Resume owned archive caches; publish only a complete pinned artifact."""
    destination = Path(destination)
    if os.path.normcase(str(destination.absolute())) != os.path.normcase(str(destination.resolve())):
        raise ValueError('Native dependency cache path is redirected')
    partial = destination.with_name(destination.name + '.part')
    name = DISPLAY_NAMES.get(entry['name'], entry['name']) + ' ' + entry['version']
    for path in (destination, partial):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError('Native dependency cache is not a regular file')
        if path.exists() and path.stat().st_size > MAX_DOWNLOAD:
            raise ValueError('Native dependency download exceeds size limit')
    if destination.exists():
        if checksum(destination) != entry['sha256']:
            raise ValueError('Native dependency cache checksum mismatch: ' + name)
        report('使用安装包或缓存中的 ' + name)
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    if partial.exists() and checksum(partial) == entry['sha256']:
        partial.replace(destination)
        return destination
    if offline:
        raise RuntimeError('安装包缺少内置依赖 ' + name + '，请重新获取完整安装包。')
    for attempt in range(1, attempts + 1):
        size = partial.stat().st_size if partial.exists() else 0
        report(f'正在准备 {name}，已下载 {size / 1048576:.1f} MB（尝试 {attempt}/{attempts}）')
        headers = {'Accept-Encoding': 'identity'}
        if size:
            headers['Range'] = f'bytes={size}-'
        try:
            with urlopen(Request(entry['url'], headers=headers), timeout=30) as response:
                if not response.geturl().startswith('https://'):
                    raise ValueError('Native dependency download redirected outside HTTPS')
                status = response.status
                total = None
                if status == 206:
                    match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+|\*)',
                                         response.headers.get('Content-Range', ''))
                    if not match or int(match[1]) != size or int(match[2]) < size:
                        raise ValueError('Invalid native dependency resume response')
                    total = int(match[3]) if match[3] != '*' else None
                elif status == 200:
                    size = 0  # A server without Range support sent the whole file.
                    length = response.headers.get('Content-Length')
                    total = int(length) if length is not None else None
                else:
                    raise OSError(f'Unexpected HTTP status {status}')
                if total is not None and (total < size or total > MAX_DOWNLOAD):
                    raise ValueError('Native dependency download exceeds size limit')
                # read1 yields received bytes promptly; read(n) can wait for the
                # entire block and discard useful progress on a socket timeout.
                read = getattr(response, 'read1', response.read)
                last_report = 0
                with partial.open('ab' if size else 'wb') as stream:
                    while block := read(64 * 1024):
                        size += len(block)
                        if size > MAX_DOWNLOAD:
                            raise ValueError('Native dependency download exceeds size limit')
                        stream.write(block)
                        if time.monotonic() - last_report >= 1:
                            extent = f' / {total / 1048576:.1f} MB' if total else ' MB'
                            report(f'正在下载 {name}：{size / 1048576:.1f}{extent}')
                            last_report = time.monotonic()
                if total is not None and size != total:
                    raise OSError('Native dependency download ended before the declared length')
            if checksum(partial) != entry['sha256']:
                partial.unlink()
                raise ValueError('Native dependency checksum mismatch: ' + name)
            partial.replace(destination)
            return destination
        except (OSError, URLError, IncompleteRead) as exc:
            if attempt == attempts:
                saved = partial.stat().st_size if partial.exists() else 0
                raise RuntimeError(
                    f'{name} 下载未完成（{type(exc).__name__}），已保留 {saved / 1048576:.1f} MB。'
                    '请检查网络后点击重试，将继续使用已下载内容。') from exc
            report(f'{name} 连接中断，正在续传（尝试 {attempt + 1}/{attempts}）')
            time.sleep(attempt)
