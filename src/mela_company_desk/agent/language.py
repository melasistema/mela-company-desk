"""Which language a text is written in, among those that ship."""

from __future__ import annotations

import re
from collections import Counter

from ..i18n import LANGUAGES

_WORD = re.compile(r"[^\W\d_]+")
# An Italian answer that quotes an English clause is Italian.
_QUOTED = re.compile(r'"[^"\n]*"|«[^»]*»|“[^”]*”|^>.*$', re.M)
_IN = Counter(word for language in LANGUAGES.values() for word in set(language.common_words))
_OWN = {code: {word for word in language.common_words if _IN[word] == 1}
        for code, language in LANGUAGES.items()}


def detect(text: str) -> str | None:
    """None: too short to tell, a mixture, or a language that does not ship."""
    # IT, EUR and VAT are codes, and "IT" is not the English "it".
    words = [word.lower() for word in _WORD.findall(_QUOTED.sub(" ", text))
             if len(word) == 1 or not word.isupper()]
    found = sorted(((sum(word in own for word in words), code) for code, own in _OWN.items()),
                   reverse=True)
    best, code = found[0]
    second = found[1][0] if len(found) > 1 else 0
    # One word is enough in a question of a few; "con" alone may as well be Spanish.
    enough = best >= 2 or (best == 1 and len(words) <= 4)
    return code if enough and best > 2 * second else None
