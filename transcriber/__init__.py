# Copyright (c) 2026 Nelionix
# SPDX-License-Identifier: AGPL-3.0-only

"""Локальная транскрибация русской речи в Markdown через CLI и веб-интерфейс."""

import contextlib
from importlib.metadata import version

__version__ = "0.0.0"
with contextlib.suppress(Exception):  # пакет может быть еще не установлен (запуск из исходников)
    __version__ = version("transcriber")

__all__ = ["__version__"]
