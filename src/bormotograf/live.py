"""Расшифровка звонка в реальном времени: `bormo live`.

Пишет раздельно микрофон (вы) и звук выхода (собеседник: Zoom, Meet,
Teams - любой), режет на фразы и печатает строки "[ЧЧ:ММ:СС кто] текст".
Звук не сохраняется. Предупреждайте собеседников, что разговор
расшифровывается.
"""

import queue
import sys
import threading
from datetime import datetime

from . import audio, stt


def live(mic=None, speaker=None, me="я", them="собеседник", out=None, host=None, mic_flags=()):  # noqa: C901
    """mic_flags - "raw" (микрофон Windows без обработки драйвера), "typing" (стук клавиш не продлевает фразу),
    "nogain" (без усиления тихого микрофона), "sysgain" (и подстраивать громкость входа в системе)."""
    import os

    from . import server

    stream = server.follow(sources=["out", "mic"], mic=mic, speaker=speaker, ssh=host,
                           asr=os.environ.get("BORMO_ASR"), mic_flags=list(mic_flags))
    if stream:  # фоновый процесс: одна модель на всех, эхо собеседника в микрофоне отсеяно
        names, events = stream
        labels = {"mic": me, "out": them}
        for kind in ("out", "mic"):
            print(f"# {labels[kind]}: {names.get(kind, kind)}", file=sys.stderr, flush=True)
        stt.stop_on_term()
        file = open(out, "a", encoding="utf-8") if out else None
        try:
            for event in events:
                if "error" in event:
                    raise SystemExit(event["error"])
                line = f"[{datetime.fromtimestamp(event['t']):%H:%M:%S} {labels[event['who']]}] {event['text']}"
                print(line, flush=True)
                if file:
                    file.write(line + "\n")
                    file.flush()
        except KeyboardInterrupt:
            pass
        finally:
            if file:
                file.close()
        return

    if host:
        raise SystemExit("--ssh у live работает только через фоновый процесс (bormo serve)")
    recognize = stt.Recognizer()
    phrases = queue.Queue()
    stop = threading.Event()

    def capture(label, device):
        from . import micvolume

        mine = label == me
        gain = mine and "nogain" not in mic_flags  # тихий микрофон; выход собеседника - как есть
        volume = micvolume.SystemVolume(mic) if mine and "sysgain" in mic_flags else None

        def on_phrase(started, samples):
            micvolume.follow(volume, seg, samples)
            phrases.put((started, label, stt.normalize(samples) if gain else samples))

        seg = stt.Segmenter(on_phrase, typing=mine and "typing" in mic_flags, gain=gain)
        try:
            for frame in audio.frames(device, stop, raw=mine and "raw" in mic_flags):
                seg.push(frame)
            seg.flush()
        finally:
            if volume:
                volume.close()

    sources = [(them, audio.loopback(speaker)), (me, audio.microphone(mic))]
    stt.stop_on_term()
    workers = []
    for label, device in sources:
        print(f"# {label}: {device.name}", file=sys.stderr, flush=True)
        workers.append(threading.Thread(target=capture, args=(label, device)))
        workers[-1].start()

    file = open(out, "a", encoding="utf-8") if out else None
    try:
        while True:
            try:
                started, label, samples = phrases.get(timeout=0.5)
            except queue.Empty:
                continue
            text = recognize(samples)
            if text:
                line = f"[{datetime.fromtimestamp(started):%H:%M:%S} {label}] {text}"
                print(line, flush=True)
                if file:
                    file.write(line + "\n")
                    file.flush()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for worker in workers:
            worker.join(timeout=5)
        if file:
            file.close()
