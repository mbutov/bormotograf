"""Проверка звука вместе с пользователем: `bormo check` (#169).

Агент запускает её при первом подключении bormo (или по просьбе "проверь
звук"), предупредив пользователя: сейчас прозвучит фраза, ответьте на неё.

1. Микрофон и выход - какие возьмёт bormo (--mic, --speaker, BORMO_MIC,
   BORMO_SPEAKER, запомненные `bormo devices --mic/--speaker`, по умолчанию).
2. Секунда тишины: уровень шума микрофона; ровные нули - микрофон выключен
   или нет разрешения (macOS).
3. Фраза через динамики, микрофон пишет и её: слышен ли в нём ответ агента
   (эхо, без наушников) - по распознанным словам фразы и по тому, повторяет ли
   громкость в микрофоне громкость фразы.
4. До LISTEN_S секунд - ответ пользователя: распознанный текст и уровень речи.
5. Итог и советы: другой микрофон, громкость, наушники, --interrupt, --mute-mic.

Вывод построчно, без вопросов: его читает агент и пересказывает.
Фоновый процесс не нужен: устройства открывает сама команда, как `chat`
без него, распознаёт - своя модель или фоновый процесс.
"""

import re
import sys
import threading
import time

import numpy as np

from ..system import audio
from ..voice import stt

PHRASE = "Проверка звука. Если вы меня слышите, скажите: раз, два, три."
EXPECTED = ("раз", "два", "три")
NOISE_S = 1.0  # тишина перед фразой: уровень шума
TAIL_S = 0.5  # после фразы: отражения в комнате
LISTEN_S = 8.0  # столько ждать ответа пользователя
ECHO_WORDS = 2  # столько слов фразы, распознанных в микрофоне, - эхо
ECHO_RISE_DB = 10.0  # громкость в микрофоне на столько выше шума и повторяет фразу - эхо
ECHO_CORRELATION = 0.5
QUIET_DB = -45.0  # речь тише - советовать громкость входа
LOUD_DB = -6.0  # громче - перегруз


def _words(text):
    return re.findall(r"[а-яё]+", (text or "").lower())


def envelope(samples):
    """Громкость по кадрам stt.FRAME, дБ."""
    n = len(samples) // stt.FRAME
    if not n:
        return np.zeros(0)
    frames = np.asarray(samples[:n * stt.FRAME], dtype=np.float32).reshape(n, stt.FRAME)
    return 10 * np.log10(np.mean(frames ** 2, axis=1) + 1e-12)


def correlation(played, heard, max_lag=20):
    """Насколько громкость в микрофоне повторяет громкость фразы (0..1) с задержкой до max_lag кадров."""
    best = 0.0
    for lag in range(max_lag + 1):
        a, b = played[:len(heard) - lag], heard[lag:lag + len(played)]
        n = min(len(a), len(b))
        if n < 10:
            break
        a, b = a[:n], b[:n]
        if a.std() < 1e-6 or b.std() < 1e-6:
            continue
        best = max(best, float(np.corrcoef(a, b)[0, 1]))
    return best


class Recorder:
    """Микрофон в отдельном потоке: все кадры с отметкой времени их конца."""

    def __init__(self, device):
        self.device = device
        self.frames = []  # (время конца кадра, кадр)
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        try:
            for frame in audio.frames(self.device, self.stop):
                self.frames.append((time.time(), frame))
        except (Exception, SystemExit) as e:  # noqa: BLE001 - устройство: сказать в итоге, а не упасть молча
            self.error = audio.failure(e)

    def between(self, start, end):
        chunk = [f for t, f in list(self.frames) if start < t <= end]
        return np.concatenate(chunk) if chunk else np.zeros(0, dtype=np.float32)

    def close(self):
        self.stop.set()
        self.thread.join(5)


def _reply(samples, recognize):
    """Первая фраза пользователя в samples: (текст, уровень речи дБ) или (None, None)."""
    found = []
    seg = stt.Segmenter(lambda started, chunk: found.append(chunk), clock=lambda: 0.0, gain=True)
    for i in range(0, len(samples) - stt.FRAME + 1, stt.FRAME):
        seg.push(samples[i:i + stt.FRAME])
        if found:
            break
    seg.flush()
    if not found:
        return None, None
    phrase = found[0]
    level = stt.loud_db([stt.level_db(phrase[i:i + stt.FRAME]) for i in range(0, len(phrase) - stt.FRAME + 1,
                                                                            stt.FRAME)])
    return (recognize(stt.normalize(phrase)) or "").strip(), level


