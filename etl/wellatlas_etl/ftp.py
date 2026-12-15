"""Anonymous, read-only FTP for state agencies that publish only over FTP (Michigan EGLE, New Mexico OCD).

`python -m wellatlas_etl.ftp ls ftp://host/dir [depth]` lists a directory tree (names, sizes, dates) so the
registry can name exact files; `fetch(url)` downloads one file into memory. Nothing is ever uploaded.
"""
from __future__ import annotations

import ftplib
import io
import sys
from urllib.parse import unquote, urlparse

TIMEOUT = 120


def _connect(host: str) -> ftplib.FTP:
    f = ftplib.FTP(host, timeout=TIMEOUT)
    f.login()  # anonymous, as both agencies document
    f.set_pasv(True)
    return f


def listing(url: str, depth: int = 2) -> list[tuple[str, str, str]]:
    """(path, size or '<dir>', modified) for everything under url, depth levels down."""
    u = urlparse(url)
    f = _connect(u.hostname or "")
    out: list[tuple[str, str, str]] = []

    def walk(path: str, d: int) -> None:
        try:
            entries = list(f.mlsd(path, facts=["type", "size", "modify"]))
        except ftplib.error_perm:  # server without MLSD (e.g. IIS): parse a plain LIST
            lines: list[str] = []
            f.cwd(path)
            f.retrlines("LIST", lines.append)
            for ln in lines:
                parts = ln.split(None, 3)  # IIS/DOS style: date time <DIR>|size name
                if len(parts) == 4 and (parts[2] == "<DIR>" or parts[2].isdigit()):
                    name, is_dir, size, mod = parts[3], parts[2] == "<DIR>", parts[2], f"{parts[0]} {parts[1]}"
                else:  # unix style
                    bits = ln.split(None, 8)
                    if len(bits) < 9:
                        continue
                    name, is_dir, size, mod = bits[8], ln.startswith("d"), bits[4], " ".join(bits[5:8])
                p = f"{path.rstrip('/')}/{name}"
                out.append((p, "<dir>" if is_dir else size, mod))
                if is_dir and d > 0:
                    walk(p, d - 1)
            return
        for name, facts in entries:
            if name in (".", ".."):
                continue
            p = f"{path.rstrip('/')}/{name}"
            if facts.get("type") == "dir":
                out.append((p, "<dir>", facts.get("modify", "")))
                if d > 0:
                    walk(p, d - 1)
            else:
                out.append((p, facts.get("size", "?"), facts.get("modify", "")))

    walk(unquote(u.path) or "/", depth)
    f.quit()
    return out


def fetch(url: str, max_bytes: int = 2_000_000_000) -> bytes:
    u = urlparse(url)
    f = _connect(u.hostname or "")
    buf = io.BytesIO()

    def put(chunk: bytes) -> None:
        if buf.tell() + len(chunk) > max_bytes:
            raise ValueError(f"{url} is larger than {max_bytes} bytes")
        buf.write(chunk)

    f.retrbinary(f"RETR {unquote(u.path)}", put)
    f.quit()
    return buf.getvalue()


def mdtm(url: str) -> str:
    """Server's modification time for one file (used to skip unchanged downloads)."""
    u = urlparse(url)
    f = _connect(u.hostname or "")
    try:
        return f.voidcmd(f"MDTM {unquote(u.path)}").split()[-1]
    finally:
        f.quit()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "ls":
        for p, size, mod in listing(sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 2):
            print(f"{mod:14} {size:>12}  {p}")
    elif len(sys.argv) >= 3 and sys.argv[1] == "head":  # zip: member list + first lines of each member
        import zipfile
        z = zipfile.ZipFile(io.BytesIO(fetch(sys.argv[2])))
        for zi in z.infolist()[:20]:
            print(f"== {zi.filename} {zi.file_size} bytes")
            with z.open(zi) as fh:
                for _ in range(int(sys.argv[3]) if len(sys.argv) > 3 else 8):
                    line = fh.readline()
                    if not line:
                        break
                    print(line[:600].decode("utf-8", "replace").rstrip())
    elif len(sys.argv) >= 3 and sys.argv[1] == "cat":  # small text files only (READMEs, notices)
        print(fetch(sys.argv[2], max_bytes=200_000).decode("utf-8", "replace"))
    else:
        print("usage: python -m wellatlas_etl.ftp ls ftp://host/dir [depth]")
