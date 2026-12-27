"""Ударения для Silero: RUAccent ставит плюс перед ударной гласной (#240).

Silero ставит ударения сам, но ошибается в омографах ("замок", "все") и в
частых словах ("второй"). RUAccent 2 (тир small) различает омографы по
смыслу фразы, а плюсы, уже стоящие в тексте, не трогает: подсказку
пользователя он не перебивает.
Piper плюс не понимает (speech.without_stress), ему разметка не нужна.

Пакет ruaccent ставится вместе с torch для Silero (uvtool.ensure_silero),
модель - models.stress(). Нет пакета или модели - текст идёт в Silero
без разметки, как раньше.
"""

import sys
import threading

from ..core import models

STRESS_TIER = "small"
# Омограф, в котором модель уверена меньше чем на STRESS_UNSURE, - самое частое чтение, а не догадка модели.
# Проверено на слух (12 фраз, Silero xenia): 0.7 исправило "хлопок - это ткань" (догадка 0.50),
# не задев верные "сорок сорок" (0.51) и "Стоит." (0.55); игру слов "мука - не мука" не спасает ничто.
STRESS_UNSURE = 0.7


class Accentor:
    """Расстановка ударений RUAccent; без пакета или модели - текст как есть."""

    def __init__(self, download=True):
        self._ruaccent = _load(download)
        self._lock = threading.Lock()

    @property
    def ready(self):
        """Ударения расставляются: пакет и модель на месте."""
        return self._ruaccent is not None

    def __call__(self, text):
        """Текст с плюсом перед ударной гласной каждого русского слова и с восстановленной "ё"."""
        if self._ruaccent is None or not text.strip():
            return text
        with self._lock:
            return self._ruaccent.process_all(text)


def _load(download):
    """RUAccent с моделью из каталога bormotograf; None - пакета или модели нет."""
    try:
        from ruaccent import RUAccent
    except ImportError:
        return None
    root = models.stress(download)
    if root is None:
        if download:
            print("# модели ударений нет, Silero ставит ударения сам", file=sys.stderr, flush=True)
        return None
    return RUAccent().load(model=STRESS_TIER, workdir=str(root), conservative=STRESS_UNSURE)
