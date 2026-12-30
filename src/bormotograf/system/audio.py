"""Звук: выбор устройств.

Устройства перечисляет помощник bormotograf (native.py, #232):
PulseAudio/PipeWire в Linux, WASAPI в Windows, Core Audio в macOS. Перечень
(`bormotograf devices`) берётся при каждом выборе: подключили гарнитуру - она
видна сразу. Имена и id - как в звуковой системе (и как у soundcard до #232),
запомненные устройства переживают обновление.

Звук звонка (то, что слышно в наушниках) пишется со звука выхода: монитор
выхода в Linux, loopback выхода в Windows; в macOS 14.2+ его пишет помощник
(process tap), в более старой нужен BlackHole (см. документацию, раздел
"Расшифровка звонка" - macOS).

Устройства задаются частью имени или id: --mic/BORMO_MIC, --speaker/BORMO_SPEAKER.
Какое взять, решает помощник (`bormotograf device`, native/.../choose.rs).
"""

import json
import subprocess
from dataclasses import dataclass

from ..core import helper

DEVICES_TIMEOUT_S = 15
NO_ANSWER = f"звуковая система не ответила за {DEVICES_TIMEOUT_S} с"


@dataclass(frozen=True)
class Device:
    """Вход или выход звука: имя и id - как в звуковой системе.

    isloopback - вход, который пишет звук выхода (монитор PulseAudio, loopback WASAPI).
    follow_default - это звук выхода по умолчанию: сменится он - писать звук нового (Linux, #247).
    """

    id: str
    name: str
    isloopback: bool = False
    follow_default: bool = False

    def recorder(self, samplerate, channels=1, blocksize=None, raw=False):
        """Запись входа: record(numframes) - массив (кадры, 1) float32.

        raw - микрофон Windows без обработки драйвера (шумоподавление глушит начала фраз).
        """
        from . import native

        if channels != 1:
            raise ValueError("помощник пишет только моно")
        return native.mic_recorder(self, samplerate, raw)


@dataclass(frozen=True)
class Devices:
    """Устройства этой машины (`bormotograf devices`)."""

    outputs: tuple
    inputs: tuple  # с мониторами и loopback выходов
    default_output: str | None
    default_input: str | None

    @property
    def microphones(self):
        """Настоящие входы, без звука выходов."""
        return tuple(d for d in self.inputs if not d.isloopback)


def devices():
    """Перечень устройств от помощника; нет звукового сервера и т.п. - SystemExit с его причиной."""
    try:
        result = subprocess.run([str(helper.required()), "devices"], capture_output=True, timeout=DEVICES_TIMEOUT_S,
                                check=False)
    except subprocess.TimeoutExpired:
        raise SystemExit(NO_ANSWER) from None
    if result.returncode:
        raise SystemExit(helper.error(result.stderr, result.returncode))
    return parse_devices(result.stdout)


def parse_devices(text):
    """JSON `bormotograf devices` -> Devices."""
    data = json.loads(text)
    return Devices(
        outputs=tuple(Device(str(d["id"]), d["name"]) for d in data["outputs"]),
        inputs=tuple(Device(str(d["id"]), d["name"], bool(d.get("loopback"))) for d in data["inputs"]),
        default_output=data.get("default_output"),
        default_input=data.get("default_input"),
    )


def _chosen(kind, spec):
    """Ответ `bormotograf device`: какое устройство взять (native/.../choose.rs)."""
    try:
        return helper.ask("device", kind, *([spec] if spec else ()), timeout=DEVICES_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise SystemExit(NO_ANSWER) from None


def speaker(spec=None):
    """Выход по части имени или id, иначе - из BORMO_SPEAKER, запомненный, по умолчанию."""
    found = _chosen("speaker", spec)
    return Device(found["id"], found["name"])


def microphone(spec=None):
    """Микрофон по части имени или id, иначе - из BORMO_MIC, запомненный, по умолчанию."""
    found = _chosen("mic", spec)
    return Device(found["id"], found["name"], found["loopback"])


def loopback(spec=None):
    """Звук, который играет на выходе (собеседник в звонке).

    Linux: выход не выбран явно - запись идёт за выходом по умолчанию (подключили гарнитуру
    посреди звонка); выбран - остаётся на нём.
    """
    found = _chosen("loopback", spec)
    if found.get("tap"):  # macOS 14.2+: весь звук выхода, без BlackHole
        from . import native

        return native.TapDevice()
    return Device(found["id"], found["name"], found["loopback"], found["follow_default"])
