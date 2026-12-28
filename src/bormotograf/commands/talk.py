"""Голосовой разговор с агентом: `bormo chat` слушает, `bormo say` отвечает.

Пока играет ответ, `say` держит отметку в <кэш>/playing; `chat` отбрасывает
фразы, больше половины которых пришлось на ответ: микрофон слышит динамики
(при гарнитуре этого нет). Ответы играют строго по очереди вызова.
"""

import contextlib
import os
import sys
import threading
import time
from datetime import datetime

from ..core import models
from ..system import audio, procs
from ..voice import playback, stt, tts

QUEUE_STALE_S = 3600  # отметка очереди без номера процесса (прежние версии) живёт не дольше


def _waiting(ticket):
    """Отметка очереди say принадлежит живому процессу.

    Процесс, убитый посреди say, отметку не убирает: без этой проверки все следующие say
    без фонового процесса ждали бы своей очереди вечно.
    """
    pid = ticket.name.split(".")[2:]
    try:
        if pid:
            return models.pid_alive(int(pid[0]))
        return time.time() - ticket.stat().st_mtime < QUEUE_STALE_S
    except (OSError, ValueError):
        return False  # отметку как раз убрали


def say(text, engine="piper", voice=None, speed=1.0, speaker=None, host=None, out=None, mute_mic=False, mic=None):
    """Озвучить в этом процессе (без фонового `bormo serve`).

    Возвращает причину, если --mute-mic не выключил микрофон (как note фонового процесса), иначе None.
    """
    ticket = playback.state_dir() / f"queue.{time.time_ns()}.{os.getpid()}"
    ticket.touch()
    try:
        synth = tts.engine(engine, voice)
        samples = synth(text, speed)
        if out:
            tts.write_audio(out, samples, synth.rate)
            return
        while any(t.name < ticket.name and _waiting(t) for t in playback.state_dir().glob("queue.*")):
            time.sleep(0.1)
        if mute_mic:
            from ..system import mute

            with mute.Muted(mic, host) as muted:
                playback.play_marked(samples, synth.rate, speaker, host)
            return muted.problem  # агент должен знать, что подсказку слышали собеседники (#141)
        else:
            playback.play_marked(samples, synth.rate, speaker, host)
    finally:
        ticket.unlink(missing_ok=True)


SPEECH_MARKS = {True: "# речь", False: "# тишина"}  # chat --speech-events: строки stderr для MCP listen


def chat(mic=None, host=None, out=None, mic_flags=(), interrupt=False, voice=None, speech=False):
    """Печатает фразы владельца построчно, пока не прервут (Ctrl+C).

    Распознаёт фоновый процесс (`bormo serve`): микрофон слушается сразу,
    не дожидаясь загрузки модели.

    mic_flags - "raw" (микрофон Windows без обработки драйвера), "typing" (стук
    клавиш не продлевает фразу), "nogain" (без усиления тихого микрофона),
    "sysgain" (и подстраивать громкость входа в системе); interrupt - пользователь
    заговорил, пока звучит ответ `say`, - ответ обрывается; voice - печатать только фразы
    голосом этого человека из справочника голосов; speech - печатать в stderr
    начало и конец речи (SPEECH_MARKS), чтобы ждущий фразу не принял паузу за конец реплики.
    """
    from ..client import server

    stream = server.follow(sources=["mic"], mic=mic, ssh=host, asr=os.environ.get("BORMO_ASR"),
                           mic_flags=list(mic_flags), interrupt=interrupt, voice=voice, speech=speech)
    if stream:  # фоновый процесс слушает сам: эхо и голос агента он уже отсеял
        names, events = stream
        _print_events(names.get("mic", host or mic), events, out)
        return
    if interrupt or voice:
        raise SystemExit("--interrupt и --voice работают только через фоновый процесс (bormo serve)")
    _chat_here(mic, host, out, mic_flags, speech)


