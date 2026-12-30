"""bormo check: вся проверка на подменных устройствах. Эхо и советы - command/check.rs."""

import unittest

import numpy as np

from tests.bormo import Bormo
from tests.daemon import R, available
from tests.signals import bursts


@unittest.skipUnless(available(), "нет помощника с подменёнными устройствами")
class CheckTest(unittest.TestCase):
    def test_reply_heard(self):
        """Пользователь говорит весь срок: ответ распознан, фразы в микрофоне нет - наушники."""
        bormo = Bormo(self, bursts(list(np.arange(6.0, 28.0, 2.0)), 30.0))
        said = bormo.ok("check")
        self.assertIn("микрофон: Гарнитура", said)
        self.assertIn("выход: Динамики", said)
        self.assertRegex(said, r'ответ: "фраза \d')
        self.assertGreater(bormo.played(), 0)

    def test_microphone_off(self):
        """И без общего фонового процесса."""
        bormo = Bormo(self, np.zeros(40 * R, np.float32), BORMO_NO_SERVER="1")
        self.assertIn("выключен", bormo.ok("check"))
        bormo.assert_nothing_left()


if __name__ == "__main__":
    unittest.main()
