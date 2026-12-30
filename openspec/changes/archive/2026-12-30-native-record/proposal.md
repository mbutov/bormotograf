# Proposal

## Why

Этап 5 переноса bormo на Rust (#236, план - #230), пятая часть: запись звонка и
остановка всего.
Ради них bormo ставил PyAV и jeepney, а в Linux запись одного звука требовала
ffmpeg.

## What Changes

* `record` и `stop` выполняет помощник, без Python.
* Запись только звука во всех системах и запись экрана в macOS 12.3+ bormo ведёт
  сам, без PyAV.
* ffmpeg нужен только для экрана в Linux, Windows и старой macOS.
* Закрытое окно терминала заканчивает запись как Ctrl+C.
* Удалены модули Python: запись, устройства, журнал звука, клиент фонового
  процесса, список процессов.

Вне изменения:

* MCP-сервер: последняя часть этапа 5 (#236).

## Capabilities

### New Capabilities

* `call-recording`: запись звонка в файл, команда `bormo record`.
* `stop-everything`: остановка всех процессов bormo, команда `bormo stop`.

### Modified Capabilities

Нет.

## Impact

* Обещание совместимости 1.0 не задето: команды, ключи, вопросы, настройки в
  record.json, дорожки и их названия прежние.
* Зависимости: пакеты av и jeepney удалены, в помощнике добавлены zbus и
  objc2-video-toolbox.
* Код: native/bormotograf/src/command/record/,
  native/bormotograf/src/command/stop.rs, native/bormotograf/src/macos/,
  src/bormotograf/.
