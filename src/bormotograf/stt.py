"""Распознавание русской речи: GigaAM v4 через sherpa-onnx.

Recognizer распознаёт одну фразу (float32, 16 кГц, моно) за доли секунды.
Segmenter режет живой поток на фразы по паузам. Для файлов - split(): нарезка
детектором речи Silero.
"""

import os
import re
import time

import numpy as np

from . import models

RATE = 16000
FRAME = 480  # 30 мс


def stop_on_term():
    """SIGTERM - как Ctrl+C: дописать хвост и закрыть устройства."""
    import signal

    def handler(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, handler)


def threads():
    return int(os.environ.get("BORMO_THREADS", "4"))


def _vad(max_speech=20.0):
    import sherpa_onnx

    config = sherpa_onnx.VadModelConfig()
    config.silero_vad.model = str(models.vad())
    config.silero_vad.threshold = 0.5
    config.silero_vad.min_silence_duration = 0.1
    config.silero_vad.min_speech_duration = 0.05
    config.silero_vad.max_speech_duration = max_speech
    config.sample_rate = RATE
    return sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=600), config.silero_vad.window_size


# Английские междометия, которые GigaAM (модель ru-en) пишет на кашле, вздохах
# и коротких "угу" слушателей: на созвонах это до 15% фраз. Фраза только из них
# (и частых английских слов, см. COMMON_EN) отбрасывается.
FILLERS = {"mm", "mhm", "hmm", "mm-hmm", "uh-huh", "uh", "um", "ah", "oh", "ohh", "huh",
           "okay", "ok", "yeah", "yep", "yup", "hm", "mmm", "you"}


# Частые английские слова: из них GigaAM складывает выдуманные фразы на
# коротких неразборчивых русских репликах ("Thank you", "Let me show",
# "Which is"). Термины (Kafka, review, ready, QA) сюда не входят.
COMMON_EN = set("""
a an the and or but if so as at by for from in into of off on onto out over to up with without
i me my mine we us our you your he him his she her it its they them their this that these those
is am are was were be been being do does did done have has had will would shall should can could
may might must not no yes yep yeah oh ok okay well just only also too very really more most much
many some any all each every both few other another such what which who whom whose when where why
how here there now then than again ever never always still yet even back away let lets make made
take took give gave get got go going went come came see saw look show tell told say said know
knew think thought want need like love please thank thanks sorry hello hi hey bye good great nice
right sure fine one two three first last new old big little long little day time way man men
people thing things something nothing everything fee bush deal whole wait hold mean means
i'm it's don't that's gonna gon wanna gotta
""".split())


def is_filler(text):
    """Фраза без русских слов и цифр только из междометий и частых английских слов - шум."""
    if re.search(r"[а-яёА-ЯЁ0-9]", text):
        return False
    words = re.findall(r"[a-z]+(?:['-][a-z]+)*", text.lower())
    return bool(words) and all(w in FILLERS or w in COMMON_EN for w in words)


class Recognizer:
    def __init__(self, num_threads=None, model=None):
        import sherpa_onnx

        path = models.gigaam(model)
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(path / "encoder.int8.onnx"),
            decoder=str(path / "decoder.onnx"),
            joiner=str(path / "joiner.onnx"),
            tokens=str(path / "tokens.txt"),
            num_threads=num_threads or threads(),
            model_type="nemo_transducer",
        )
        self._vad, self._window = _vad()

    def _speech_windows(self, audio):
        self._vad.reset()
        count = 0
        for start in range(0, len(audio) - self._window, self._window):
            self._vad.accept_waveform(audio[start:start + self._window])
            count += self._vad.is_speech_detected()
        self._vad.reset()
        return count

    def __call__(self, audio):
        stream = self._recognizer.create_stream()
        stream.accept_waveform(RATE, audio)
        self._recognizer.decode_stream(stream)
        result = stream.result
        text = result.text.strip()
        # На кашле и стуке клавиш GigaAM "слышит" "Okay." и т.п. Отбрасываем,
        # только когда и Silero не слышит речи, и модель не уверена: у речи
        # от 13 окон и уверенность от -0.43, у шума 0 окон и ниже -0.98.
        if text and self._speech_windows(audio) < 3 and np.mean(result.ys_log_probs) < -0.7:
            return ""
        return "" if is_filler(text) else text


def split(audio):
    """Нарезка записи на фразы детектором речи: [(начало, с; звук)]."""
    vad, window = _vad()
    segments = []

    def drain():
        while not vad.empty():
            segment = vad.front
            segments.append((segment.start / RATE, np.array(segment.samples, dtype=np.float32)))
            vad.pop()

    for start in range(0, len(audio), window):
        chunk = audio[start:start + window]
        if len(chunk) < window:
            chunk = np.pad(chunk, (0, window - len(chunk)))
        vad.accept_waveform(chunk)
        drain()
    vad.flush()
    drain()
    return segments


