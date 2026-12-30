# speech-synthesis Specification

## ADDED Requirements

### Requirement: Речь голосом Silero

`bormo say --engine silero` MUST синтезировать текст выбранным голосом Silero
на этой машине.
Silero не входит в обещание совместимости 1.0.

#### Scenario: Фраза в файл

- **WHEN** выполнено
  `bormo say --engine silero --voice xenia -o out.wav "Всё работает."`
- **THEN** out.wav - речь, которую `bormo transcribe` распознаёт теми же
  словами

#### Scenario: Сбой torch

- **WHEN** процесс голоса Silero упал на фразе
- **THEN** `bormo say` завершается ошибкой с причиной, фоновый процесс
  работает, следующая фраза звучит

### Requirement: Процесс голоса снят между фразами

Если система завершила процесс голоса, пока он ждал, следующая фраза MUST
прозвучать без ошибки.

#### Scenario: Системе не хватило памяти

- **WHEN** процесс голоса завершён между двумя `bormo say`
- **THEN** второй `bormo say` звучит и завершается с кодом 0
