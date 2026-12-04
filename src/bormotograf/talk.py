"""Голосовой разговор с агентом: `bormo chat` слушает, `bormo say` отвечает.

Пока играет ответ, `say` держит отметку в <кэш>/playing; `chat` отбрасывает
фразы, больше половины которых пришлось на ответ: микрофон слышит динамики
(при гарнитуре этого нет). Ответы играют строго по очереди вызова.
"""

import sys
import threading
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

from . import audio, models, stt, tts

LEAD = 0.3  # звук начинает играть с задержкой
TAIL = 1.0  # и доигрывает из буфера после конца передачи


def _state():
    path = models.home() / "playing"
    path.mkdir(exist_ok=True)
    return path


def say(text, engine="piper", voice=None, speed=1.0, speaker=None, host=None, out=None):
    ticket = _state() / f"queue.{time.time_ns()}"
    ticket.touch()
    try:
        synth = tts.engine(engine, voice, speed)
        samples = synth(text)
        if out:
            with wave.open(str(out), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(synth.rate)
                w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())
            return
        while any(t.name < ticket.name for t in _state().glob("queue.*")):
            time.sleep(0.1)
        now = _state() / f"now.{ticket.name}"
        now.write_text(str(time.time()))
        try:
            audio.play(samples, synth.rate, speaker, host)
        finally:
            start = float(now.read_text())
            now.unlink()
            with open(_state() / "log", "a") as log:
                log.write(f"{start} {time.time()}\n")
    finally:
        ticket.unlink(missing_ok=True)


def _playback():
    intervals = []
    log = _state() / "log"
    if log.exists():
        for line in log.read_text().splitlines()[-20:]:
            start, end = map(float, line.split())
            intervals.append((start, end))
    for now in _state().glob("now.*"):
        try:
            intervals.append((float(now.read_text()), float("inf")))
        except (FileNotFoundError, ValueError):
            pass
    return intervals


def _is_echo(start, end):
    overlap = sum(max(0.0, min(end, p_end + TAIL) - max(start, p_start + LEAD)) for p_start, p_end in _playback())
    return overlap > (end - start) / 2


def chat(mic=None, host=None, out=None):
    """Печатает фразы владельца построчно, пока не прервут (Ctrl+C)."""
    recognize = stt.Recognizer()
    phrases = []
    ready = threading.Event()
    stop = threading.Event()

    def on_phrase(started, samples):
        phrases.append((started, samples))
        ready.set()

    def capture():
        source = audio.ssh_frames(host, stop) if host else audio.frames(audio.microphone(mic), stop)
        seg = stt.Segmenter(on_phrase)
        for frame in source:
            seg.push(frame)
        seg.flush()
        stop.set()
        ready.set()

    where = host or audio.microphone(mic).name
    print(f"# слушаю: {where}", file=sys.stderr, flush=True)
    stt.stop_on_term()
    worker = threading.Thread(target=capture)
    worker.start()
    file = open(out, "a", encoding="utf-8") if out else None
    try:
        while not (stop.is_set() and not phrases):
            ready.wait(0.5)
            ready.clear()
            while phrases:
                started, samples = phrases.pop(0)
                if _is_echo(started, started + len(samples) / stt.RATE):
                    continue
                text = recognize(samples)
                if text:
                    line = f"[{datetime.fromtimestamp(started):%H:%M:%S}] {text}"
                    print(line, flush=True)
                    if file:
                        file.write(line + "\n")
                        file.flush()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        worker.join(timeout=5)
        if file:
            file.close()