def advice(result):
    """Советы по итогам проверки: список строк."""
    tips = []
    if result.get("zeros"):
        tips.append("микрофон отдаёт тишину: он выключен в системе"
                    + (" или у приложения Бормотограф нет разрешения на микрофон" if sys.platform == "darwin" else "")
                    + "; другой микрофон - bormo devices, затем bormo check --mic ЧАСТЬ_ИМЕНИ")
    elif not result.get("reply"):
        tips.append(f"ответа не слышно за {LISTEN_S:.0f} с: проверьте, что говорили в этот микрофон и он не "
                    "выключен; другой микрофон - bormo devices, затем bormo check --mic ЧАСТЬ_ИМЕНИ")
    else:
        level = result.get("level")
        if level is not None and level < QUIET_DB:
            tips.append("вас слышно тихо: поднимите громкость микрофона в системе или включите "
                        "--mic-gain system (bormo подстроит её сам)")
        if level is not None and level > LOUD_DB:
            tips.append("микрофон перегружен: уменьшите его громкость в системе")
    if result.get("echo"):
        tips.append("микрофон слышит динамики (без наушников): в разговоре голосом агента можно перебивать - "
                    "bormo chat --interrupt, подсказки на звонке - в наушники или say --mute-mic, "
                    "иначе их услышат собеседники")
    if not tips:
        tips.append("звук в порядке: можно начинать")
    tips.append("запомнить другие устройства - bormo devices --mic ЧАСТЬ_ИМЕНИ --speaker ЧАСТЬ_ИМЕНИ")
    return tips


def run(mic=None, speaker=None, listen_s=LISTEN_S, phrase=PHRASE):
    """bormo check: построчный отчёт о звуке."""
    from ..voice import tts

    out = audio.speaker(speaker)
    device = audio.microphone(mic)
    print(f"микрофон: {device.name}", flush=True)
    print(f"выход: {out.name}", flush=True)
    recognize = stt.recognizer()
    synth = tts.engine("piper", None)
    samples = synth(phrase, 1.0)
    rec = Recorder(device).start()
    result = {}
    try:
        time.sleep(NOISE_S)
        before = rec.between(0, time.time())
        noise = stt.level_db(before) if len(before) else -100.0
        silent = bool(len(before)) and float(np.abs(before).max()) == 0.0
        print("шум микрофона: ровные нули" if silent else f"шум микрофона: {noise:.0f} дБ", flush=True)
        print(f"говорю: {phrase}", flush=True)
        started = time.time()
        audio.play(samples, synth.rate, speaker)
        ended = time.time() + TAIL_S
        time.sleep(TAIL_S)
        heard = rec.between(started, ended)
        print("жду ответа...", flush=True)
        time.sleep(listen_s)
        answer = rec.between(ended, time.time())
    finally:
        rec.close()
    if rec.error:
        raise SystemExit(f"микрофон {device.name}: {rec.error}")
    # ровные нули до фразы бывают и у живого входа (монитор молчащего выхода): выключен - если нули везде
    result["zeros"] = silent and not np.any(heard) and not np.any(answer)

    played = envelope(np.interp(np.arange(0, len(samples), synth.rate / stt.RATE), np.arange(len(samples)),
                                samples) if synth.rate != stt.RATE else samples)
    echo_text = recognize(stt.normalize(heard)) if len(heard) >= stt.RATE // 2 else ""
    # слова ответа ("раз, два, три") есть и во фразе: пользователь мог начать отвечать до её конца
    echo_words = len(set(_words(echo_text)) & (set(_words(phrase)) - set(EXPECTED)))
    rise = (stt.loud_db(list(envelope(heard))) - noise) if len(heard) and not silent else 0.0
    corr = correlation(played, envelope(heard))
    result["echo"] = echo_words >= ECHO_WORDS or (rise >= ECHO_RISE_DB and corr >= ECHO_CORRELATION)
    detail = f"распознано \"{echo_text}\"" if echo_words >= ECHO_WORDS else f"громкость +{rise:.0f} дБ"
    print(f"эхо: {'микрофон слышит динамики (' + detail + ')' if result['echo'] else 'нет'}", flush=True)

    text, level = _reply(answer, recognize)
    result["reply"], result["level"] = text, level
    if text:
        matched = sum(word in _words(text) for word in EXPECTED)
        note = ", фразу услышали" if matched >= 2 else ""
        print(f"ответ: \"{text}\", уровень речи {level:.0f} дБ{note}", flush=True)
    else:
        print("ответ: не слышно", flush=True)
    for tip in advice(result):
        print(f"совет: {tip}", flush=True)
    return 0
