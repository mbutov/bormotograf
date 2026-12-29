"""Выключение микрофона и его громкость через API системы: Windows (WASAPI) и macOS (CoreAudio).

В Linux микрофон выключает `pactl` (см. mute.py), здесь - то же для систем без
него. Микрофон задаётся id устройства, как в bormo devices: в Windows - строка
id конечной точки, в macOS - число AudioObjectID.

Команда, которая вернёт микрофон после сбоя: `python -m bormotograf.system.sysmute
unmute ID` (её запускает сторож или следующий запуск фонового процесса), прежнюю
громкость входа (`--mic-gain system`) - `python -m bormotograf.system.sysmute volume ID 0.4`.
Громкость - доля от 0 до 1, как в настройках системы.
Только ctypes, без новых зависимостей.
"""

import ctypes
import sys

from ..core import programs


def supported():
    return sys.platform in ("win32", "darwin")


def is_muted(device_id):
    return _backend().get(device_id)


def set_muted(device_id, muted):
    _backend().set(device_id, muted)


def unmute_command(device_id):
    return programs.python("bormotograf.system.sysmute", "unmute", str(device_id))


def get_volume(device_id):
    return _backend().get_volume(device_id)


def set_volume(device_id, value):
    _backend().set_volume(device_id, min(max(float(value), 0.0), 1.0))


def volume_command(device_id, value):
    return programs.python("bormotograf.system.sysmute", "volume", str(device_id), f"{value:.4f}")


def _backend():
    if sys.platform == "win32":
        return _Windows
    if sys.platform == "darwin":
        return _Mac
    raise OSError(f"выключение микрофона через API системы не сделано для {sys.platform}")


class _Windows:
    """IAudioEndpointVolume конечной точки: GetMute и SetMute, громкость - Get/SetMasterVolumeLevelScalar."""

    CLSID_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
    IID_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
    IID_ENDPOINT_VOLUME = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
    CLSCTX_ALL = 23
    # номера методов в таблице: 2 - Release (IUnknown),
    # IMMDeviceEnumerator.GetDevice - 5, IMMDevice.Activate - 3,
    # IAudioEndpointVolume.SetMute - 14, GetMute - 15,
    # SetMasterVolumeLevelScalar - 7, GetMasterVolumeLevelScalar - 9
    RELEASE, GET_DEVICE, ACTIVATE, SET_MUTE, GET_MUTE = 2, 5, 3, 14, 15
    SET_VOLUME, GET_VOLUME = 7, 9

    @classmethod
    def get(cls, device_id):
        muted = ctypes.c_int()
        cls._with_volume(device_id, lambda vol: cls._method(vol, cls.GET_MUTE, ctypes.POINTER(ctypes.c_int))(
            vol, ctypes.byref(muted)))
        return bool(muted.value)

    @classmethod
    def set(cls, device_id, muted):
        cls._with_volume(device_id, lambda vol: cls._method(vol, cls.SET_MUTE, ctypes.c_int, ctypes.c_void_p)(
            vol, int(muted), None))

    @classmethod
    def get_volume(cls, device_id):
        level = ctypes.c_float()
        cls._with_volume(device_id, lambda vol: cls._method(vol, cls.GET_VOLUME, ctypes.POINTER(ctypes.c_float))(
            vol, ctypes.byref(level)))
        return float(level.value)

    @classmethod
    def set_volume(cls, device_id, value):
        cls._with_volume(device_id, lambda vol: cls._method(vol, cls.SET_VOLUME, ctypes.c_float, ctypes.c_void_p)(
            vol, value, None))

    @staticmethod
    def _guid(text):
        guid = (ctypes.c_byte * 16)()
        ctypes.oledll.ole32.CLSIDFromString(text, ctypes.byref(guid))
        return guid

    @staticmethod
    def _method(obj, index, *argtypes, restype=None):
        """Метод COM-объекта по номеру в таблице; по умолчанию HRESULT, ошибка - OSError."""
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(restype or ctypes.HRESULT, ctypes.c_void_p, *argtypes)(table[index])

    @classmethod
    def _release(cls, obj):
        if obj.value:
            cls._method(obj, cls.RELEASE, restype=ctypes.c_ulong)(obj)

    @classmethod
    def _with_volume(cls, device_id, action):
        ole32 = ctypes.windll.ole32
        # поток уже мог включить COM в другом режиме (RPC_E_CHANGED_MODE) - это не мешает
        initialized = ole32.CoInitializeEx(None, 0) in (0, 1)
        enumerator, device, volume = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
        try:
            ctypes.oledll.ole32.CoCreateInstance(
                ctypes.byref(cls._guid(cls.CLSID_ENUMERATOR)), None, cls.CLSCTX_ALL,
                ctypes.byref(cls._guid(cls.IID_ENUMERATOR)), ctypes.byref(enumerator))
            cls._method(enumerator, cls.GET_DEVICE, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p))(
                enumerator, str(device_id), ctypes.byref(device))
            iid = cls._guid(cls.IID_ENDPOINT_VOLUME)
            cls._method(device, cls.ACTIVATE, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p))(
                device, ctypes.byref(iid), cls.CLSCTX_ALL, None, ctypes.byref(volume))
            action(volume)
        finally:
            for obj in (volume, device, enumerator):
                cls._release(obj)
            if initialized:
                ole32.CoUninitialize()


