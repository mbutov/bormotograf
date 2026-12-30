# Proposal

## Why

Этап 4 переноса bormo на Rust (#235, план - #230), девятая часть: выключатель и
громкость микрофона.
Их трогают `say --mute-mic` и `--mic-gain system`, и делает это Python: в Linux
командой `pactl`, в Windows и macOS - через ctypes.
Фоновому процессу на Rust нужно то же без Python.

## What Changes

* Помощник `bormotograf` получает команду `input`: выключатель и громкость
  входа, подстройка громкости под речь, возврат после сбоя.
* `answer` получает `--mute-mic`: микрофон выключает и включает тот же процесс,
  который играет ответ.
* Отметка "изменено нами" - отдельный файл на процесс, а не общий `muted.json`.
* Сторож возвращает микрофон за любым упавшим процессом bormo, а не только за
  рабочим; `bormo stop` - тоже.
* `pactl` в Linux не нужен.

## Capabilities

### New Capabilities

* `microphone-control`: когда bormo выключает микрофон и меняет громкость
  входа и как возвращает прежнее.

### Modified Capabilities

* `background-process`: микрофон после падения рабочего процесса включает
  помощник, сторож - если упал и помощник.

## Impact

* Обещание совместимости 1.0 не задето: команды, ключи и сообщения прежние.
* Отметки прежней версии (`muted.json`) выполняются.
* Код: native/bormotograf/src/microphone/, pulse/input.rs, macos/input.rs,
  win/input.rs; mute.py и sysmute.py удалены, micvolume.py - только обмен.
