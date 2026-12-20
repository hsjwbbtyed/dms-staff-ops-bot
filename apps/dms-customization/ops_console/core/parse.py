"""输入解析：运单号可以用换行、空格、制表符（从 Excel 粘贴）、中英文逗号、顿号、分号隔开，去重并保持先后顺序。"""
import re
from typing import Iterable, List

_SEP = re.compile(r"[\s,，、;；]+")


def parse_waybills(text: str | None) -> List[str]:
    seen: dict = {}
    for t in _SEP.split(text or ""):
        t = t.strip()
        if t:
            seen.setdefault(t, None)
    return list(seen)


def chunks(items: List[str], n: int) -> Iterable[List[str]]:
    for i in range(0, len(items), n):
        yield items[i:i + n]
