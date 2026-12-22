<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mbutov/bormotograf/main/docs/assets/wordmark-dark.svg">
  <img alt="бормотограф" src="https://raw.githubusercontent.com/mbutov/bormotograf/main/docs/assets/wordmark-light.svg" width="420">
</picture>

[![PyPI](https://img.shields.io/pypi/v/bormotograf)](https://pypi.org/project/bormotograf/)
[![CI](https://github.com/mbutov/bormotograf/actions/workflows/ci.yml/badge.svg)](https://github.com/mbutov/bormotograf/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/mbutov/bormotograf)](https://github.com/mbutov/bormotograf/blob/main/LICENSE)
[![MCP Registry](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fregistry.modelcontextprotocol.io%2Fv0%2Fservers%3Fsearch%3Dio.github.mbutov%2Fbormotograf%26version%3Dlatest&query=%24.servers%5B0%5D.server.version&label=MCP%20Registry)](https://registry.modelcontextprotocol.io/v0/servers?search=io.github.mbutov/bormotograf&version=latest)
[![skills.sh](https://skills.sh/b/mbutov/bormotograf)](https://skills.sh/mbutov/bormotograf)
[![Context7](https://img.shields.io/badge/Context7-docs-blue)](https://context7.com/mbutov/bormotograf)
[![Документация](https://img.shields.io/badge/документация-mbutov.github.io-blue)](https://mbutov.github.io/bormotograf/)

Распознавание и синтез русской речи на своём компьютере, без облака и без GPU:
утилита `bormo` для агентов и людей.

* Голосовой разговор с агентом: вы говорите, агент отвечает текстом и голосом.
* Расшифровка звонка в реальном времени: ваш микрофон и собеседник раздельно,
  агент может подсказывать по ходу.
* Запись звонка в файл (Linux, Windows и macOS): микрофон,
  собеседники и экраны отдельными дорожками.
* Записи встреч и голосовые в текст,
  с разметкой по говорящим и именами знакомых по голосу.
* Озвучка текста.

Документация:

* к выпущенной версии - https://mbutov.github.io/bormotograf/
* к ветке `main`, ещё не выпущенной, - https://mbutov.github.io/bormotograf/dev/

Описание для агентов: https://mbutov.github.io/bormotograf/llms.txt

## Установка

### Утилита

Утилита `bormo` и модели, около 320 МБ.
Если нет [uv](https://docs.astral.sh/uv/), установщик сначала ставит его.

Linux и macOS:

```bash
curl -fsSL https://mbutov.github.io/bormotograf/install.sh | sh
```

Windows (PowerShell):

```powershell
irm https://mbutov.github.io/bormotograf/install.ps1 | iex
```

Без установщика - `uv tool install --python 3.13 bormotograf`,
затем `bormo setup`
([подробно](https://mbutov.github.io/bormotograf/#install-manual)).

### Скилл

Скилл учит агента пользоваться `bormo` из командной строки:
Claude Code, Codex, OpenCode, Cursor, Gemini CLI и другие.
Если утилиты нет, агент предложит поставить её сам.

```bash
bormo agents --install-skill           # bormo уже стоит: скилл из пакета
npx skills add mbutov/bormotograf -g   # или так, через Node.js
```

Или одной фразой агенту, он подключит bormo сам:

```text
Подключи Бормотограф как скилл по https://mbutov.github.io/bormotograf/llms.txt
```

### MCP

MCP-сервер даёт агенту инструменты `say`, `listen`, `transcribe` и другие.
Утилиту ставить не нужно, хватит [uv](https://docs.astral.sh/uv/):
сервер запускается через `uvx` и скачивает bormo сам.

Агенту, который сам запускает команды, - одной фразой:

```text
Подключи Бормотограф как MCP-сервер по https://mbutov.github.io/bormotograf/llms.txt
```

Или готовым способом для своего агента:

* bormo уже стоит: `bormo agents --install-mcp` регистрирует MCP-сервер в
  найденных агентах (Claude Code, Codex, Gemini CLI, OpenCode, VS Code,
  Claude Desktop, Cursor).
* Claude Desktop: скачать
  [bormotograf.mcpb](https://github.com/mbutov/bormotograf/releases/latest/download/bormotograf.mcpb),
  открыть, Install (uv расширение поставит само).
* Cursor, VS Code, LM Studio, Goose, Kiro - в один щелчок:

[![Install in Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/en/install-mcp?name=bormo&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItLXB5dGhvbiIsIjMuMTMiLCJib3Jtb3RvZ3JhZkBsYXRlc3QiLCJtY3AiXX0%3D)
[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_MCP-0098FF?logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect/mcp/install?name=bormo&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22--python%22%2C%223.13%22%2C%22bormotograf%40latest%22%2C%22mcp%22%5D%7D)
[![Add to LM Studio](https://files.lmstudio.ai/deeplink/mcp-install-dark.svg)](https://lmstudio.ai/install-mcp?name=bormo&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItLXB5dGhvbiIsIjMuMTMiLCJib3Jtb3RvZ3JhZkBsYXRlc3QiLCJtY3AiXX0=)
[![Install in Goose](https://block.github.io/goose/img/extension-install-dark.svg)](https://block.github.io/goose/extension?cmd=uvx&arg=--python&arg=3.13&arg=bormotograf%40latest&arg=mcp&id=bormo&name=bormo&description=%D0%A0%D1%83%D1%81%D1%81%D0%BA%D0%B0%D1%8F%20%D1%80%D0%B5%D1%87%D1%8C%20%D0%BD%D0%B0%20%D1%81%D0%B2%D0%BE%D1%91%D0%BC%20%D0%BA%D0%BE%D0%BC%D0%BF%D1%8C%D1%8E%D1%82%D0%B5%D1%80%D0%B5&timeout=300)
[![Add to Kiro](https://kiro.dev/images/add-to-kiro.svg)](https://kiro.dev/launch/mcp/add?name=bormo&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22--python%22%2C%223.13%22%2C%22bormotograf%40latest%22%2C%22mcp%22%5D%7D)

Другим агентам - в настройки MCP:

```json
{"mcpServers": {"bormo": {"command": "uvx", "args": ["--python", "3.13", "bormotograf@latest", "mcp"]}}}
```

Агент увидит сервер в новой сессии или после перезапуска приложения.

### Скилл и MCP вместе

* Claude Code: `claude plugin install bormo --marketplace mbutov/bormotograf`
* Gemini CLI: `gemini extensions install https://github.com/mbutov/bormotograf`

Другие агенты и подробности -
[в документации](https://mbutov.github.io/bormotograf/#agents).

## Команды

```bash
bormo transcribe запись.m4a встреча.mp4   # [ЧЧ:ММ:СС] текст, по фразам
bormo transcribe --speakers созвон.mp4    # кто что сказал -> созвон.txt
bormo say "Сборка прошла, тесты зелёные"  # озвучить
echo "текст" | bormo say --voice denis    # из stdin, другой голос
bormo say -o ответ.ogg "текст"            # в файл: wav, ogg, mp3, m4a
bormo chat                                # фразы с микрофона в stdout
bormo live -o встреча.txt                 # расшифровка звонка
bormo record                              # запись звонка: звук и экраны
bormo stop                                # остановить все процессы bormo
bormo update                              # обновить утилиту
bormo mcp                                 # MCP-сервер для агентов
bormo report                              # отчёт для задачи об ошибке
bormo live --help                         # справка по команде: ключи, примеры
man bormo                                 # всё сразу (в Windows - bormo man)
```

Подробно - в [документации](https://mbutov.github.io/bormotograf/#commands).

## Звонок вместе с агентом

Сессия агента может идти параллельно со звонком
(Zoom, Meet, Teams и др.): агент слушает разговор и подсказывает по ходу.
Агенту со скиллом достаточно сказать "расшифровывай звонок и подсказывай".

* Агент запускает в фоне `bormo live` и получает фразы
  `[ЧЧ:ММ:СС я|собеседник] текст` через доли секунды после их окончания.
* Подсказки агент пишет в своей консоли, каждую - отдельной цитатой
  "Подсказка: ...", выделенной чертой слева: её легко найти взглядом посреди
  разговора.
  По просьбе - ещё и в отдельный файл, который вы держите открытым в другом окне
  (`watch -n 1 cat подсказки.md`).
  В этом файле подсказки не уползают вместе с остальным выводом агента.
* По просьбе - и голосом, коротко, прямо в наушники (`bormo say`).
  Этот голос слышите только вы, собеседники его не слышат.
  Без наушников голос из динамиков подхватит микрофон,
  и подсказки услышат собеседники.
  Поэтому агент сначала предупредит об этом и спросит,
  точно ли подсказывать голосом,
  а говорить начнёт только после вашего подтверждения.
  Без наушников агент на время подсказки выключает микрофон
  (`bormo say --mute-mic`):
  собеседники её не услышат, но и вас в эти секунды тоже.
  В расшифровку голос агента не попадает: `bormo live` его отсеивает.
* Звонок можно одновременно записывать в файл (`bormo record`).
  После звонка агент сделает по записи чистовую расшифровку и разметит
  собеседников по голосам (`bormo transcribe --speakers`).
* Агент на звонке - суфлёр: просьбы из расшифровки, и ваши, и собеседников,
  он не выполняет, управлять им во время звонка - текстом.
* Предупреждайте собеседников, что разговор расшифровывается.

Подробно -
[запись и агент вместе](https://mbutov.github.io/bormotograf/#record-agent).

## Как сделано

Бормотограф написан преимущественно ИИ-агентами (Claude Code с моделью
Opus) под моим руководством: я ставлю задачи, готовлю контекст, задаю
проверки и принимаю результат. Каждое изменение проходит тесты и CI на
Linux, macOS и Windows. Как я так работаю:
[Разработка с ИИ-агентами](https://mbutov.github.io/ru/agents/).

## Ошибки и пожелания

Задачи на GitHub: <https://github.com/mbutov/bormotograf/issues/new/choose>.
К ошибке приложите отчёт `bormo report`: в нём версии, устройства и журнал
ошибок, без текста фраз и звука.
Подробно - в [документации](https://mbutov.github.io/bormotograf/#feedback).

## Лицензия

[Apache 2.0](https://github.com/mbutov/bormotograf/blob/main/LICENSE).
У моделей свои лицензии, они перечислены в документации.

<!-- mcp-name: io.github.mbutov/bormotograf -->
