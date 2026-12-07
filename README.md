<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mbutov/bormotograf/main/docs/assets/wordmark-dark.svg">
  <img alt="бормотограф" src="https://raw.githubusercontent.com/mbutov/bormotograf/main/docs/assets/wordmark-light.svg" width="420">
</picture>

[![PyPI](https://img.shields.io/pypi/v/bormotograf)](https://pypi.org/project/bormotograf/)
[![CI](https://github.com/mbutov/bormotograf/actions/workflows/ci.yml/badge.svg)](https://github.com/mbutov/bormotograf/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/mbutov/bormotograf)](LICENSE)

Распознавание и синтез русской речи на своём компьютере, без облака и без
GPU: утилита `bormo` для агентов и людей.

* Голосовой разговор с агентом: вы говорите, агент отвечает текстом и
  голосом.
* Расшифровка звонка в реальном времени: ваш микрофон и собеседник
  раздельно, агент может подсказывать по ходу.
* Запись звонка в файл (Linux и Windows): микрофон, собеседники и экраны
  отдельными дорожками.
* Записи встреч и голосовые в текст, с разметкой по говорящим и именами
  знакомых по голосу.
* Озвучка текста.

Документация: https://mbutov.github.io/bormotograf/

Описание для агентов: https://mbutov.github.io/bormotograf/llms.txt

## Установка

Linux и macOS:

```bash
curl -fsSL https://mbutov.github.io/bormotograf/install.sh | sh
```

Windows (PowerShell):

```powershell
irm https://mbutov.github.io/bormotograf/install.ps1 | iex
```

Установщик ставит [uv](https://docs.astral.sh/uv/), если его нет, утилиту
с [PyPI](https://pypi.org/project/bormotograf/) и модели.
Без установщика: `uv tool install --python 3.13 bormotograf`, затем
`bormo setup`.
Обновить - `bormo update`.

Скилл для агентов:

* `npx skills add mbutov/bormotograf -g` - Claude Code, Codex, OpenCode,
  Cursor и другие агенты;
* или одним промптом любому агенту - он поставит и утилиту, и скилл:

```text
Поставь Бормотограф по https://mbutov.github.io/bormotograf/llms.txt: утилиту bormo и скилл для себя, затем проверь bormo devices.
```

MCP-сервер - для Claude Desktop, Cursor и других агентов с MCP:

```json
{"mcpServers": {"bormo": {"command": "bormo", "args": ["mcp"]}}}
```

Claude Code: `claude mcp add -s user bormo -- bormo mcp`.
Инструменты: `say`, `listen`, `transcribe`, `live_start`, `live_read` и
другие, подробно - [MCP](https://mbutov.github.io/bormotograf/#agents-mcp).

## Команды

```bash
bormo transcribe запись.m4a встреча.mp4   # [ЧЧ:ММ:СС] текст, по фразам
bormo transcribe --speakers созвон.mp4    # кто что сказал -> созвон.txt
bormo say "Сборка прошла, тесты зелёные"  # озвучить
echo "текст" | bormo say --voice denis    # из stdin, другой голос
bormo say -o ответ.wav "текст"            # в файл вместо динамиков
bormo chat                                # фразы с микрофона в stdout
bormo live -o встреча.txt                 # расшифровка звонка
bormo record                              # запись звонка: звук и экраны
bormo update                              # обновить утилиту
bormo mcp                                 # MCP-сервер для агентов
```

Подробно - в [документации](https://mbutov.github.io/bormotograf/#commands).

## Звонок вместе с агентом

Сессия агента может идти параллельно со звонком (Zoom, Meet, Teams и др.):
агент слушает разговор и подсказывает по ходу.
Агенту со скиллом достаточно сказать "расшифровывай звонок и подсказывай".

* Агент запускает в фоне `bormo live` и получает фразы
  `[ЧЧ:ММ:СС я|собеседник] текст` через доли секунды после их окончания.
* Подсказки агент пишет в своей консоли.
  По просьбе - ещё и в отдельный файл, открытый у вас в своём окне
  (`watch -n 1 cat подсказки.md`): там они не уползают вместе с остальным
  выводом агента.
* По просьбе - и голосом, коротко, прямо в наушники (`bormo say`).
  Собеседники его не слышат, но голос агента попадает в звук собеседника у
  `bormo live` и в запись: агент свои фразы в расшифровке пропускает.
* Одновременно звонок можно записывать в файл (`bormo record`), а после
  звонка агент сделает по записи чистовую расшифровку с разметкой
  собеседников по голосам (`bormo transcribe --speakers`).
* Агент только слушает: его голос (`bormo say`) звучит у вас в наушниках,
  собеседники его не слышат.
* Предупреждайте собеседников, что разговор расшифровывается.

Подробно - [запись и агент вместе](https://mbutov.github.io/bormotograf/#record-agent).

## Лицензия

[Apache 2.0](LICENSE). У моделей свои лицензии, они перечислены в
документации.

<!-- mcp-name: io.github.mbutov/bormotograf -->
