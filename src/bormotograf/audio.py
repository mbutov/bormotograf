"""Звук: выбор устройств, запись потока кадрами, воспроизведение.

Работает через soundcard: PulseAudio/PipeWire на Linux, WASAPI на Windows,
CoreAudio на macOS. Звук звонка (то, что слышно в наушниках) пишется с
loopback-устройства выхода; на macOS его нет - нужен BlackHole (см. README).

Устройства задаются частью имени или id: --mic/BORMO_MIC, --speaker/BORMO_SPEAKER.
На Linux по умолчанию берётся вход, парный выходу по умолчанию (гарнитура),
а не системный микрофон по умолчанию: им часто оказывается веб-камера.
"""

import os
import subprocess
import sys

import numpy as np

from .stt import FRAME, RATE


def _sc():
    import warnings

    import soundcard

    # macOS: soundcard предупреждает при каждом include_loopback - звук выхода там с BlackHole
    warnings.filterwarnings("ignore", message="macOS does not support loopback")
    return soundcard


def _id(device):
    """id устройства строкой: в PulseAudio и WASAPI - строка, в CoreAudio (macOS) - число."""
    return str(device.id)


def _match(devices, spec, kind):
    spec = spec.lower()
    for device in devices:
        if spec in _id(device).lower() or spec in device.name.lower():
            return device
    names = "\n  ".join(f"{d.name} ({d.id})" for d in devices)
    raise SystemExit(f"нет устройства '{spec}' среди {kind}:\n  {names}")


def speaker(spec=None):
    sc = _sc()
    spec = spec or os.environ.get("BORMO_SPEAKER")
    return _match(sc.all_speakers(), spec, "выходов") if spec else sc.default_speaker()


def microphone(spec=None):
    sc = _sc()
    spec = spec or os.environ.get("BORMO_MIC")
    mics = sc.all_microphones()
    if spec:
        return _match(sc.all_microphones(include_loopback=True), spec, "входов")
    if not mics:
        raise SystemExit("нет микрофона: подключите микрофон или гарнитуру (bormo devices - список входов)")
    out = _id(sc.default_speaker())
    if out.startswith("alsa_output."):
        pair = out.replace("alsa_output.", "alsa_input.", 1)
        for mic in mics:
            if _id(mic) == pair:
                return mic
    try:
        return sc.default_microphone()
    except Exception:  # noqa: BLE001 - macOS без входа по умолчанию: AssertionError CoreAudio
        return mics[0]


def loopback(spec=None):
    """Звук, который играет на выходе (собеседник в звонке)."""
    sc = _sc()
    out = speaker(spec)
    if sys.platform == "darwin":
        # macOS не пишет звук выхода; у виртуального устройства (BlackHole) вход - то же устройство
        for mic in sc.all_microphones():
            if _id(mic) == _id(out):
                return mic
    for mic in sc.all_microphones(include_loopback=True):
        # Linux: <выход>.monitor; Windows: тот же id, что у выхода
        if mic.isloopback and _id(mic) in (_id(out), _id(out) + ".monitor"):
            return mic
    else:
        raise SystemExit(
            f"у выхода '{out.name}' нет loopback-записи; на macOS поставьте BlackHole "
            "и выведите звук звонка через него (см. README)"
        )


MAC_MAX_BLOCK = 512  # CoreAudio (soundcard в macOS): буфер устройства не больше 512 кадров


def device_block(block):
    """Буфер устройства для записи: в macOS не больше 512 кадров; кадр нужной длины собирает record()."""
    return min(block, MAC_MAX_BLOCK) if sys.platform == "darwin" else block


def frames(device, stop, rate=RATE, block=FRAME):
    """Кадры по 30 мс (float32, моно, по умолчанию 16 кГц), пока не выставлен stop."""
    with device.recorder(samplerate=rate, channels=1, blocksize=device_block(block)) as rec:
        while not stop.is_set():
            data = rec.record(numframes=block)
            yield np.ascontiguousarray(data[:, 0] if data.ndim == 2 else data, dtype=np.float32)


def ssh_frames(host, stop, output=False, rate=RATE, block=FRAME):
    """Кадры с микрофона другой машины по ssh (Linux, PulseAudio/PipeWire там).

    output - то, что играет на её выходе по умолчанию (monitor-источник).
    """
    device = "-d @DEFAULT_MONITOR@ " if output else ""
    command = (
        f"XDG_RUNTIME_DIR=/run/user/$(id -u) exec parec {device}--format=s16le "
        f"--rate={rate} --channels=1 --latency-msec=30"
    )
    proc = subprocess.Popen(["ssh", host, command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    size = block * 2
    try:
        while not stop.is_set():
            data = proc.stdout.read(size)
            if len(data) < size:
                break
            yield np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768
    finally:
        proc.terminate()


def play(audio, rate, spec=None, host=None):
    """Проигрывает float32-звук здесь или на другой машине по ssh."""
    if host:
        pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
        subprocess.run(
            ["ssh", host, f"XDG_RUNTIME_DIR=/run/user/$(id -u) pacat --format=s16le --rate={rate} --channels=1"],
            input=pcm, check=True,
        )
        return
    speaker(spec).play(audio, samplerate=rate)


def list_devices():
    sc = _sc()
    print("Выходы (--speaker):")
    for d in sc.all_speakers():
        print(f"  {d.name}  [{d.id}]")
    print("Входы (--mic):")
    mics = sc.all_microphones()
    for d in mics:
        print(f"  {d.name}  [{d.id}]")
    if not mics:
        print("  нет")
    print(f"По умолчанию: выход '{speaker().name}', вход " + (f"'{microphone().name}'" if mics else "- нет"))
    if sys.platform == "darwin":
        print("macOS: для записи звонка нужен BlackHole, см. README")
