"""Запись звонка в macOS без ffmpeg (#113): экран - помощник, файл - PyAV.

Экран пишет помощник (`bormotograf screen`, ScreenCaptureKit) от имени
Бормотограф.app: кадры NV12 с отметкой времени часов хоста
(mach_absolute_time, в Python - CLOCK_UPTIME_RAW). Звук дают те же источники, что ffmpeg на других системах
(Feeder и JournalFeeder из record.py), только не по TCP, а сразу сюда.
Writer кодирует (H.264 - libx264, Opus) и складывает дорожки в Matroska
с теми же названиями, что у записи через ffmpeg: transcribe находит их так же.

Время: начало записи t0 - момент Writer.start(). Звуковые дорожки идут от
него непрерывно (источники дописывают тишину до открытия устройства), кадр
экрана ставится по своей отметке времени. Новый кадр ScreenCaptureKit отдаёт
только при изменении экрана: в конце записи последний кадр повторяется, чтобы
видео длилось до остановки.
"""

import fractions
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time

import numpy as np

from ..system import native

VIDEO_TIME = fractions.Fraction(1, 1000)  # отметки кадров - в миллисекундах
FRAME_HEAD = struct.Struct("<IId")  # ширина, высота, время (секунды часов хоста)
AUDIO_BITRATE = 48000


def host_clock():
    """Часы отметок кадров: в macOS - mach_absolute_time (time.monotonic() Python отсчитывает иначе)."""
    if hasattr(time, "CLOCK_UPTIME_RAW"):
        return time.clock_gettime(time.CLOCK_UPTIME_RAW)
    return time.monotonic()


