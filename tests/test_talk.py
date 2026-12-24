"""bormo chat: печать фраз фонового процесса и слушание без него."""

import io
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np

from bormotograf.commands import talk
from bormotograf.voice import stt


class PrintEventsTest(unittest.TestCase):
    def test_phrases_printed_and_written_error_raised(self):
        events = [{"speech": True}, {"t": 0.0, "text": "привет"}, {"error": "микрофон пропал"}]
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err, mock.patch.object(talk.procs, "stop_on_term"):
            path = Path(tmp) / "chat.txt"
            with self.assertRaises(SystemExit) as e:
                talk._print_events("гарнитура", events, path)
            self.assertIn("привет", path.read_text(encoding="utf-8"))
        self.assertEqual(e.exception.code, "микрофон пропал")
        self.assertIn("] привет", out.getvalue())
        self.assertIn("# слушаю: гарнитура", err.getvalue())
        self.assertIn(talk.SPEECH_MARKS[True], err.getvalue())


class LivePrintTest(unittest.TestCase):
    def test_labels_from_sources(self):
        from bormotograf.commands import live

        events = [{"t": 0.0, "who": "out", "text": "добрый день"}, {"t": 1.0, "who": "mic", "text": "привет"}]
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(live.procs, "stop_on_term"):
            live._print_events({"mic": "гарнитура"}, events, {"mic": "я", "out": "Иван"}, None)
        self.assertRegex(out.getvalue(), r"\[\d\d:\d\d:\d\d Иван\] добрый день\n\[\d\d:\d\d:\d\d я\] привет")
        self.assertIn("# я: гарнитура", err.getvalue())


class ListenerTest(unittest.TestCase):
    def test_phrases_cut_until_source_ends(self):
        """Без фонового процесса: звук нарезан на фразы, источник кончился - фразы отданы все."""
        rng = np.random.default_rng(1)
        signal = rng.normal(0, 0.0005, 4 * stt.RATE).astype(np.float32)
        signal[stt.RATE:2 * stt.RATE] += (rng.normal(0, 0.2, stt.RATE)).astype(np.float32)
        frames = [signal[i:i + stt.FRAME] for i in range(0, len(signal) - stt.FRAME + 1, stt.FRAME)]
        listener = talk._Listener(None, "laptop", ("nogain",), speech=False)
        with mock.patch.object(talk.audio, "ssh_frames", return_value=iter(frames)):
            worker = threading.Thread(target=listener.capture)
            worker.start()
            found = list(listener.phrases())
            worker.join(5)
        self.assertEqual(len(found), 1)
        self.assertGreater(len(found[0][1]), 0.5 * stt.RATE)


if __name__ == "__main__":
    unittest.main()
