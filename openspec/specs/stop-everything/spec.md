# stop-everything Specification

## Purpose

Остановка всего, что запустил bormo: команда `bormo stop`.

## Requirements

### Requirement: Что останавливается

`bormo stop` MUST остановить запись с целым файлом, фоновый процесс и остальные
процессы bormo этого пользователя с их потомками.
Себя, оболочку, из которой его запустили, `bormo mcp` и чужие программы он
MUST NOT трогать.

#### Scenario: Идёт запись

- **WHEN** посреди `bormo record` выполнено `bormo stop`
- **THEN** файл записи целый, её процессов и ffmpeg больше нет

#### Scenario: Агент держит MCP-сервер

- **GIVEN** клиент запустил `bormo mcp`
- **WHEN** выполнено `bormo stop`
- **THEN** сервер работает дальше

#### Scenario: Процесс не выходит

- **GIVEN** процесс bormo не вышел за 5 секунд после просьбы
- **WHEN** выполнено `bormo stop`
- **THEN** он снят, его номер назван в stderr

### Requirement: Микрофон после остановки

Микрофон, выключенный на время подсказки, и громкость входа MUST вернуться.

#### Scenario: Остановка посреди подсказки

- **GIVEN** звучит `bormo say --mute-mic`
- **WHEN** выполнено `bormo stop`
- **THEN** микрофон включён
