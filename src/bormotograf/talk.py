"""Голосовой разговор с агентом: `bormo chat` слушает, `bormo say` отвечает.

Пока играет ответ, `say` держит отметку в <кэш>/playing; `chat` отбрасывает
фразы, больше половины которых пришлось на ответ: микрофон слышит динамики
(при гарнитуре этого нет). Ответы играют строго по очереди вызова.
"""

import os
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


# кодек и частота по расширению: ogg/opus - голосовые Telegram и мессенджеров
ENCODERS = {".ogg": ("libopus", 48000), ".opus": ("libopus", 48000), ".mp3": ("libmp3lame", None),
            ".m4a": ("aac", None)}
AUDIO_SUFFIXES = (".wav", *ENCODERS)  # say -o


def write_wav(path, samples, rate):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


def write_audio(path, samples, rate):
    """Файл по расширению: wav, ogg и opus (Opus), mp3, m4a (AAC)."""
    suffix = Path(path).suffix.lower()
    if suffix not in ENCODERS:
        return write_wav(path, samples, rate)
    import av

    codec, out_rate = ENCODERS[suffix]
    out_rate = out_rate or rate
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16).reshape(1, -1)
    frame = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
    frame.sample_rate = rate
    with av.open(str(path), "w", format="ogg" if suffix == ".opus" else None) as container:
        stream = container.add_stream(codec, rate=out_rate, layout="mono")
        if codec == "libopus":
            stream.codec_context.bit_rate = 32000  # речь: как голосовые Telegram
        # свойства кодека - через codec_context: через поток PyAV 19.1 считает устаревшим (#161)
        resampler = av.AudioResampler(format=stream.codec_context.format.name, layout="mono", rate=out_rate,
                                      frame_size=stream.codec_context.frame_size or None)
        for chunk in resampler.resample(frame) + resampler.resample(None):
            container.mux(stream.encode(chunk))
        container.mux(stream.encode(None))


MARK_SLACK_S = 5  # отметка "сейчас играет" живёт не дольше фразы и этого запаса


def play_marked(samples, rate, speaker=None, host=None, stop=None, on_start=None):
    """Играть с отметкой "сейчас играет": по ней `chat` отбрасывает эхо ответа.

    В отметке - начало и ожидаемый конец: если процесс упадёт посреди фразы,
    отметка сама перестанет действовать, а не будет глушить все фразы.
    stop - замолчать по событию (пользователь перебил); True - замолчал.
    """
    now = _state() / f"now.{time.time_ns()}"
    started = time.time()
    # машина - только у ответа на другой машине (#136): строку из двух чисел прежние версии
    # (фоновый процесс прежней версии, занятый звонком) читают по-прежнему
    where = f" {host}" if host else ""
    now.write_text(f"{started} {started + len(samples) / rate + MARK_SLACK_S}{where}")
    try:
        return audio.play(samples, rate, speaker, host, stop, on_start)
    finally:
        start = started
        now.unlink(missing_ok=True)
        with open(_state() / "log", "a") as log:
            log.write(f"{start} {time.time()}{where}\n")
        from .server import trim

        # эху нужны последние 20 строк, а записи звонка (#144) - все ответы за неё: держать тысячи
        trim(_state() / "log", limit=1 << 20, keep=256 << 10)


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
    ticket = _state() / f"queue.{time.time_ns()}.{os.getpid()}"
    ticket.touch()
    try:
        synth = tts.engine(engine, voice)
        samples = synth(text, speed)
        if out:
            write_audio(out, samples, synth.rate)
            return
        while any(t.name < ticket.name and _waiting(t) for t in _state().glob("queue.*")):
            time.sleep(0.1)
        if mute_mic:
            from . import mute

            with mute.Muted(mic, host) as muted:
                play_marked(samples, synth.rate, speaker, host)
            return muted.problem  # агент должен знать, что подсказку слышали собеседники (#141)
        else:
            play_marked(samples, synth.rate, speaker, host)
    finally:
        ticket.unlink(missing_ok=True)


ANY_HOST = object()


def _tail(path, count, size=8 << 10):
    """Последние count строк файла: читать журнал в мегабайт на каждую фразу незачем."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(f.tell() - size, 0))
            data = f.read()
    except OSError:  # журнала ещё нет или его как раз обрезают (Windows)
        return []
    return data.decode(errors="replace").splitlines()[-count:]


def _matches(parts, host):
    """Отметка ответа (числа и, у другой машины, её имя) - для машины host; ANY_HOST - любая."""
    if host is ANY_HOST:
        return True
    marked = parts[2] if len(parts) > 2 else None
    return marked == (host or None) or marked == "-" and not host  # "-" - вид отметки 0.12.0-dev


def _playback(host=ANY_HOST):
    """Интервалы воспроизведения ответов на машине host (по умолчанию - на любой; None - эта)."""
    intervals = []
    lines = _tail(_state() / "log", 20)
    for line in lines:
        parts = line.split()
        try:
            start, end = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):  # недописанная строка: без неё, иначе на ней падала бы проверка каждой фразы
            continue
        if not _matches(parts, host):
            continue
        intervals.append((start, end))
    for now in _state().glob("now.*"):
        try:
            parts = now.read_text().split()
            start = float(parts[0])
            until = float(parts[1]) if len(parts) > 1 else start + 60  # старый вид отметки
        except (FileNotFoundError, ValueError, IndexError):
            continue
        if not _matches(parts, host):
            continue
        if until < time.time():  # процесс упал посреди фразы: отметка просрочена
            now.unlink(missing_ok=True)
            continue
        intervals.append((start, float("inf")))
    return intervals


def playback_between(start, end, host=None):
    """[(начало, конец)] ответов say на машине host, звучавших между start и end: весь журнал, а не
    последние строки, - для записи звонка (#144)."""
    try:
        lines = (_state() / "log").read_text().splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        parts = line.split()
        try:
            p_start, p_end = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            continue
        if not _matches(parts, host):
            continue
        if p_end > start and p_start < end:
            found.append((p_start, p_end))
    return found


def overlaps_playback(start, end, intervals):
    """Фраза больше чем наполовину пришлась на воспроизведение (с запасом на задержку звука)."""
    overlap = sum(max(0.0, min(end, p_end + TAIL) - max(start, p_start + LEAD)) for p_start, p_end in intervals)
    return overlap > (end - start) / 2


def _is_echo(start, end, host=ANY_HOST):
    """Фраза больше чем наполовину пришлась на ответ, звучавший на машине host."""
    overlap = sum(max(0.0, min(end, p_end + TAIL) - max(start, p_start + LEAD)) for p_start, p_end in _playback(host))
    return overlap > (end - start) / 2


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
                if _is_echo(started, started + len(samples) / stt.RATE, host):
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
