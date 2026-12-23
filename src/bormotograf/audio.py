"""Звук: выбор устройств, запись потока кадрами, воспроизведение.

Работает через soundcard: PulseAudio/PipeWire на Linux, WASAPI на Windows,
CoreAudio на macOS. Звук звонка (то, что слышно в наушниках) пишется с
loopback-устройства выхода; на macOS его нет - там звук выхода пишет помощник
bormotograf (native.py, macOS 14.2+), а в более старой системе нужен BlackHole
(см. документацию, раздел "Расшифровка звонка" - macOS).

Устройства задаются частью имени или id: --mic/BORMO_MIC, --speaker/BORMO_SPEAKER.
На Linux по умолчанию берётся вход, парный выходу по умолчанию (гарнитура),
а не системный микрофон по умолчанию: им часто оказывается веб-камера.
"""

import os
import subprocess
import sys
import threading
import time

import numpy as np

from .ssh import SSH
from .stt import FRAME, RATE


def _sc():
    import warnings

    try:
        import soundcard
    except AssertionError as e:  # PulseAudio: контекст не подключился - сервера нет или его сокет не найден
        raise SystemExit("нет связи со звуковым сервером (PulseAudio или PipeWire): он не запущен "
                         "или процессу не виден его сокет (XDG_RUNTIME_DIR, PULSE_SERVER)") from e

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


def remembered():
    """Устройства, запомненные `bormo devices --mic/--speaker` (#169): {"mic": ..., "speaker": ...}."""
    from .config import load_config

    devices = load_config().get("devices")
    return devices if isinstance(devices, dict) else {}


def remember(mic=None, speaker_=None, reset=False):
    """Запомнить устройства по умолчанию (имя найденного устройства) или забыть их; строки итога."""
    from .config import load_config, save_config

    config = load_config()
    devices = {} if reset else dict(config.get("devices") or {})
    lines = []
    if mic:
        devices["mic"] = _microphone(mic).name
        lines.append(f"микрофон по умолчанию: {devices['mic']}")
    if speaker_:
        devices["speaker"] = speaker(speaker_).name
        lines.append(f"выход по умолчанию: {devices['speaker']}")
    if devices:
        config["devices"] = devices
    else:
        config.pop("devices", None)
    save_config(config)
    if reset:
        lines.insert(0, "запомненные устройства забыты: по умолчанию - как в системе")
    return lines


def speaker(spec=None):
    sc = _sc()
    spec = spec or os.environ.get("BORMO_SPEAKER") or remembered().get("speaker")
    return _match(sc.all_speakers(), spec, "выходов") if spec else sc.default_speaker()


def microphone(spec=None):
    """Микрофон по части имени или по умолчанию; в macOS его пишет процесс от имени Бормотограф.app."""
    from . import native

    return native.app_device(_microphone(spec))


def _microphone(spec=None):
    sc = _sc()
    spec = spec or os.environ.get("BORMO_MIC") or remembered().get("mic")
    mics = sc.all_microphones()
    if spec:
        # сначала настоящие входы: PulseAudio отдаёт монитор выхода раньше входа той же карты,
        # и "--mic Built-in" выбирал звук выхода вместо микрофона (#129); монитор - только по
        # имени, которое есть лишь у него
        try:
            return _match(mics, spec, "входов")
        except SystemExit:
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
        # у виртуального устройства (BlackHole) вход - то же устройство: если звук выведен на него - с него
        from . import native

        for mic in sc.all_microphones():
            if _id(mic) == _id(out):
                return native.app_device(mic)

        if native.tap_supported():  # macOS 14.2+: весь звук выхода, без BlackHole
            return native.TapDevice()
    for mic in sc.all_microphones(include_loopback=True):
        # Linux: <выход>.monitor; Windows: тот же id, что у выхода
        if mic.isloopback and _id(mic) in (_id(out), _id(out) + ".monitor"):
            return mic
    raise SystemExit(
        f"у выхода '{out.name}' нет loopback-записи; на macOS старше 14.2 поставьте BlackHole "
        f"и выведите звук звонка через него: {MACOS_DOC}"
    )


MACOS_DOC = "https://mbutov.github.io/bormotograf/#live-macos"
MAC_MAX_BLOCK = 512  # CoreAudio (soundcard в macOS): буфер устройства не больше 512 кадров


def device_block(block):
    """Буфер устройства: в macOS не больше 512 кадров (иначе soundcard - TypeError). Кадр нужной длины
    при записи собирает record(); при воспроизведении play() ждёт, пока его очередь не уйдёт в устройство."""
    return min(block, MAC_MAX_BLOCK) if sys.platform == "darwin" else block


AUDCLNT_STREAMOPTIONS_RAW = 1
IID_IAUDIOCLIENT2 = "{726778CD-F60A-4eda-82DE-E47610CD78AA}"
SET_CLIENT_PROPERTIES = 16  # номер метода IAudioClient2::SetClientProperties в таблице


