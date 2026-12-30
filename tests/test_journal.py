"""Журнал звука источника: чтение для записи звонка. Чтение разбором на фразы - тесты Rust (journal/reader.rs)."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.commands import record
from bormotograf.core import models
from bormotograf.core.pcm import RATE
from bormotograf.system import journal
from tests import journalwriter
from tests.daemon import until


class JournalTest(unittest.TestCase):
    def test_notes_only_new(self):
        """Читатель получает сообщения, записанные при нём, каждое один раз."""
        with tempfile.TemporaryDirectory() as tmp:
            writer = journalwriter.Writer(tmp, "fake")
            writer.note("старое")
            reader = journal.Reader(tmp)
            self.assertEqual(reader.notes(), [])
            writer.note("выход сменился")
            writer.note("микрофон отключён")
            self.assertEqual(reader.notes(), ["выход сменился", "микрофон отключён"])
            self.assertEqual(reader.notes(), [])
            writer.close()

    def test_write_json_whole(self):
        """Читатель state.json никогда не видит файл пустым: запись - подменой."""
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            models.write_json(path, {"position": 0})
            stop, broken = threading.Event(), []

            def writer():
                for i in range(1, 400):
                    models.write_json(path, {"position": i * 1000})
                stop.set()

            thread = threading.Thread(target=writer)
            thread.start()
            while not stop.is_set():
                try:
                    json.loads(path.read_text(encoding="utf-8"))
                except ValueError as error:
                    broken.append(error)
                except OSError:
                    pass  # Windows: файл в момент подмены
            thread.join()
            self.assertEqual(broken, [])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"position": 399000})
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["state.json"])

    def test_write_json_from_two_threads(self):
        """state.json пишут поток источника и поток фраз: у каждого свой временный файл."""
        import json

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            models.write_json(path, {"position": 0})
            errors, done = [], threading.Event()

            def writer(base):
                try:
                    for i in range(300):
                        models.write_json(path, {"position": base + i})
                except OSError as error:  # при общем временном файле - FileNotFoundError у одного из потоков
                    errors.append(error)

            def reader():
                while not done.is_set():
                    try:
                        json.loads(path.read_text(encoding="utf-8"))
                    except ValueError as error:
                        errors.append(error)
                    except OSError:
                        pass  # Windows: файл в момент подмены

            threads = [threading.Thread(target=writer, args=(base,)) for base in (0, 10 ** 6)]
            watching = threading.Thread(target=reader)
            watching.start()
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            done.set()
            watching.join()
            self.assertEqual(errors, [])

    def test_sound_and_deleted_segment(self):
        """Звук читается целиком, отставший читатель перескакивает к тому, что ещё хранится."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(journal, "SEGMENT_S", 1), \
                mock.patch.object(journal, "KEEP_SEGMENTS", 2):
            writer = journalwriter.Writer(tmp, "тест")
            sound = np.linspace(-0.5, 0.5, 5 * RATE, dtype=np.float32)
            writer.write(sound[:RATE // 2])
            reader = journal.Reader(tmp)
            np.testing.assert_allclose(reader.read(RATE), sound[:RATE // 2], atol=1e-3)
            for begin in range(RATE // 2, len(sound), RATE // 10):
                writer.write(sound[begin:begin + RATE // 10])
            np.testing.assert_allclose(reader.read(5 * RATE), sound[3 * RATE:], atol=1e-3)
            self.assertEqual((reader.position, reader.info()["name"], reader.ended()), (len(sound), "тест", False))
            writer.close()
            self.assertTrue(reader.ended())


class Track:
    """Дорожка записи вместо ffmpeg: копит звук."""

    def __init__(self):
        self.data = b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def sendall(self, data):
        self.data += data

    def sound(self):
        return np.frombuffer(self.data, dtype="<f4")


class RecordingTest(unittest.TestCase):
    """Запись звонка из журнала фонового процесса."""

    def feed(self, begin, path):
        """Дорожка записи, начатой в момент begin."""
        track = Track()
        with mock.patch.object(record.JournalFeeder, "wall", begin, create=True), \
                mock.patch.object(record.Feeder, "started", None):
            feeder = record.JournalFeeder(path, None, track)
            try:
                until(lambda: len(track.sound()) >= RATE, 5)
            finally:
                feeder.close()
        return track.sound()

    def test_starts_from_its_moment(self):
        """Звук до начала записи не попадает в неё, а журнал моложе записи дополняется тишиной."""
        with tempfile.TemporaryDirectory() as tmp:
            writer, start = journalwriter.Writer(tmp, "тест", record.RATE), 1000.0
            sound = np.linspace(-0.5, 0.5, 3 * record.RATE, dtype=np.float32)
            step = record.RATE // 10
            for begin in range(0, len(sound), step):
                writer.write(sound[begin:begin + step], start + (begin + step) / record.RATE)
            late = self.feed(start + 1, Path(tmp))
            np.testing.assert_allclose(late[:RATE], sound[record.RATE:record.RATE + RATE], atol=1e-3)
            early = self.feed(start - 0.25, Path(tmp))
            silence = record.RATE // 4
            self.assertFalse(early[:silence].any())
            np.testing.assert_allclose(early[silence:RATE], sound[:RATE - silence], atol=1e-3)
            writer.close()


if __name__ == "__main__":
    unittest.main()
