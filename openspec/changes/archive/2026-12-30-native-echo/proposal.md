# Proposal

## Why

Этап 3 переноса bormo на Rust (#234, план - #230), последняя часть:
подавление эха.
Пока его считает пакет livekit, `chat`, `live` и расшифровка записи не могут
обойтись без Python и библиотеки libwebrtc на 28 МБ.

## What Changes

* Помощник `bormotograf` получает команду `echo`: микрофон без звука
  динамиков.
* Python вызывает её вместо пакета livekit, пакет больше не зависимость.
* Отказ подавителя посреди разговора не останавливает микрофон.

Вне изменения: решение о перебивании, выбор образца и отсев эха по тексту и
громкости - на Python до этапа 4.

## Capabilities

### New Capabilities

* `echo-cancellation`: вычитание звука динамиков из микрофона.

### Modified Capabilities

Нет.

## Impact

* Обещание совместимости 1.0 не задето: команды, ключи и вывод прежние.
* Код: native/bormotograf/src/voice/echo.rs, src/bormotograf/voice/echo.py,
  engine.py, src/bormotograf/service/hub.py.
