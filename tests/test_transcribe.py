"""Расшифровка: куда пишется файл, ход работы."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.voice import audiofile, stt, transcribe
from bormotograf.voice.transcribe import Report, free_path


class Stream(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self.tty = tty

    def isatty(self):
        return self.tty


class DecodeTest(unittest.TestCase):
    """Чтение файла: звук сразу в один массив, без лишних копий записи в памяти."""

    def test_peak_memory_about_one_copy(self):
        import tracemalloc
        import wave

        seconds = 120
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "long.wav"
            t = np.arange(seconds * 48000) / 48000
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(48000)
                w.writeframes((np.sin(2 * np.pi * 440 * t) * 8000).astype("<i2").tobytes())
            del t
            tracemalloc.start()
            try:
                samples = audiofile.load(path)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
        self.assertEqual(samples.dtype, np.float32)
        self.assertAlmostEqual(len(samples) / stt.RATE, seconds, delta=0.1)
        self.assertGreater(float(np.max(np.abs(samples))), 0.2)
        # список кусков и склейка давали три копии записи (#216)
        self.assertLess(peak, 1.5 * samples.nbytes)

    def test_growing_array(self):
        audio = audiofile.Growing(5)
        for chunk in (np.ones(3, np.float32), np.full(4, 2, np.float32), np.full(10, 3, np.float32)):
            audio.add(chunk)
        np.testing.assert_array_equal(audio.samples(), [1] * 3 + [2] * 4 + [3] * 10)

    def test_overestimated_length_compacted(self):
        """Длительность в заголовке завышена: массив по размеру звука, а не по заголовку."""
        audio = audiofile.Growing(1000)
        audio.add(np.ones(10, np.float32))
        samples = audio.samples()
        self.assertEqual(len(samples), 10)
        self.assertIsNone(samples.base)


class ResamplerTest(unittest.TestCase):
    """Пересчёт частоты (чтение файла, say -o) не оставляет ни потоков ffmpeg, ни графов фильтров
    с буферами звука до сборщика циклов: в фоновом процессе копились сотни потоков и гигабайт (#215)."""

    @staticmethod
    def threads():
        return len(list(Path("/proc/self/task").iterdir()))

    @staticmethod
    def graphs():
        import gc

        return sum(type(o).__module__ == "av.filter.graph" for o in gc.get_objects())

    def read_and_write(self):
        """Потоки до и после трёх записей и чтений wav и ogg, сборщик циклов выключен."""
        import gc

        from bormotograf.voice import tts

        gc.collect()
        gc.disable()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                speech = np.sin(np.arange(stt.RATE) / 10).astype(np.float32) * 0.3
                before = self.threads() if Path("/proc/self/task").is_dir() else 0
                for i in range(3):
                    for suffix in (".wav", ".ogg"):
                        path = Path(tmp) / f"say{i}{suffix}"
                        tts.write_audio(path, speech, stt.RATE)
                        audiofile.load(path)
                after = self.threads() if Path("/proc/self/task").is_dir() else 0
                left = self.graphs()
        finally:
            gc.enable()
        return before, after, left

    def test_no_filter_graphs_left(self):
        self.assertEqual(self.read_and_write()[2], 0)

    @unittest.skipUnless(Path("/proc/self/task").is_dir(), "потоки процесса видны только в Linux")
    def test_no_threads_left(self):
        before, after, _ = self.read_and_write()
        self.assertLessEqual(after, before)


class FreePathTest(unittest.TestCase):
    def test_existing_transcript_not_overwritten(self):
        """transcribe --speakers: занятое имя расшифровки - следующее свободное (#42)."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "созвон.txt"
            self.assertEqual(free_path(path), path)
            path.write_text("")
            (Path(tmp) / "созвон-2.txt").write_text("")
            self.assertEqual(free_path(path), Path(tmp) / "созвон-3.txt")


class ReportTest(unittest.TestCase):
    def report(self, tty):
        stream = Stream(tty)
        report = Report(stream)
        report.INTERVAL_S = 0  # каждое обновление - на экран
        return stream, report

    def test_terminal_updates_in_place(self):
        """В терминале доля разобранного - на месте, стирается перед следующим этапом."""
        stream, report = self.report(True)
        report.stage("распознавание: 00:10:00 записи")
        report.part(60, 600)
        report.part(300, 600)
        report.stage("подавление эха")
        line = "#   00:05:00 из 00:10:00 (50%)"
        self.assertEqual(stream.getvalue(), "# распознавание: 00:10:00 записи\n"
                                            "\r#   00:01:00 из 00:10:00 (10%)"
                                            f"\r{line}"
                                            "\r" + " " * len(line) + "\r"
                                            "# подавление эха\n")

    def test_not_terminal_only_stages(self):
        """Агенту и в файл - только этапы, без строк с \\r."""
        stream, report = self.report(False)
        report.stage("распознавание: 00:10:00 записи")
        report.part(300, 600)
        report.clear()
        self.assertEqual(stream.getvalue(), "# распознавание: 00:10:00 записи\n")

    def test_phrases_report_progress(self):
        stream, report = self.report(True)
        samples = np.zeros(120 * stt.RATE, dtype=np.float32)
        segments = [(0.0, np.zeros(stt.RATE, dtype=np.float32)), (60.0, np.zeros(stt.RATE, dtype=np.float32))]
        with mock.patch.object(stt, "split", return_value=segments):
            found = transcribe.phrases(samples, lambda segment: "слово", report, "распознавание микрофона")
        self.assertEqual(found, [(0.0, 1.0, "слово"), (60.0, 61.0, "слово")])
        output = stream.getvalue()
        self.assertTrue(output.startswith("# распознавание микрофона: 00:02:00 записи\n"))
        self.assertIn("00:01:00 из 00:02:00 (50%)", output)
        self.assertTrue(output.endswith("\r"))  # строка хода стёрта: дальше - расшифровка
        self.assertEqual(report.line, "")

    def test_quiet_by_default(self):
        """Фоновый процесс (короткие файлы) ничего не пишет."""
        with mock.patch.object(stt, "split", return_value=[]), mock.patch("sys.stderr", Stream(True)) as err:
            transcribe.phrases(np.zeros(stt.RATE, dtype=np.float32), lambda segment: "")
        self.assertEqual(err.getvalue(), "")



class TranscribeTest(unittest.TestCase):
    """transcribe(): куда пишется результат и что остаётся при сбое (#139)."""

    def setUp(self):
        import os

        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)
        patcher = mock.patch.dict(os.environ, {"BORMO_MODELS": str(self.tmp / "models")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.audio = self.tmp / "звонок.wav"
        self.audio.write_bytes(b"")
        for name, value in [("in_server", None), ("lower_priority", None)]:
            patcher = mock.patch.object(transcribe, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(transcribe.stt, "Recognizer")
        self.recognizer = patcher.start()
        self.addCleanup(patcher.stop)

    def run_transcribe(self, out, phrases=((1.0, None, "привет"),)):
        stdout = io.StringIO()
        with mock.patch.object(transcribe, "labeled_phrases", return_value=list(phrases)) as labeled, \
                mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", io.StringIO()):
            transcribe.transcribe([self.audio], out=out)
        return stdout.getvalue(), labeled

    def test_unwritable_target_fails_before_recognition(self):
        with self.assertRaises(SystemExit) as error:
            self.run_transcribe(str(self.tmp / "нет" / "x.txt"))
        self.assertIn("не записать", str(error.exception))
        self.recognizer.assert_not_called()

    def test_text_in_stdout_and_file(self):
        out = self.tmp / "x.txt"
        text, _ = self.run_transcribe(str(out))
        self.assertEqual(text, "[00:00:01] привет\n")
        self.assertEqual(out.read_text(encoding="utf-8"), "[00:00:01] привет\n")

    def test_file_written_even_if_stdout_closed(self):
        """transcribe -o x.txt | head: stdout закрыт раньше конца - файл всё равно записан (#139)."""
        out = self.tmp / "x.txt"

        class Closed(io.StringIO):
            def write(self, text):
                raise BrokenPipeError

        with mock.patch.object(transcribe, "labeled_phrases", return_value=[(1.0, None, "привет")]), \
                mock.patch("sys.stdout", Closed()), mock.patch("sys.stderr", io.StringIO()), \
                self.assertRaises(BrokenPipeError):
            transcribe.transcribe([self.audio], out=str(out))
        self.assertEqual(out.read_text(encoding="utf-8"), "[00:00:01] привет\n")

    def test_failed_recognition_leaves_no_empty_file(self):
        out = self.tmp / "x.txt"
        with mock.patch.object(transcribe, "labeled_phrases", side_effect=SystemExit("сбой")), \
                mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            transcribe.transcribe([self.audio], out=str(out))
        self.assertFalse(out.exists())


class SaidTest(unittest.TestCase):
    """Подсказки агента во время записи - не реплики собеседника (#144)."""

    def test_playback_saved_with_record_and_dropped(self):
        import os
        import time

        from bormotograf.voice import playback

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}):
            now = time.time()
            (playback.state_dir() / "log").write_text(
                f"{now - 100} {now - 98} -\n"  # до записи
                f"{now + 10} {now + 13} -\n"  # подсказка во время записи
                f"{now + 20} {now + 22} laptop\n",  # на другой машине
                encoding="utf-8")
            target = Path(tmp) / "звонок.mkv"
            playback.save_said(target, now, now + 60)
            self.assertEqual([(round(a), round(b)) for a, b in playback.said_in(target)], [(10, 13)])

            heard = [(2.0, 4.0, "здравствуйте"), (10.4, 12.5, "подсказка агента"), (20.0, 21.0, "да")]

            def fake_phrases(samples, recognize, report, what):
                return heard if "собеседник" in what else []

            with mock.patch.object(audiofile, "decode", return_value=np.zeros(10, np.float32)), \
                    mock.patch.object(transcribe, "phrases", side_effect=fake_phrases), \
                    mock.patch.object(transcribe.echo, "cancel_echo", side_effect=lambda mic, out: mic), \
                    mock.patch.object(transcribe.echo, "drop_echo", return_value=[]) as drop:
                got = transcribe.by_tracks(target, [audiofile.MIC_TRACK, audiofile.THEM_TRACK], None, False, 0,
                                           "", "я", "собеседник", said=playback.said_in(target))
            self.assertEqual([t for _, _, t in got], ["здравствуйте", "да"])
            self.assertEqual(drop.call_args.args[1], heard)  # отсев эха микрофона - по всему, что звучало
            # запись по тому же пути перезаписали, подсказок в ней не было: прежние отметки - не её
            playback.save_said(target, now + 1000, now + 1060)
            self.assertEqual(playback.said_in(target), [])



if __name__ == "__main__":
    unittest.main()
