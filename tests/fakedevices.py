"""Подменённые устройства помощника bormotograf (#232): `BORMOTOGRAF_FAKE_DEVICES`.

Помощник берёт перечень из devices.json, звук входов - из файлов (float32,
48 кГц, моно), сыгранное пишет в played-<id>.f32. Тесты идут через настоящий
протокол bormo и помощника, без звуковых устройств (native/src/fake.rs).
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

import numpy as np

ENV = "BORMOTOGRAF_FAKE_DEVICES"
FILE_RATE = 48000


def supported(command):
    """Команда (помощник или bormo) видит подменённые устройства: старая сборка - нет, тесты пропускаются.

    command - запуск без подкоманды, например [путь к помощнику] или [bormo].
    """
    if not command:
        return False
    with tempfile.TemporaryDirectory() as tmp:
        FakeDevices([("probe-out", "Проба")], [], directory=tmp).write()
        # свой каталог настроек: устройства, запомненные на этой машине, среди подменённых не найдутся
        env = {**os.environ, ENV: tmp, "XDG_CONFIG_HOME": tmp}
        for name in ("BORMO_MIC", "BORMO_SPEAKER"):
            env.pop(name, None)
        try:
            result = subprocess.run([*map(str, command), "devices"], capture_output=True, env=env, timeout=60,
                                    check=False)
        except (OSError, subprocess.TimeoutExpired):
            return False
    return result.returncode == 0 and b"probe-out" in result.stdout


class FakeDevices:
    """Каталог подменённых устройств.

    outputs - [(id, имя)], inputs - [(id, имя)] или [(id, имя, {"loopback": ..., "fail_after": ...,
    "raw": ..., "hangs": ..., "stall": ...})]; звук входа - sound(id, отсчёты 48 кГц).
    start - когда звук начался для всех входов (время Unix): общие часы, как в комнате.
    """

    start = None
    plays_at = None  # выход открывается не раньше: ответ звучит в известный момент

    def __init__(self, outputs, inputs, default_output=None, default_input=None, directory=None):
        self._tmp = None if directory else tempfile.TemporaryDirectory()
        self.path = Path(directory or self._tmp.name)
        self.outputs = [{"id": i, "name": n} for i, n in outputs]
        self.inputs = []
        for item in inputs:
            extra = item[2] if len(item) > 2 else {}
            self.inputs.append({"id": item[0], "name": item[1], "loopback": False, **extra})
        self.default_output = default_output if default_output is not None else (
            self.outputs[0]["id"] if self.outputs else None)
        mics = [i for i in self.inputs if not i["loopback"]]
        self.default_input = default_input if default_input is not None else (mics[0]["id"] if mics else None)

    def sound(self, device_id, samples):
        """Звук входа device_id: отсчёты float32 48 кГц, затем тишина."""
        name = f"in-{len(list(self.path.glob('in-*.f32')))}.f32"
        np.asarray(samples, dtype="<f4").tofile(self.path / name)
        for item in self.inputs:
            if item["id"] == device_id:
                item["file"] = name
        self.write()

    def write(self):
        data = {"outputs": self.outputs, "inputs": self.inputs, "default_output": self.default_output,
                "default_input": self.default_input, "start": self.start,
                "plays_at": self.plays_at}
        (self.path / "devices.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return self

    @property
    def env(self):
        return {ENV: str(self.path)}

    def played(self, device_id):
        """Сыгранное на выходе device_id: float32, частота - та, что у play."""
        path = self.path / f"played-{device_id}.f32"
        return np.fromfile(path, dtype="<f4") if path.exists() else np.zeros(0, np.float32)

    def control(self, device_id, **state):
        """Выключатель и громкость входа: muted, volume, fail - какие действия по разу не выйдут."""
        self._controls(device_id).write_text(json.dumps(state), encoding="utf-8")

    def controls(self, device_id):
        """То же сейчас; done - что с ними делали."""
        return json.loads(self._controls(device_id).read_text(encoding="utf-8"))

    def _controls(self, device_id):
        return self.path / f"input-{device_id}.json"

    def cleanup(self):
        if self._tmp:
            self._tmp.cleanup()
