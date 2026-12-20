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


# Bounded patterns for common Russian written forms. Review is still required.
_PATTERNS = [
    (r"(?<![\w.+-])[\w.+-]{1,64}@[\w.-]{1,190}\.[a-zа-я]{2,24}\b", "ПОЧТА"),
    (r"\b(?:инн|бик|снилс|кпп|огрн|р/с|к/с|сч[её]т)\s*[:№]?\s*\d(?:[ -]?\d){8,19}\b", "РЕКВИЗИТЫ"),
    (r"(?<!\d)\d(?:[ -]?\d){19}(?!\d)", "СЧЁТ"),
    (r"(?<!\d)\d(?:[ -]?\d){15,18}(?!\d)", "КАРТА"),
    (r"(?<!\d)(?:\+?7|8)[ -]?\(?\d{3}\)?[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\d)", "ТЕЛЕФОН"),
    (r"(?<!\d)\d{2}[ -]?\d{2}\s*(?:№|номер)?\s*\d{6}(?!\d)", "ДОКУМЕНТ"),
    (
        r"\b(?:(?:г\.|город)\s*[а-яё-]{2,35}[, ]{1,3})?"
        r"(?:ул\.|улиц[аеуы]|проспект|пр-т|пер\.|переулок|шоссе|бульвар)\s+"
        r"[а-яё0-9 -]{1,55}?(?:,\s*|\s+)(?:д\.?|дом)?\s*\d{1,5}[а-я]?"
        r"(?:[ ,]{1,3}(?:кв\.?|квартира|корпус|корп\.?)\s*\d{1,5}){0,2}\b",
        "АДРЕС",
    ),
    (
        r"\b[а-яё-]{2,40}\s+[а-яё-]{2,40}\s+[а-яё-]{2,35}(?:ович|евич|овна|евна|ична|инична)\b",
        "ФИО",
    ),
    (r"\b[а-яё-]{2,35}(?:ов|ев|ин|ова|ева|ина|ский|ская)\s+[а-яё]\.\s*[а-яё]\.", "ФИО"),
]
_MASKS = [(re.compile(pattern, re.IGNORECASE), "[" + name + "]") for pattern, name in _PATTERNS]
_NAMES = re.compile(r"\b[А-ЯЁ][а-яё-]{1,39} [А-ЯЁ][а-яё-]{1,39}(?: [А-ЯЁ][а-яё-]{1,39})?\b")


def mask(text: str) -> str:
    for pattern, label in _MASKS:
        text = pattern.sub(label, text)
    return _NAMES.sub("[ИМЯ]", text)
