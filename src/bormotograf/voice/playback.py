"""Отметки подсказок агента к записи звонка (#144).

Сыгранные ответы помощник дописывает в журнал (native/bormotograf/src/answer/marks.rs). По нему
`record` сохраняет, когда во время записи звучали подсказки: расшифровка записи выбрасывает их
из дорожки собеседников.
"""

import contextlib
import json
import time
from pathlib import Path

from ..core import models


def played_path():
    """Журнал сыгранных ответов: начало, конец и, если ответ звучал на другой машине, её имя."""
    return models.home() / "playing" / "log"


def _is_here(parts):
    """Ответ звучал на этой машине."""
    return len(parts) == 2 or parts[2] == "-"  # "-" - вид отметки 0.12.0-dev


def played_between(start, end):
    """[(начало, конец)] ответов say на этой машине, звучавших между start и end."""
    try:
        lines = played_path().read_text().splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        parts = line.split()
        try:
            p_start, p_end = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            continue
        if not _is_here(parts):
            continue
        if p_end > start and p_start < end:
            found.append((p_start, p_end))
    return found


SAID_KEEP_DAYS = 30  # отметки подсказок агента к записи: столько, сколько отпечатки голосов записи


def said_path(target):
    """Где лежат отметки подсказок агента к записи target: в каталоге bormotograf, а не рядом с ней."""
    import hashlib

    digest = hashlib.sha1(str(Path(target).resolve()).encode("utf-8")).hexdigest()[:16]
    return models.home() / "said" / f"{digest}.json"


def save_said(target, started, ended):
    """Когда во время записи звучали подсказки агента (say на этой машине): расшифровка записи
    выбросит их из дорожки собеседников - туда попадает всё, что играет на выходе (#144)."""
    intervals = played_between(started, ended)
    folder = said_path(target).parent
    if folder.is_dir():
        old = time.time() - SAID_KEEP_DAYS * 86400
        for file in folder.glob("*.json"):
            with contextlib.suppress(OSError):
                if file.stat().st_mtime < old:
                    file.unlink()
    if not intervals:  # прежние отметки того же пути (запись перезаписали) - не этой записи
        said_path(target).unlink(missing_ok=True)
        return
    folder.mkdir(parents=True, exist_ok=True)
    models.write_json(said_path(target), {"said": [[a - started, b - started] for a, b in intervals]})


def said_in(record_path):
    """[(начало, конец)] подсказок агента от начала записи или []."""
    try:
        data = json.loads(said_path(record_path).read_text(encoding="utf-8"))
        return [(float(a), float(b)) for a, b in data["said"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []
