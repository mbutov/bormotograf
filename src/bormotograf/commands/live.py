"""Расшифровка звонка в реальном времени: `bormo live`.

Пишет раздельно микрофон (вы) и звук выхода (собеседник: Zoom, Meet,
Teams - любой), режет на фразы и печатает строки "[ЧЧ:ММ:СС кто] текст".
Звук не сохраняется. Предупреждайте собеседников, что разговор
расшифровывается.
"""

import contextlib
import os
import queue
import sys
import threading

from ..system import audio, procs
from ..voice import stt
from .talk import Transcript


def live(mic=None, speaker=None, me="я", them="собеседник", out=None, host=None, mic_flags=()):
    """mic_flags - "raw" (микрофон Windows без обработки драйвера), "typing" (стук клавиш не продлевает фразу),
    "nogain" (без усиления тихого микрофона), "sysgain" (и подстраивать громкость входа в системе)."""
    from ..client import server

    labels = {"mic": me, "out": them}
    stream = server.follow(sources=["out", "mic"], mic=mic, speaker=speaker, ssh=host,
                           asr=os.environ.get("BORMO_ASR"), mic_flags=list(mic_flags))
    if stream:  # фоновый процесс: одна модель на всех, эхо собеседника в микрофоне отсеяно
        _print_events(*stream, labels, out)
        return
    if host:
        raise SystemExit("--ssh у live работает только через фоновый процесс (bormo serve)")
    _live_here(mic, speaker, labels, out, mic_flags)


def _print_events(names, events, labels, out):
    """Фразы от фонового процесса - до Ctrl+C; ошибка источника - SystemExit."""
    for kind in ("out", "mic"):
        print(f"# {labels[kind]}: {names.get(kind, kind)}", file=sys.stderr, flush=True)
    procs.stop_on_term()
    with Transcript(out) as transcript, contextlib.suppress(KeyboardInterrupt):
        for event in events:
            if "error" in event:
                raise SystemExit(event["error"])
            transcript.add(event["t"], event["text"], labels[event["who"]])


def _live_here(mic, speaker, labels, out, mic_flags):
    """Без фонового процесса: выход и микрофон слушает и распознаёт этот процесс."""
    recognize = stt.local_recognizer()
    phrases = queue.Queue()
    stop = threading.Event()
    procs.stop_on_term()
    sources, workers = [], []
    for label, device, mine in ((labels["out"], audio.loopback(speaker), False),
                                (labels["mic"], audio.microphone(mic), True)):
        print(f"# {label}: {device.name}", file=sys.stderr, flush=True)
        sources.append(_Source(label, device, mine, mic, mic_flags))
        workers.append(threading.Thread(target=sources[-1].capture, args=(phrases, stop)))
        workers[-1].start()
    try:
        with Transcript(out) as transcript, contextlib.suppress(KeyboardInterrupt):
            while not stop.is_set():
                try:
                    started, label, samples = phrases.get(timeout=0.5)
                except queue.Empty:
                    continue
                text = recognize(samples)
                if text:
                    transcript.add(started, text, label)
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=5)
    for source in sources:
        if source.error:
            raise SystemExit(f"{source.device.name}: {source.error}")


class _Source:
    """Выход собеседника или микрофон: фразы - в очередь (начало, кто, звук)."""

    def __init__(self, label, device, mine, mic, mic_flags):
        self.label, self.device, self.mine, self.mic = label, device, mine, mic
        self.flags = mic_flags if mine else ()  # ключи микрофона выходу собеседника не нужны
        self.gain = mine and "nogain" not in mic_flags  # тихий микрофон; выход собеседника - как есть
        self.error = None  # причина отказа устройства

    def capture(self, phrases, stop):
        """Читать устройство до stop; отказ устройства - в error и stop: live без одной стороны не идёт."""
        from ..voice import micvolume

        volume = micvolume.SystemVolume(self.mic) if "sysgain" in self.flags else None

        def on_phrase(started, samples):
            micvolume.follow(volume, seg, samples)
            phrases.put((started, self.label, stt.normalize(samples) if self.gain else samples))

        seg = stt.Segmenter(on_phrase, typing="typing" in self.flags, gain=self.gain)
        try:
            for frame in audio.frames(self.device, stop, raw="raw" in self.flags):
                seg.push(frame)
            seg.flush()
        except (Exception, SystemExit) as e:  # noqa: BLE001 - отказ устройства live скажет сам, поток его глотает
            self.error = audio.failure(e)
            stop.set()
        finally:
            if volume:
                volume.close()
