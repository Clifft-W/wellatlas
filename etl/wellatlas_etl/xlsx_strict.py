"""Streaming reader for "Strict Open XML" .xlsx files (purl.oclc.org namespaces), which openpyxl and
calamine can't open. South Dakota DANR publishes its production workbook this way."""
from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from typing import IO, Iterator


def _col(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():  # type: ignore[union-attr]
        n = n * 26 + ord(ch) - 64
    return n - 1


def _sheet_path(z: zipfile.ZipFile, name: str | None) -> str:
    """Worksheet file for a sheet name (default: the largest sheet, usually the data)."""
    sheets = [n for n in z.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
    if name is None:
        return max(sheets, key=lambda n: z.getinfo(n).file_size)
    wb = z.read("xl/workbook.xml").decode()
    rels = z.read("xl/_rels/workbook.xml.rels").decode()
    rid = re.search(rf'<sheet [^>]*name="{re.escape(name)}"[^>]*r:id="([^"]+)"', wb).group(1)  # type: ignore[union-attr]
    return "xl/" + re.search(rf'Id="{rid}"[^>]*Target="([^"]+)"', rels).group(1)  # type: ignore[union-attr]


def rows(fh: IO[bytes], sheet: str | None = None) -> Iterator[list[str | None]]:
    # ElementTree here only ever parses the publisher's spreadsheet XML; Python's expat refuses
    # entity-expansion attacks, and no DTDs or external entities are resolved.
    z = zipfile.ZipFile(fh)
    ss: list[str] = []
    if "xl/sharedStrings.xml" in z.namelist():
        for _, el in ET.iterparse(z.open("xl/sharedStrings.xml")):
            if el.tag.endswith("}si"):
                ss.append("".join(t.text or "" for t in el.iter() if t.tag.endswith("}t")))
                el.clear()
    cur: dict[int, str | None] = {}
    for _, el in ET.iterparse(z.open(_sheet_path(z, sheet))):
        t = el.tag.rsplit("}", 1)[-1]
        if t == "c":
            v = next((x.text for x in el if x.tag.endswith("}v")), None)
            if v is None:  # inline string
                v = "".join(x.text or "" for x in el.iter() if x.tag.endswith("}t")) or None
            elif el.get("t") == "s":
                v = ss[int(v)]
            cur[_col(el.get("r", "A1"))] = v
            el.clear()
        elif t == "row":
            if cur:
                yield [cur.get(i) for i in range(max(cur) + 1)]
            cur = {}
            el.clear()