class Writer:
    """Файл Matroska: видео экранов, звук источников, по желанию их смесь. Потокобезопасен."""

    def __init__(self, target, videos, sounds, settings, rate):
        import av

        self.rate = rate
        self.file = open(target, "xb")  # чужой файл не перезаписать, как ffmpeg -n
        self.container = av.open(self.file, "w", format="matroska")
        self.lock = threading.Lock()
        self.video = []
        for name, width, height, *_ in videos:
            stream = self.container.add_stream("libx264", options={"crf": str(settings["crf"]), "preset": "veryfast"})
            # x264 с yuv420p требует чётных размеров: теряется не больше пикселя
            # свойства кодека - через codec_context: через поток PyAV 19.1 считает устаревшим (#161)
            stream.codec_context.width, stream.codec_context.height = width // 2 * 2, height // 2 * 2
            stream.codec_context.pix_fmt = "yuv420p"
            stream.time_base = stream.codec_context.time_base = VIDEO_TIME
            stream.metadata["title"] = name
            self.video.append(stream)
        self.audio = [self._audio_stream(label) for label, *_ in sounds]
        self.mix = None
        if settings["mix"] and len(sounds) == 2:
            from ..voice.audiofile import MIX_TRACK

            self.mix = self._audio_stream(MIX_TRACK)
        self.sent = [0] * len(self.audio)  # отсчётов отдано в каждую дорожку
        self.pending = [[] for _ in self.audio]  # для смеси: ещё не смешанное
        self.mixed = 0
        self.last = [None] * len(self.video)  # (отметка, кадр) последнего кадра экрана
        self.t0 = None
        self.closed = False

    def _audio_stream(self, title):
        stream = self.container.add_stream("libopus", rate=self.rate, layout="mono")
        stream.codec_context.bit_rate = AUDIO_BITRATE
        stream.metadata["title"] = title
        return stream

    def start(self):
        """Начало записи: от него считается время всех дорожек. Возвращает его же по time.monotonic() -
        от этого момента источники звука дописывают тишину до открытия устройства."""
        self.t0 = host_clock()
        return time.monotonic()

    def frames_written(self):
        return sum(last is not None for last in self.last)

    def video_frame(self, index, t, width, height, data):
        import av

        pts = round((t - self.t0) / VIDEO_TIME)
        last = self.last[index]
        if pts < 0 or (last and pts <= last[0]):  # кадр до начала записи или не по порядку
            return
        frame = av.VideoFrame.from_ndarray(
            np.frombuffer(data, dtype=np.uint8).reshape(height * 3 // 2, width), format="nv12")
        with self.lock:
            if self.closed:
                return
            self._encode_video(index, frame, pts)

    def _encode_video(self, index, frame, pts):
        frame.pts, frame.time_base = pts, VIDEO_TIME
        self.last[index] = (pts, frame)
        for packet in self.video[index].encode(frame):
            self.container.mux(packet)

    def audio_block(self, index, samples):
        import av

        samples = np.ascontiguousarray(samples, dtype=np.float32)
        if not len(samples):
            return
        with self.lock:
            if self.closed:
                return
            self._encode_audio(self.audio[index], samples, self.sent[index])
            self.sent[index] += len(samples)
            if self.mix is not None:
                self.pending[index].append(samples)
                self._mix(av)

    def _encode_audio(self, stream, samples, pts):
        import av

        frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="flt", layout="mono")
        frame.sample_rate = self.rate
        frame.pts, frame.time_base = pts, fractions.Fraction(1, self.rate)
        for packet in stream.encode(frame):
            self.container.mux(packet)

    def _mix(self, av):
        """Смесь (как amix с normalize=0 у ffmpeg): сумма отсчётов, пока они есть у обоих источников."""
        ready = min(sum(len(b) for b in blocks) for blocks in self.pending)
        if not ready:
            return
        parts = []
        for k, blocks in enumerate(self.pending):
            joined = np.concatenate(blocks)
            parts.append(joined[:ready])
            self.pending[k] = [joined[ready:]] if len(joined) > ready else []
        self._encode_audio(self.mix, parts[0] + parts[1], self.mixed)
        self.mixed += ready

    def sink(self, index):
        return AudioSink(self, index)

    def close(self):
        """Дописать: последний кадр каждого экрана - на момент остановки, остаток кодеров, индекс файла."""
        with self.lock:
            if self.closed:
                return
            self.closed = True
            try:
                now = round((host_clock() - self.t0) / VIDEO_TIME) if self.t0 is not None else 0
                for index, last in enumerate(self.last):
                    if last and now > last[0]:
                        self._encode_video(index, last[1], now)
                for stream in [*self.video, *self.audio, *([self.mix] if self.mix else [])]:
                    for packet in stream.encode(None):
                        self.container.mux(packet)
            finally:
                self.container.close()
                self.file.close()


class AudioSink:
    """Вход звука Writer вместо TCP-соединения: Feeder и JournalFeeder пишут сюда sendall(float32)."""

    def __init__(self, writer, index):
        self.writer, self.index = writer, index

    def sendall(self, data):
        self.writer.audio_block(self.index, np.frombuffer(data, dtype="<f4"))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Screen:
    """Экран помощником: кадры из его stdout - в Writer, в своём потоке.

    Помощник закончил, не дав ни кадра, - сбой (нет разрешения и т.п.), запись
    останавливается. Экран пропал посреди записи (дисплей уснул, отключён) -
    звук пишется дальше, а помощник запускается снова каждые RETRY_S, пока
    экран не вернётся: в видео до тех пор - последний кадр.
    """

    RETRY_S = 2.0

    def __init__(self, writer, index, display, fps):
        self.writer, self.index, self.display, self.fps = writer, index, display, fps
        self.lock = threading.Lock()
        self.stopping = False
        self.wake = threading.Event()
        self.ended = threading.Event()
        self.frames = 0
        self.proc = self._spawn(quiet=False)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def _spawn(self, quiet):
        # своя группа процессов: Ctrl+C в терминале достаётся bormo, а экран он останавливает сам, по порядку;
        # повторные запуски, пока экрана нет, - без сообщений помощника
        return subprocess.Popen(native.screen_command(self.display, self.fps), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL if quiet else None,
                                start_new_session=True)

    def run(self):
        try:
            while True:
                lost = self.frames
                self._read(self.proc)
                if self.stopping or not self.frames:
                    return
                if self.frames > lost:  # кадры шли - экран пропал только что
                    print(f"# экран {self.display} пропал (дисплей уснул?): звук пишется дальше, жду экран",
                          file=sys.stderr, flush=True)
                if self.wake.wait(self.RETRY_S):
                    return
                with self.lock:
                    if self.stopping:
                        return
                    old, self.proc = self.proc, self._spawn(quiet=True)
                old.wait()
                old.stdout.close()
                old.stdin.close()
        except (OSError, ValueError) as e:
            print(f"# экран {self.display}: {e}", file=sys.stderr, flush=True)
        finally:
            self.ended.set()

    def _read(self, proc):
        """Кадры помощника - в Writer, пока он пишет."""
        resumed = bool(self.frames)
        while True:
            head = proc.stdout.read(FRAME_HEAD.size)
            if len(head) < FRAME_HEAD.size:
                return
            width, height, t = FRAME_HEAD.unpack(head)
            size = width * height * 3 // 2
            data = proc.stdout.read(size)
            if len(data) < size:
                return
            self.writer.video_frame(self.index, t, width, height, data)
            self.frames += 1
            if resumed:
                print(f"# экран {self.display} снова пишется", file=sys.stderr, flush=True)
                resumed = False

    def failed(self):
        """Помощник закончил сам, не дав ни кадра, и его не останавливали: нет разрешения и т.п."""
        return self.ended.is_set() and not self.stopping

    def stop(self):
        with self.lock:
            self.stopping = True
            self.wake.set()
            proc = self.proc
        try:
            proc.stdin.close()  # закрытый stdin - сигнал помощнику закончить
        except OSError:
            pass
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            native.kill_hosted(proc)
            proc.wait()
        self.thread.join(2)
        proc.stdout.close()


class Keys:
    """q в терминале - остановить: терминал без построчного ввода на время записи (Ctrl+C работает)."""

    def __init__(self):
        self.fd = sys.stdin.fileno() if sys.stdin and sys.stdin.isatty() else None
        self.saved = None

    def __enter__(self):
        if self.fd is not None:
            import termios
            import tty

            self.saved = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        return self

    def pressed(self):
        if self.fd is None:
            return False
        while select.select([self.fd], [], [], 0)[0]:
            key = os.read(self.fd, 4).decode("utf-8", errors="ignore").lower()
            if not key or "q" in key or "й" in key:
                return True
        return False

    def __exit__(self, *exc):
        if self.saved is not None:
            import termios

            termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)
        return False


def wait(screens, stop_requested):
    """Ждать конца записи: q, Ctrl+C, TERM, stop_requested() (bormo record --stop) или сбой экрана.
    Код: 0 - остановлена, 1 - экран прервался сам."""
    asked = threading.Event()
    previous = signal.signal(signal.SIGTERM, lambda *_: asked.set())
    try:
        with Keys() as keys:
            while not asked.is_set():
                try:
                    if keys.pressed() or stop_requested():
                        break
                    broken = [s for s in screens if s.failed()]
                    if broken:
                        print(f"# запись экрана {broken[0].display} прервалась - останавливаю запись",
                              file=sys.stderr, flush=True)
                        return 1
                    time.sleep(0.2)
                except KeyboardInterrupt:
                    break
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous)
