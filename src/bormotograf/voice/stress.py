"""Ударения для Silero: RUAccent ставит плюс перед ударной гласной (#240).

Silero ставит ударения сам, но ошибается в омографах ("замок", "все") и в
частых словах ("второй"). RUAccent 2 (тир small) различает омографы по
смыслу фразы, а плюсы, уже стоящие в тексте, не трогает: подсказку
пользователя он не перебивает.
Piper плюс не понимает (speech.speakable), ему разметка не нужна.

Пакет ruaccent ставится вместе с torch для Silero помощником (silero.rs),
её модель - тоже. Нет пакета или модели - текст идёт в Silero
без разметки, как раньше.
"""

import threading

from ..core import helper

MODEL_S = 30  # спросить помощника, где модель
STRESS_TIER = "small"
# Омограф, в котором модель уверена меньше чем на STRESS_UNSURE, - самое частое чтение, а не догадка модели.
# Проверено на слух (12 фраз, Silero xenia): 0.7 исправило "хлопок - это ткань" (догадка 0.50),
# не задев верные "сорок сорок" (0.51) и "Стоит." (0.55); игру слов "мука - не мука" не спасает ничто.
STRESS_UNSURE = 0.7


class Accentor:
    """Расстановка ударений RUAccent; без пакета или модели - текст как есть."""

    def __init__(self):
        self._ruaccent = _load()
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


def _load():
    """RUAccent со скачанной моделью; None - пакета или модели нет."""
    try:
        from ruaccent import RUAccent
    except ImportError:
        return None
    root = model_dir()
    if root is None:
        return None
    return RUAccent().load(model=STRESS_TIER, workdir=root, conservative=STRESS_UNSURE)


def model_dir():
    """Каталог скачанной модели ударений (MIT, #240); None - её нет. Скачивает её помощник (silero.rs)."""
    found = helper.ask("model", "stress", "cached", timeout=MODEL_S)
    return found and found["folder"]