class _Mac:
    """Свойства входа устройства CoreAudio: kAudioDevicePropertyMute и kAudioDevicePropertyVolumeScalar."""

    class Address(ctypes.Structure):
        _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]

    MUTE = int.from_bytes(b"mute", "big")
    VOLUME = int.from_bytes(b"volm", "big")
    SCOPE_INPUT = int.from_bytes(b"inpt", "big")
    ELEMENT_MAIN = 0
    _lib = None

    @classmethod
    def _coreaudio(cls):
        if cls._lib is None:
            lib = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
            lib.AudioObjectHasProperty.restype = ctypes.c_ubyte
            lib.AudioObjectHasProperty.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
            lib.AudioObjectGetPropertyData.restype = ctypes.c_int32
            lib.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            lib.AudioObjectSetPropertyData.restype = ctypes.c_int32
            lib.AudioObjectSetPropertyData.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                                       ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p]
            cls._lib = lib
        return cls._lib

    @classmethod
    def _address(cls, device_id):
        address = cls.Address(cls.MUTE, cls.SCOPE_INPUT, cls.ELEMENT_MAIN)
        if not cls._coreaudio().AudioObjectHasProperty(int(device_id), ctypes.byref(address)):
            raise OSError(f"у микрофона {device_id} в macOS нет выключателя (kAudioDevicePropertyMute)")
        return address

    @classmethod
    def get(cls, device_id):
        address = cls._address(device_id)
        value, size = ctypes.c_uint32(), ctypes.c_uint32(4)
        cls._check(cls._coreaudio().AudioObjectGetPropertyData(
            int(device_id), ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(value)))
        return bool(value.value)

    @classmethod
    def set(cls, device_id, muted):
        address = cls._address(device_id)
        value = ctypes.c_uint32(int(muted))
        cls._check(cls._coreaudio().AudioObjectSetPropertyData(
            int(device_id), ctypes.byref(address), 0, None, 4, ctypes.byref(value)))

    @classmethod
    def _volume_elements(cls, device_id):
        """Где у входа громкость: общий регулятор (элемент 0) или по каналам (USB-гарнитуры)."""
        lib = cls._coreaudio()

        def has(element):
            return lib.AudioObjectHasProperty(int(device_id), ctypes.byref(
                cls.Address(cls.VOLUME, cls.SCOPE_INPUT, element)))

        if has(cls.ELEMENT_MAIN):
            return [cls.ELEMENT_MAIN]
        channels = [element for element in (1, 2) if has(element)]
        if not channels:
            raise OSError(f"у микрофона {device_id} в macOS нет регулятора громкости")
        return channels

    @classmethod
    def get_volume(cls, device_id):
        element = cls._volume_elements(device_id)[0]
        address = cls.Address(cls.VOLUME, cls.SCOPE_INPUT, element)
        value, size = ctypes.c_float(), ctypes.c_uint32(4)
        cls._check(cls._coreaudio().AudioObjectGetPropertyData(
            int(device_id), ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(value)))
        return float(value.value)

    @classmethod
    def set_volume(cls, device_id, value):
        for element in cls._volume_elements(device_id):
            address = cls.Address(cls.VOLUME, cls.SCOPE_INPUT, element)
            level = ctypes.c_float(value)
            cls._check(cls._coreaudio().AudioObjectSetPropertyData(
                int(device_id), ctypes.byref(address), 0, None, 4, ctypes.byref(level)))

    @staticmethod
    def _check(status):
        if status:
            raise OSError(f"CoreAudio: ошибка {status}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["volume"] and len(sys.argv) in (3, 4):
        if len(sys.argv) == 4:
            set_volume(sys.argv[2], float(sys.argv[3]))
        print(f"{get_volume(sys.argv[2]):.2f}")
        raise SystemExit(0)
    if len(sys.argv) != 3 or sys.argv[1] not in ("mute", "unmute", "state"):
        raise SystemExit("python -m bormotograf.system.sysmute mute|unmute|state ID | volume ID [0..1]")
    command, device = sys.argv[1:]
    if command == "state":
        print("выключен" if is_muted(device) else "включён")
    else:
        set_muted(device, command == "mute")
