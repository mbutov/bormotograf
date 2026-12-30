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
    """Чтение файла и say -o не оставляют потоков: при PyAV в фоновом процессе копились сотни
    потоков и гигабайт (#215), теперь файлы читает и пишет помощник (#232)."""

    @staticmethod
    def threads():
        return len(list(Path("/proc/self/task").iterdir()))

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
        finally:
            gc.enable()
        return before, after

    @unittest.skipUnless(Path("/proc/self/task").is_dir(), "потоки процесса видны только в Linux")
    def test_no_threads_left(self):
        before, after = self.read_and_write()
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

    def test_unknown_length(self):
        stream, report = self.report(True)
        report.part(60, 0)
        self.assertEqual(stream.getvalue(), "\r#   00:01:00")

    def test_note_over_progress(self):
        """Файл оборван: предупреждение - отдельной строкой, а не поверх хода работы."""
        stream, report = self.report(True)
        report.part(60, 600)
        report.note("файл оборван")
        self.assertTrue(stream.getvalue().endswith(" \r# файл оборван\n"))

    def test_background_process_only_warns(self):
        """Фоновый процесс (короткие файлы) пишет в журнал только предупреждения."""
        with mock.patch("sys.stderr", Stream(True)) as err:
            transcribe.QUIET.stage("распознавание")
            transcribe.QUIET.part(1, 2)
            transcribe.QUIET.note("файл оборван")
        self.assertEqual(err.getvalue(), "# файл оборван\n")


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


class Heard:
    """Распознаватель, который слышит в файле заданные фразы."""

    def __init__(self, *found):
        self.found = found

    def file(self, path, report, said=()):
        self.asked = (path, said)
        return list(self.found)


class LabelTest(unittest.TestCase):
    """Кто говорит: в записи звонка - по дорожке, в других файлах - по голосам или без подписи."""

    CALL = Heard((0.5, 1.0, "алло", "out"), (1.5, 2.0, "привет", "mic"), (3.0, 4.0, "как дела", "out"))

    def test_call(self):
        found = transcribe.labeled_phrases("звонок.mkv", self.CALL, me="Ира", them="Олег", said=[(9.0, 9.5)])
        self.assertEqual(found, [(0.5, "Олег", "алло"), (1.5, "Ира", "привет"), (3.0, "Олег", "как дела")])
        self.assertEqual(self.CALL.asked, ("звонок.mkv", [(9.0, 9.5)]))

    def test_other_file(self):
        found = transcribe.labeled_phrases("встреча.mp3", Heard((0.5, 1.0, "алло", None)))
        self.assertEqual(found, [(0.5, None, "алло")])

    def test_speakers_only_on_their_track(self):
        def label(phrases, samples, key, speakers):
            self.assertEqual((phrases, samples, key, speakers),
                             ([(0.5, 1.0, "алло"), (3.0, 4.0, "как дела")], "звук", "ключ", 2))
            return [(0.5, "Говорящий 1", "алло"), (3.0, "Говорящий 2", "как дела")]

        with mock.patch.object(audiofile, "voices", return_value="звук"), \
                mock.patch("bormotograf.voice.speakers.label", side_effect=label):
            found = transcribe.labeled_phrases("звонок.mkv", self.CALL, speakers=True, num_speakers=2, key="ключ")
        self.assertEqual([who for _, who, _ in found], ["Говорящий 1", "я", "Говорящий 2"])

    def test_track_for_voices(self):
        golden = Path(__file__).parent / "golden" / "audio"
        them = audiofile.decode(golden / "call.mka", 1)
        np.testing.assert_array_equal(audiofile.voices(golden / "call.mka"), them)
        np.testing.assert_array_equal(audiofile.voices(golden / "two-tracks.mka"),
                                      audiofile.load(golden / "two-tracks.mka"))


class SaidTest(unittest.TestCase):
    """Подсказки агента во время записи - не реплики собеседника (#144)."""

    def test_playback_saved_with_record(self):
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

            # запись по тому же пути перезаписали, подсказок в ней не было: прежние отметки - не её
            playback.save_said(target, now + 1000, now + 1060)
            self.assertEqual(playback.said_in(target), [])



if __name__ == "__main__":
    unittest.main()
