"""User-supplied literal replacements. No executable regular expressions."""

import re
from collections.abc import Callable


def dictionary(rules: str) -> Callable[[str], str]:
    terms = {}
    for number, line in enumerate(rules.splitlines(), 1):
        if not line.strip():
            continue
        key, sep, replacement = line.partition("=>")
        if not sep or not key.strip() or max(len(key), len(replacement)) > 200:
            raise ValueError(
                f"Проверьте строку {number}. Формат «слово => замена», до 200 символов."
            )
        terms[key.strip().lower()] = replacement.strip()
    if not terms:
        return lambda text: text
    if len(terms) > 500:
        raise ValueError("Допустимо до 500 правил.")
    pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(terms, key=len, reverse=True))) + r")(?!\w)",
        re.IGNORECASE,
    )
    budget = 4 * 1024**2

    def change(match: re.Match[str]) -> str:
        nonlocal budget
        new = terms.get(match.group().lower(), match.group())
        budget -= max(0, len(new) - len(match.group()))
        if budget < 0:
            raise ValueError("Слишком большой объём замен.")
        return new

    def apply(text: str) -> str:
        return pattern.sub(change, text)

    return apply
