"""Отметка "сейчас играет" не глушит фразы навсегда, если процесс упал посреди фразы."""

import os
import tempfile
import time
import unittest
from unittest import mock

from bormotograf.commands import talk
from bormotograf.voice import playback


class PlayMarkTest(unittest.TestCase):
    def test_stale_mark_expires(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}):
            now = time.time()
            (playback.state_dir() / "now.1").write_text(f"{now - 100} {now - 90}")  # упал час назад
            (playback.state_dir() / "now.2").write_text(f"{now - 200}")  # старый вид, без конца
            (playback.state_dir() / "now.3").write_text(f"{now - 1} {now + 10}")  # играет сейчас
            self.assertFalse(playback.is_echo(now - 300, now - 250))
            self.assertTrue(playback.is_echo(now, now + 2))
            self.assertEqual(sorted(p.name for p in playback.state_dir().glob("now.*")), ["now.3"])  # просроченные удалены

    def test_broken_log_line_skipped(self):
        """Недописанная строка журнала ответов (сбой посреди записи) не ломает проверку каждой фразы."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}):
            now = time.time()
            (playback.state_dir() / "log").write_text(f"{now - 10} {now - 5}\n{now - 3}\ngarbage\n\n")
            self.assertTrue(playback.is_echo(now - 9, now - 6))
            self.assertFalse(playback.is_echo(now - 3, now - 1))

    def test_playback_on_other_host_is_not_echo(self):
        """Ответ звучал на другой машине (say --ssh): фразы этой машины - не его эхо (#136)."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}):
            now = time.time()
            (playback.state_dir() / "log").write_text(f"{now - 10} {now - 5} laptop\n{now - 30} {now - 25}\n")
            (playback.state_dir() / "now.1").write_text(f"{now - 1} {now + 10} laptop")
            self.assertFalse(playback.is_echo(now - 9, now - 6, None))
            self.assertTrue(playback.is_echo(now - 9, now - 6, "laptop"))
            self.assertFalse(playback.is_echo(now, now + 2, None))
            self.assertTrue(playback.is_echo(now, now + 2, "laptop"))
            self.assertTrue(playback.is_echo(now - 29, now - 26, None))  # без машины - эта
            self.assertFalse(playback.is_echo(now - 29, now - 26, "laptop"))
            self.assertTrue(playback.is_echo(now - 9, now - 6))  # машина не задана - любая

    def test_local_mark_readable_by_previous_version(self):
        """Ответ на этой машине пишется двумя числами: прежняя версия (фоновый процесс, занятый звонком)
        их читает (#136)."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}), \
                mock.patch.object(playback.audio, "play", return_value=False), \
                mock.patch("bormotograf.client.server.trim"):
            playback.play_marked([0.0] * 100, 100)
            playback.play_marked([0.0] * 100, 100, host="laptop")
            lines = (playback.state_dir() / "log").read_text().splitlines()
            self.assertEqual([len(line.split()) for line in lines], [2, 3])
            start, end = map(float, lines[0].split())  # разбор прежней версии
            self.assertLess(start, end)

    def test_queue_ticket_of_dead_process_ignored(self):
        """Отметка очереди say от убитого процесса не держит следующие say вечно."""
        import subprocess
        import sys

        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}):
            state = playback.state_dir()
            dead, mine, legacy, old = (state / f"queue.1.{gone.pid}", state / f"queue.2.{os.getpid()}",
                                       state / "queue.3", state / "queue.4")
            for ticket in (dead, mine, legacy, old):
                ticket.touch()
            os.utime(old, (time.time() - 2 * talk.QUEUE_STALE_S,) * 2)
            self.assertEqual([talk._waiting(t) for t in (dead, mine, legacy, old)], [False, True, True, False])
            self.assertFalse(talk._waiting(state / "queue.6"))  # нет файла


class SlowAnswerMarkTest(unittest.TestCase):
    def test_mark_lives_while_answer_still_plays(self):
        """По ssh на медленной сети ответ звучит дольше своей длины: отметка "сейчас играет"
        не истекает посреди ответа, и его эхо отсеивается (#224)."""
        seen = []

        def slow_play(*args):
            time.sleep(0.6)  # 0.01 с звука играют 0.6 с
            seen.append(playback.is_echo(time.time() - 0.1, time.time(), "laptop"))

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"BORMO_MODELS": tmp}), \
                mock.patch.object(playback, "MARK_SLACK_S", 0.2), mock.patch.object(playback, "MARK_KEEP_S", 0.05), \
                mock.patch.object(playback.audio, "play", side_effect=slow_play), mock.patch("bormotograf.client.server.trim"):
            playback.play_marked([0.0] * 100, 10000, host="laptop")
            self.assertEqual(list(playback.state_dir().glob("now.*")), [])  # доиграл - отметки нет
        self.assertEqual(seen, [True])


if __name__ == "__main__":
    unittest.main()
