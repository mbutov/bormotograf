"""Чтение текста: числа, даты, сокращения и латиница словами, как их произнесёт голос.

Правила - в помощнике (`bormotograf speakable`, native/bormotograf/src/text, #233),
здесь только его вызов.
"""

import subprocess
import sys

from ..system import native

TIMEOUT_S = 120  # 50 КБ текста помощник читает 2 секунды


def speakable(text, engine="piper"):
    """Текст, который движок engine (piper, silero) прочитает правильно; "" - произносить нечего.

    Знаки ударения - в понятном движку виде: Silero - плюс перед гласной, Piper - без них (#242).
    Сбой помощника не отменяет фразу: она читается как есть, причина - в stderr (#74).
    """
    helper = native.path()
    if helper is None:
        raise SystemExit(native.NO_HELPER)
    try:
        # суррогаты (битый ввод терминала) не кодируются и не читаются
        done = subprocess.run([str(helper), "speakable", "--engine", engine], input=text.encode("utf-8", "ignore"),
                              capture_output=True, timeout=TIMEOUT_S, check=False)
        reason = native.helper_error(done.stderr, done.returncode) if done.returncode else None
    except (OSError, subprocess.SubprocessError) as e:
        reason = str(e)
    if reason is None:
        return done.stdout.decode("utf-8")
    print(f"# чтение текста не удалось, он прозвучит как есть: {reason}", file=sys.stderr, flush=True)
    return text