def level_db(frame):
    power = float(np.mean(frame * frame))
    return 10 * np.log10(power) if power > 0 else -100.0


class Segmenter:
    """Режет поток кадров по 30 мс на фразы по паузам.

    Порог речи подстраивается под шум: 20-й перцентиль уровня за 9 с плюс
    12 дБ; если громкие кадры (95-й перцентиль) выше шума меньше чем на 24 дБ -
    посередине между ними, но не меньше 3 дБ над шумом: собеседник из машины
    всего на 6-8 дБ громче шума салона, а выход Windows с выравниванием
    громкости поднимает тихие места ещё ближе к речи.

    Фраза кончается после 0.6 с тишины; длиннее 8 с - режется в самом тихом
    месте последних 40%. Детектор речи здесь не годится: на живом потоке
    он терял короткие "Да.", "Угу.".

    typing - рядом стучат по клавиатуре: внутри фразы речью считаются только
    CLICK_RUN кадров выше порога подряд, щелчок (один кадр) фразу не
    продлевает. Конец фразы с клавиатурой - на 0.25 с позже конца речи, а не на 1 с,
    но на чистой речи фразы режутся чаще: ошибок распознавания 12.7% вместо
    8.6%, поэтому только по просьбе.
    """

    PRE_ROLL = 10  # 0.3 с до начала речи, чтобы не съесть первый слог
    END_SILENCE = 20
    MAX_FRAMES = 8 * RATE // FRAME
    MIN_SPEECH = 6  # меньше 0.18 с речи - щелчок
    NOISE_WINDOW = 300
    MARGIN_DB = 12.0  # порог речи над шумом
    MIN_MARGIN_DB = 3.0  # на ровном шуме - не меньше этого
    CLICK_RUN = 2  # typing: столько кадров речи подряд продлевают фразу

    def __init__(self, on_phrase, clock=time.time, typing=False, on_speech=None):
        self.on_phrase = on_phrase  # (время начала, звук)
        # on_speech(True) - началась речь (возможная фраза), on_speech(False) - фраза кончилась:
        # listen не отвечает агенту, пока пользователь говорит, хотя строки ещё нет
        self.on_speech = on_speech or (lambda active: None)
        self.clock = clock  # время конца последнего кадра: живой поток - часы, журнал - его отметки
        self.typing = typing
        self.frames, self.levels, self.history = [], [], []
        self.started = None
        self.speech = self.silence = self.run = 0

    def threshold(self):
        if len(self.history) < 30:
            return -50.0
        levels = sorted(self.history)
        floor, peak = levels[len(levels) // 5], levels[len(levels) * 19 // 20]
        # речь на ровном шуме (собеседник из машины) не поднимается на 12 дБ над ним:
        # порог - посередине между шумом и громкими кадрами, но не ниже шума + MIN_MARGIN_DB
        margin = min(self.MARGIN_DB, max(self.MIN_MARGIN_DB, (peak - floor) / 2))
        return max(floor + margin, -50.0)

    def push(self, frame):
        db = level_db(frame)
        self.history.append(db)
        if len(self.history) > self.NOISE_WINDOW:
            del self.history[0]
        is_speech = db > self.threshold()
        self.run = self.run + 1 if is_speech else 0
        self.frames.append(frame)
        self.levels.append(db)

        if self.started is None:
            if is_speech:
                self.started = self.clock() - len(self.frames) * FRAME / RATE
                self.speech, self.silence = 1, 0
                self.on_speech(True)
            elif len(self.frames) > self.PRE_ROLL:
                del self.frames[0], self.levels[0]
            return

        if is_speech and (not self.typing or self.run >= self.CLICK_RUN):
            self.speech += 1
            self.silence = 0
        else:
            self.silence += 1
        if self.silence >= self.END_SILENCE:
            self.flush()
        elif len(self.frames) >= self.MAX_FRAMES:
            tail = len(self.frames) * 2 // 5
            quiet = min(range(len(self.frames) - tail, len(self.frames)), key=self.levels.__getitem__)
            self.flush(quiet + 1)

    def flush(self, cut=None):
        if self.started is None:
            return
        cut = len(self.frames) if cut is None else cut
        head, rest, rest_levels = self.frames[:cut], self.frames[cut:], self.levels[cut:]
        if self.speech >= self.MIN_SPEECH:
            self.on_phrase(self.started, np.concatenate(head))
        if rest and max(rest_levels) > self.threshold():
            self.started = self.clock() - len(rest) * FRAME / RATE
            self.frames, self.levels = rest, rest_levels
            self.speech = sum(1 for db in rest_levels if db > self.threshold())
            self.silence = 0
        else:
            self.started = None
            self.on_speech(False)
            self.frames, self.levels = rest[-self.PRE_ROLL:], rest_levels[-self.PRE_ROLL:]
            self.speech = self.silence = 0