def _raw_recorder(device, rate, block):
    """Запись микрофона Windows в режиме RAW: без шумоподавления и АРУ драйвера.

    soundcard этого не умеет: свой IAudioClient, у него через IAudioClient2
    SetClientProperties(AUDCLNT_STREAMOPTIONS_RAW), и запись soundcard поверх
    него. Драйвер без RAW вернёт ошибку - тогда None, запись как обычно.
    """
    import ctypes

    from soundcard import mediafoundation as mf

    class Properties(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint32), ("bIsOffload", ctypes.c_int32), ("eCategory", ctypes.c_int32),
                    ("Options", ctypes.c_int32)]

    client = device._audio_client()
    this = ctypes.c_void_p(int(mf._ffi.cast("uintptr_t", client[0])))
    table = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    iid = (ctypes.c_byte * 16)()
    ctypes.oledll.ole32.CLSIDFromString(IID_IAUDIOCLIENT2, ctypes.byref(iid))
    client2 = ctypes.c_void_p()
    query = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    if query(table[0])(this, ctypes.byref(iid), ctypes.byref(client2)) != 0:
        return None
    table2 = ctypes.cast(client2, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    props = Properties(ctypes.sizeof(Properties), 0, 0, AUDCLNT_STREAMOPTIONS_RAW)
    set_props = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(Properties))
    result = set_props(table2[SET_CLIENT_PROPERTIES])(client2, ctypes.byref(props))
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table2[2])(client2)  # Release IAudioClient2
    if result != 0:
        return None
    return mf._Recorder(client, rate, 1, block, device.isloopback)


def frames(device, stop, rate=RATE, block=FRAME, raw=False):
    """Кадры по 30 мс (float32, моно, по умолчанию 16 кГц), пока не выставлен stop.

    raw - микрофон Windows без обработки драйвера (шумоподавление глушит начала фраз).
    """
    recorder = None
    if raw and sys.platform == "win32" and not device.isloopback:
        recorder = _raw_recorder(device, rate, device_block(block))
        if recorder is None:
            print("# микрофон не поддерживает режим RAW, пишу как обычно", file=sys.stderr, flush=True)
    recorder = recorder or device.recorder(samplerate=rate, channels=1, blocksize=device_block(block))
    with recorder as rec:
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
    proc = subprocess.Popen([*SSH, host, command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    errors = []  # последние строки stderr ssh и parec: причина сбоя для клиента, а не только для журнала

    def drain():
        for raw in proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                errors[:] = [*errors[-4:], line]
                print(f"# ssh {host}: {line}", file=sys.stderr, flush=True)


    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    size = block * 2
    try:
        while not stop.is_set():
            data = proc.stdout.read(size)
            if len(data) < size:
                break
            yield np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768
        if not stop.is_set():  # звук кончился сам: ssh не подключился, нет parec, связь оборвалась
            try:
                code = proc.wait(5)
            except subprocess.TimeoutExpired:
                code = None
            reader.join(1)
            hint = " (на той машине нет parec: нужен pulseaudio-utils)" if code == 127 else ""
            reason = "; ".join(errors) or f"код выхода {code}"
            raise SystemExit(f"захват звука по ssh с {host} прервался: {reason}{hint}")
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:  # ssh не выходит по TERM - не висеть на нём (#211)
            proc.kill()
            proc.wait()
        reader.join(1)
        proc.stdout.close()
        if not reader.is_alive():  # чтение ещё идёт (потомок ssh держит stderr) - close ждал бы его
            proc.stderr.close()


PLAY_CHUNK_S = 0.1  # прерываемое воспроизведение: проверять stop так часто
PLAY_BUFFER_S = 0.2  # и держать в буфере устройства не больше
def play(audio, rate, spec=None, host=None, stop=None, on_start=None):
    """Проигрывает float32-звук здесь или на другой машине по ssh.

    stop - событие: выставлено - замолчать (пользователь перебил агента).
    True - замолчал по stop, не доиграв.
    on_start(t) - один раз: когда (по часам этой машины) звук начинает звучать.
    """
    if host:  # ответ кусками через помощника на той машине (#224)
        from . import remote

        return remote.play(audio, rate, host, stop, on_start)
    if on_start:
        on_start(time.time())
    if stop is None:
        speaker(spec).play(audio, samplerate=rate)
        return False
    step = int(PLAY_CHUNK_S * rate)
    # macOS: не больше 512 кадров, иначе say с chat --interrupt падал сразу (#90)
    with speaker(spec).player(samplerate=rate, blocksize=device_block(int(PLAY_BUFFER_S * rate))) as player:
        if sys.platform == "darwin":
            return _play_paced(player, audio, rate, stop)
        for i in range(0, len(audio), step):
            if stop.is_set():
                return True
            player.play(audio[i:i + step])
    return False


def _play_paced(player, audio, rate, stop):
    """macOS: прерываемое воспроизведение без пауз между кусками (#92).

    play() soundcard в macOS ждёт, пока кусок прозвучит целиком, и следующий
    попадает в очередь, когда устройство уже играет тишину: ответ 12 с звучал
    13 с, эхо к концу отставало от образца на 0.7 с, и подавитель срезал 2 дБ
    вместо 22. Куски - в очередь без ожидания (wait=False), запас вперёд по
    часам - не больше PLAY_BUFFER_S, как по ssh. Перебили - выход из with
    закрывает устройство, и очередь смолкает сразу.
    """
    step = int(PLAY_CHUNK_S * rate)
    started = time.monotonic()
    for i in range(0, len(audio), step):
        ahead = i / rate - (time.monotonic() - started)  # в очереди вперёд, с
        if stop.wait(max(ahead - PLAY_BUFFER_S, 0)):
            return True
        player.play(audio[i:i + step], wait=False)
    # доигрывает очередь: перебить можно и сейчас
    return stop.wait(max(len(audio) / rate - (time.monotonic() - started), 0))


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
