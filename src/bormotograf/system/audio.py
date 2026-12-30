"""Звук: выбор устройств, запись потока кадрами, воспроизведение.

Устройства, запись и воспроизведение - помощник bormotograf (native.py, #232):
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

import contextlib
import json
import subprocess
import sys
import threading
from dataclasses import dataclass

import numpy as np

from ..core import helper
from ..core.pcm import FRAME, RATE

MACOS_DOC = "https://mbutov.github.io/bormotograf/#live-macos"
DEVICES_TIMEOUT_S = 15
NO_ANSWER = f"звуковая система не ответила за {DEVICES_TIMEOUT_S} с"
STOP_POLL_S = 0.05
PLAY_BUFFER_S = 0.2  # перебили: звук на этой машине смолкает не позже (буфер устройства выбрасывается)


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


def remembered():
    """Устройства, запомненные `bormo devices --mic/--speaker` (#169): {"mic": ..., "speaker": ...}."""
    from ..core.config import load_config

    saved = load_config().get("devices")
    return saved if isinstance(saved, dict) else {}


def remember(mic=None, speaker_=None, reset=False):
    """Запомнить устройства по умолчанию (имя найденного устройства) или забыть их; строки итога."""
    from ..core.config import load_config, save_config

    config = load_config()
    saved = {} if reset else dict(config.get("devices") or {})
    lines = []
    if mic:
        saved["mic"] = microphone(mic).name
        lines.append(f"микрофон по умолчанию: {saved['mic']}")
    if speaker_:
        saved["speaker"] = speaker(speaker_).name
        lines.append(f"выход по умолчанию: {saved['speaker']}")
    if saved:
        config["devices"] = saved
    else:
        config.pop("devices", None)
    save_config(config)
    if reset:
        lines.insert(0, "запомненные устройства забыты: по умолчанию - как в системе")
    return lines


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


def frames(device, stop, rate=RATE, block=FRAME, raw=False):
    """Кадры по 30 мс (float32, моно, по умолчанию 16 кГц), пока не выставлен stop.

    raw - микрофон Windows без обработки драйвера (шумоподавление глушит начала фраз).
    """
    with device.recorder(samplerate=rate, raw=raw) as rec:
        while not stop.is_set():
            data = rec.record(numframes=block)
            yield np.ascontiguousarray(data[:, 0] if data.ndim == 2 else data, dtype=np.float32)


def failure(error):
    """Причина отказа захвата для сообщения пользователю.

    Захват в своём потоке ловит её сам: SystemExit помощника (устройство отказало) поток Python
    глотает молча (#248).
    """
    return str(error) if isinstance(error, SystemExit) else f"{type(error).__name__}: {error}"


def ssh_frames(host, stop, output=False, rate=RATE, block=FRAME):
    """Кадры с микрофона другой машины по ssh (Linux, PulseAudio/PipeWire там): пишет помощник
    bormotograf на той машине (remote.py, #224).

    output - то, что играет на её выходе по умолчанию (monitor-источник).
    """
    from . import remote

    for frame, _ in remote.frames(host, stop, output=output, rate=rate, block=block):
        yield frame


def play(audio, rate, spec=None, host=None, stop=None, on_start=None, marked=False, mute_mic=False, mic=None,
         on_note=None):
    """Проигрывает float32-звук здесь или на другой машине по ssh: `bormotograf answer`
    (native/.../answer/mod.rs).

    stop - событие: выставлено - замолчать (пользователь перебил агента).
    True - замолчал по stop, не доиграв.
    on_start(t) - один раз: когда (по часам этой машины) звук начинает звучать.
    marked - отметить, что ответ звучит: по отметкам отсеивается его эхо (playback.py).
    mute_mic - пока звучит, микрофон mic той же машины выключен в системе; не вышло - причина
    в on_note(text), а звук играет.
    """
    from . import remote

    sound = np.asarray(audio, dtype="<f4")
    command = [str(helper.required()), "answer", "--rate", str(int(rate)), "--samples", str(len(sound))]
    if host:
        command += ["--ssh", host, "--helper", remote.helper(host)]
    elif spec:
        command += ["--speaker", spec]
    if marked:
        command.append("--marked")
    if mute_mic:
        command += ["--mute-mic", *(["--mic", mic] if mic else [])]
    answer, done = {}, threading.Event()
    # stderr - общий: в нём помощник скажет, чего ждёт звук, который не начинается (#255)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        feeder = threading.Thread(target=_feed, args=(process.stdin, sound.tobytes(), stop, done), daemon=True)
        feeder.start()
        try:
            for line in process.stdout:
                answer = json.loads(line)
                if "start" in answer and on_start:
                    on_start(answer["start"])
                if "note" in answer and on_note:
                    on_note(answer["note"])
        finally:
            done.set()
            feeder.join()
    if "played" in answer:
        return not answer["played"]
    raise SystemExit(answer.get("failed") or helper.error(b"", process.returncode))


def _feed(stdin, sound, stop, done):
    """Звук - помощнику; stdin закрыть, когда он закончил (done) или пора замолчать (stop)."""
    with contextlib.suppress(OSError):  # помощник вышел раньше: почему - скажет его ответ
        stdin.write(sound)
        stdin.flush()
        while not done.wait(STOP_POLL_S) and not (stop and stop.is_set()):
            pass
    with contextlib.suppress(OSError):
        stdin.close()


def list_devices():
    found = devices()
    print("Выходы (--speaker):")
    for d in found.outputs:
        print(f"  {d.name}  [{d.id}]")
    print("Входы (--mic):")
    for d in found.microphones:
        print(f"  {d.name}  [{d.id}]")
    if not found.microphones:
        print("  нет")
    mic = f"'{microphone().name}'" if found.microphones else "- нет"
    print(f"По умолчанию: выход '{speaker().name}', вход {mic}")
    saved = remembered()
    if saved:
        print("Запомнено (bormo devices --mic/--speaker, забыть - --reset): "
              + ", ".join(f"{'вход' if k == 'mic' else 'выход'} '{v}'" for k, v in saved.items()))
    if sys.platform == "darwin":
        from . import native

        if native.tap_supported():
            print("macOS: звук звонка - весь звук выхода, без BlackHole (помощник bormotograf, process tap)")
        else:
            print(f"macOS: для расшифровки звонка нужен BlackHole: {MACOS_DOC}")
