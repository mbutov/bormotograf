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
На Linux по умолчанию берётся вход, парный выходу по умолчанию (гарнитура),
а не системный микрофон по умолчанию: им часто оказывается веб-камера.
"""

import json
import os
import subprocess
import sys
import threading
from dataclasses import dataclass, replace

import numpy as np

from ..core.pcm import FRAME, RATE

MACOS_DOC = "https://mbutov.github.io/bormotograf/#live-macos"
# начало строки знает client.server.Relay: из журнала фонового процесса она попадает в терминал
MIC_PROMPT = "# macOS ждёт ответа на запрос доступа к микрофону"
DEVICES_TIMEOUT_S = 15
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
    from . import native

    helper = native.path()
    if helper is None:
        raise SystemExit(native.NO_HELPER)
    try:
        result = subprocess.run([str(helper), "devices"], capture_output=True, timeout=DEVICES_TIMEOUT_S,
                                check=False)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"звуковая система не ответила за {DEVICES_TIMEOUT_S} с") from None
    if result.returncode:
        raise SystemExit(native.helper_error(result.stderr, result.returncode))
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


def _match(found, spec, kind):
    spec = spec.lower()
    for device in found:
        if spec in device.id.lower() or spec in device.name.lower():
            return device
    names = "\n  ".join(f"{d.name} ({d.id})" for d in found)
    raise SystemExit(f"нет устройства '{spec}' среди {kind}:\n  {names}")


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


def _speaker_spec(spec):
    """Выход, выбранный явно: ключом, BORMO_SPEAKER или запомненный; None - по умолчанию."""
    return spec or os.environ.get("BORMO_SPEAKER") or remembered().get("speaker")


def speaker(spec=None, found=None):
    """Выход по части имени или id, иначе - из BORMO_SPEAKER, запомненный, по умолчанию."""
    found = found or devices()
    spec = _speaker_spec(spec)
    if spec:
        return _match(found.outputs, spec, "выходов")
    if not found.outputs:
        raise SystemExit("нет выхода звука: подключите наушники или колонки (bormo devices - список выходов)")
    return next((d for d in found.outputs if d.id == found.default_output), found.outputs[0])


def microphone(spec=None, found=None):
    """Микрофон по части имени или id, иначе - из BORMO_MIC, запомненный, по умолчанию."""
    found = found or devices()
    spec = spec or os.environ.get("BORMO_MIC") or remembered().get("mic")
    mics = found.microphones
    if spec:
        # сначала настоящие входы: PulseAudio отдаёт монитор выхода раньше входа той же карты,
        # и "--mic Built-in" выбирал звук выхода вместо микрофона (#129); монитор - только по
        # имени, которое есть лишь у него
        try:
            return _match(mics, spec, "входов")
        except SystemExit:
            return _match(found.inputs, spec, "входов")
    if not mics:
        raise SystemExit("нет микрофона: подключите микрофон или гарнитуру (bormo devices - список входов)")
    out = found.default_output or ""
    if out.startswith("alsa_output."):
        pair = out.replace("alsa_output.", "alsa_input.", 1)
        for mic in mics:
            if mic.id == pair:
                return mic
    # macOS без входа по умолчанию - первый вход
    return next((d for d in mics if d.id == found.default_input), mics[0])


def loopback(spec=None):
    """Звук, который играет на выходе (собеседник в звонке).

    Linux: выход не выбран явно - запись идёт за выходом по умолчанию (подключили гарнитуру
    посреди звонка); выбран - остаётся на нём.
    """
    found = devices()
    out = speaker(spec, found)
    if sys.platform == "darwin":
        from . import native

        # у виртуального устройства (BlackHole) вход - то же устройство: если звук выведен на него - с него
        for mic in found.inputs:
            if mic.id == out.id:
                return mic
        if native.tap_supported():  # macOS 14.2+: весь звук выхода, без BlackHole
            return native.TapDevice()
    for mic in found.inputs:
        # Linux: <выход>.monitor; Windows: тот же id, что у выхода
        if mic.isloopback and mic.id in (out.id, out.id + ".monitor"):
            follow = sys.platform.startswith("linux") and not _speaker_spec(spec)
            return replace(mic, follow_default=follow)
    raise SystemExit(
        f"у выхода '{out.name}' нет loopback-записи; на macOS старше 14.2 поставьте BlackHole "
        f"и выведите звук звонка через него: {MACOS_DOC}"
    )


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


def play(audio, rate, spec=None, host=None, stop=None, on_start=None):
    """Проигрывает float32-звук здесь или на другой машине по ssh.

    stop - событие: выставлено - замолчать (пользователь перебил агента).
    True - замолчал по stop, не доиграв.
    on_start(t) - один раз: когда (по часам этой машины) звук начинает звучать.
    """
    from . import remote

    if host:  # ответ кусками через помощника на той машине (#224)
        return remote.play(audio, rate, host, stop, on_start)
    from . import native

    helper = native.path()
    if helper is None:
        raise SystemExit(native.NO_HELPER)
    found = devices()
    out = speaker(spec, found)
    samples = (np.clip(np.asarray(audio, dtype=np.float32), -1, 1) * 32767).astype(np.int16)
    command = [str(helper), "play", "--rate", str(int(rate)), "--device", out.id]
    return remote.play_with(command, samples, int(rate), f"выход {out.name}", stop or threading.Event(), on_start,
                            waiting=_mic_prompt(out, found))



def _mic_prompt(out, found):
    """Чего ждёт воспроизведение, если звук не начинается; None - причина неизвестна.

    macOS: на устройстве, у которого есть и вход (USB-гарнитура, BlackHole), система спрашивает доступ
    к микрофону и у того, кто только играет, и до ответа держит открытие выхода (#255).
    """
    if sys.platform != "darwin" or all(d.id != out.id for d in found.microphones):
        return None
    return (f"{MIC_PROMPT}: у выхода '{out.name}' есть микрофон. Ответьте в окне запроса на экране, "
            "без ответа звук не начнётся")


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
    mic = f"'{microphone(found=found).name}'" if found.microphones else "- нет"
    print(f"По умолчанию: выход '{speaker(found=found).name}', вход {mic}")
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
