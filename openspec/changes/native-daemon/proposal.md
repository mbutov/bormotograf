# Proposal

## Why

Этап 4 переноса bormo на Rust (#235, план - #230), последняя часть: сам
рабочий процесс `bormo serve`.
Захват, разбор на фразы, модели, воспроизведение, громкость и чтение файлов
уже в помощнике.
В процессе на Python остались очереди, подписки и отсев эха, и ради них он
держит в памяти интерпретатор и numpy.

## What Changes

* Помощник `bormotograf` получает команду `serve`: очереди озвучки и
  распознавания, подписки `chat`, `live` и `record`, отсев слов агента и
  собеседника из микрофона, выход по простою.
* `bormo serve` запускает её под сторожем, `bormo serve --foreground` - в
  терминале.
* Модули Python `service/`, `client/supervisor.py`, `voice/echo.py` и
  `core/testing.py` удалены.

Вне изменения:

* команды bormo и их клиент фонового процесса, `client/server.py` - этап 5;
* голоса Silero: свой процесс Python, пока не решено о замене (#229).

## Capabilities

### New Capabilities

Нет.

### Modified Capabilities

* `background-process`: очереди, подписки, выход по простою - то, что
  требовалось и раньше, но не было записано.

## Impact

* Обещание совместимости 1.0 не задето: команды, ключи и вывод прежние,
  `server.json` и запросы к процессу - служебные.
* Отдельного `import bormotograf.service` больше нет, модули Python - не
  библиотека.
* Код: native/bormotograf/src/serve/, src/bormotograf/client/server.py,
  src/bormotograf/voice/engine.py.
