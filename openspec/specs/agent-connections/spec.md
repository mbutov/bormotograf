# agent-connections Specification

## Purpose

Скилл и MCP-сервер bormo в агентах: команда `bormo agents`.

## Requirements

### Requirement: Копии скилла

`bormo agents --update` MUST заменять копии скилла bormo старше этой версии
скиллом из пакета.
Более новую копию, чужой скилл с тем же именем и скиллы внутри проектов команда
MUST NOT трогать.

#### Scenario: Старая копия выпуска

- **GIVEN** в ~/.agents/skills/bormo скилл выпуска 0.10.0
- **WHEN** bormo 0.13.0 выполняет `bormo agents --update`
- **THEN** там скилл 0.13.0, копии прежнего нет

#### Scenario: Правленые копии одной версии

- **GIVEN** в ~/.agents/skills и ~/.codex/skills по-разному правленые копии
  0.10.0
- **WHEN** выполнено `bormo agents --update`
- **THEN** обе заменены, обе прежние лежат в backups/ каталога bormo

#### Scenario: Скилл разрабатывают

- **GIVEN** версия копии новее, чем у bormo
- **WHEN** выполнено `bormo agents --update`
- **THEN** копия не изменилась

### Requirement: Скилл для новых агентов

`bormo agents --install-skill` MUST ставить скилл в общий каталог, а если есть
Claude Code без плагина bormo - и в его каталог.

#### Scenario: Плагин уже стоит

- **GIVEN** в Claude Code стоит плагин bormo
- **WHEN** выполнено `bormo agents --install-skill`
- **THEN** скилл только в ~/.agents/skills, о плагине сказано

### Requirement: MCP-сервер в настройках агентов

`bormo agents --install-mcp` MUST регистрировать `bormo mcp` с полным путём к
запущенному bormo.
Чужие записи, права файла и ссылка на него MUST оставаться прежними, прежний
файл - сохраняться в backups/.
Файл, который не читается как JSON, команда MUST NOT менять.

#### Scenario: Настройки с другим сервером

- **GIVEN** в настройках Claude Desktop есть сервер other
- **WHEN** выполнено `bormo agents --install-mcp claude-desktop`
- **THEN** там other и bormo, порядок остальных настроек прежний

#### Scenario: Настройки с комментарием

- **GIVEN** в ~/.cursor/mcp.json есть комментарий
- **WHEN** выполнено `bormo agents --install-mcp cursor`
- **THEN** файл не изменился, в выводе - что добавить самому

#### Scenario: У агента уже есть скилл

- **WHEN** выполнено `bormo agents --install-mcp` без названий
- **THEN** агенту со скиллом bormo MCP-сервер не ставится