class Transcript:
    """Фразы - в stdout строками "[ЧЧ:ММ:СС] текст" (с who - "[ЧЧ:ММ:СС who] текст") и, если
    задан out, туда же в файл; так печатают chat и live."""

    def __init__(self, out):
        self.file = open(out, "a", encoding="utf-8") if out else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.file:
            self.file.close()

    def add(self, t, text, who=None):
        """Фраза, начавшаяся в t (по часам), с текстом text; who - кто сказал."""
        stamp = f"{datetime.fromtimestamp(t):%H:%M:%S}" + (f" {who}" if who else "")
        line = f"[{stamp}] {text}"
        print(line, flush=True)
        if self.file:
            self.file.write(line + "\n")
            self.file.flush()


def _print_events(name, events, out):
    """Фразы от фонового процесса - до Ctrl+C; ошибка источника - SystemExit."""
    print(f"# слушаю: {name}", file=sys.stderr, flush=True)
    procs.stop_on_term()
    with Transcript(out) as transcript, contextlib.suppress(KeyboardInterrupt):
        for event in events:
            if "error" in event:
                raise SystemExit(event["error"])
            if "speech" in event:
                print(SPEECH_MARKS[bool(event["speech"])], file=sys.stderr, flush=True)
                continue
            transcript.add(event["t"], event["text"])


def _chat_here(mic, host, out, mic_flags, speech):
    """Без фонового процесса: микрофон слушает и режет на фразы этот процесс, распознаёт - он же."""
    recognize = stt.recognizer(os.environ.get("BORMO_ASR"))
    listener = _Listener(mic, host, mic_flags, speech)
    print(f"# слушаю: {host or audio.microphone(mic).name}", file=sys.stderr, flush=True)
    procs.stop_on_term()
    worker = threading.Thread(target=listener.capture)
    worker.start()
    try:
        with Transcript(out) as transcript, contextlib.suppress(KeyboardInterrupt):
            for started, samples in listener.phrases():
                if playback.is_echo(started, started + len(samples) / stt.RATE, host):
                    continue
                text = recognize(samples)
                if text:
                    transcript.add(started, text)
    finally:
        listener.stop.set()
        worker.join(timeout=5)
    if listener.error:
        raise SystemExit(listener.error)


class _Listener:
    """Микрофон этой машины или по ssh, нарезанный на фразы: capture - в своём потоке."""

    def __init__(self, mic, host, mic_flags, speech):
        self.mic, self.host, self.mic_flags, self.speech = mic, host, mic_flags, speech
        self.gain = "nogain" not in mic_flags
        self.found = []  # (начало, звук) отрезанных, ещё не отданных фраз
        self.ready = threading.Event()
        self.stop = threading.Event()
        self.seg = self.volume = None  # нарезчик и регулятор громкости входа (--mic-gain system)
        self.error = None  # причина отказа источника

    def _source(self):
        if self.host:
            return audio.ssh_frames(self.host, self.stop)
        return audio.frames(audio.microphone(self.mic), self.stop, raw="raw" in self.mic_flags)

    def _on_phrase(self, started, samples):
        from ..voice import micvolume

        micvolume.follow(self.volume, self.seg, samples)
        self.found.append((started, stt.normalize(samples) if self.gain else samples))
        self.ready.set()

    def _on_speech(self, active):
        if self.speech:
            print(SPEECH_MARKS[active], file=sys.stderr, flush=True)

    def capture(self):
        """Читать звук до stop или конца источника."""
        from ..voice import micvolume

        source = self._source()
        self.seg = stt.Segmenter(self._on_phrase, typing="typing" in self.mic_flags, on_speech=self._on_speech,
                                 gain=self.gain)
        if "sysgain" in self.mic_flags:
            self.volume = micvolume.SystemVolume(self.mic, self.host)
        try:
            for frame in source:
                self.seg.push(frame)
            self.seg.flush()
        except (Exception, SystemExit) as e:  # noqa: BLE001 - отказ устройства chat скажет сам, поток его глотает
            self.error = audio.failure(e)
        finally:  # и при ошибке устройства: иначе chat молча ждал бы фраз, которых не будет
            if self.volume:
                self.volume.close()
            self.stop.set()
            self.ready.set()

    def phrases(self):
        """(начало, звук) фраз по мере нарезки, пока источник не кончился и всё не отдано."""
        while not (self.stop.is_set() and not self.found):
            self.ready.wait(0.5)
            self.ready.clear()
            while self.found:
                yield self.found.pop(0)
