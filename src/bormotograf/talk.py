"""Голосовой разговор с агентом: `bormo chat` слушает, `bormo say` отвечает.

Пока играет ответ, `say` держит отметку в <кэш>/playing; `chat` отбрасывает
фразы, больше половины которых пришлось на ответ: микрофон слышит динамики
(при гарнитуре этого нет). Ответы играют строго по очереди вызова.
"""

import os
import sys
import threading
import time
from datetime import datetime

from . import audio, models, playback, stt, tts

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
            from . import mute

            with mute.Muted(mic, host) as muted:
                playback.play_marked(samples, synth.rate, speaker, host)
            return muted.problem  # агент должен знать, что подсказку слышали собеседники (#141)
        else:
            playback.play_marked(samples, synth.rate, speaker, host)
    finally:
        ticket.unlink(missing_ok=True)


SPEECH_MARKS = {True: "# речь", False: "# тишина"}  # chat --speech-events: строки stderr для MCP listen


def chat(mic=None, host=None, out=None, mic_flags=(), interrupt=False, voice=None, speech=False):  # noqa: C901, PLR0915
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
    import os

    from . import server

    stream = server.follow(sources=["mic"], mic=mic, ssh=host, asr=os.environ.get("BORMO_ASR"),
                           mic_flags=list(mic_flags), interrupt=interrupt, voice=voice, speech=speech)
    if stream:  # фоновый процесс слушает сам: эхо и голос агента он уже отсеял
        names, events = stream
        print(f"# слушаю: {names.get('mic', host or mic)}", file=sys.stderr, flush=True)
        stt.stop_on_term()
        file = open(out, "a", encoding="utf-8") if out else None
        try:
            for event in events:
                if "error" in event:
                    raise SystemExit(event["error"])
                if "speech" in event:
                    print(SPEECH_MARKS[bool(event["speech"])], file=sys.stderr, flush=True)
                    continue
                line = f"[{datetime.fromtimestamp(event['t']):%H:%M:%S}] {event['text']}"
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

    if interrupt or voice:
        raise SystemExit("--interrupt и --voice работают только через фоновый процесс (bormo serve)")
    recognize = server.RemoteRecognizer(os.environ.get("BORMO_ASR"))
    phrases = []
    ready = threading.Event()
    stop = threading.Event()

    gain = "nogain" not in mic_flags
    from . import micvolume

    level = {"seg": None, "volume": None}  # нарезчик и регулятор громкости входа (--mic-gain system)

    def on_phrase(started, samples):
        micvolume.follow(level["volume"], level["seg"], samples)
        phrases.append((started, stt.normalize(samples) if gain else samples))
        ready.set()

    def capture():
        source = (audio.ssh_frames(host, stop) if host
                  else audio.frames(audio.microphone(mic), stop, raw="raw" in mic_flags))
        def on_speech(active):
            if speech:
                print(SPEECH_MARKS[active], file=sys.stderr, flush=True)

        seg = level["seg"] = stt.Segmenter(on_phrase, typing="typing" in mic_flags, on_speech=on_speech, gain=gain)
        if "sysgain" in mic_flags:
            level["volume"] = micvolume.SystemVolume(mic, host)
        try:
            for frame in source:
                seg.push(frame)
            seg.flush()
        finally:  # и при ошибке устройства: иначе chat молча ждал бы фраз, которых не будет
            if level["volume"]:
                level["volume"].close()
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
                if playback.is_echo(started, started + len(samples) / stt.RATE, host):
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
