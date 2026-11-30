import json
import os
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path


def private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError(f"目录需要专属权限 0700：{path}")
    return path


def atomic_write(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as out:
        temporary = Path(out.name)
        try:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
            out.close()
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def read_private(path: Path, *, limit: int = -1) -> str:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) & 0o077:
            raise ValueError(f"文件需要专属权限 0600：{path.name}")
        return stream.read(limit)


def read_state(path: Path) -> dict:
    try:
        return json.loads(read_private(path))
    except FileNotFoundError:
        return {}


def backup_database(source: Path, destination: Path) -> None:
    if not source.is_file() or source.is_symlink():
        raise ValueError("数据库不存在或路径无效，请先初始化")
    private_dir(destination.parent)
    if destination.exists() or destination.is_symlink():
        raise ValueError("备份目标已存在")
    fd, name = tempfile.mkstemp(dir=destination.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as origin:
            with closing(sqlite3.connect(tmp)) as copy:
                origin.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ValueError("备份数据库校验失败")
        with tmp.open("rb") as stream:
            os.fsync(stream.fileno())
        os.link(tmp, destination)
        directory = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        tmp.unlink(missing_ok=True)
