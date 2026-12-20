"""One way to compare names typed by people with names stored in DMS.

"IAH-TOS", "iah tos", "IAH_TOS", "IAH.TOS", "ＩＡＨ－ＴＯＳ", "「IAH-TOS」", "IAH-TOS。" all mean the same fleet: the key drops
case, width, spaces, dashes / dots / underscores and quotes, brackets and sentence punctuation."""
from __future__ import annotations

import re
import unicodedata

_DROP = re.compile(r"[#\s\-_.\u00b7\u2010-\u2015\u2212\uff0d'\"`\u2018\u2019\u201c\u201d\u300c-\u300f\u3010\u3011()\[\]{}<>\u300a\u300b"
                   r"\uff08\uff09\u3002\uff01!\uff1f?\uff0c,\u3001\uff1b;\uff1a:]+")


def norm_key(s: str) -> str:
    return _DROP.sub("", unicodedata.normalize("NFKC", s or "")).casefold()
