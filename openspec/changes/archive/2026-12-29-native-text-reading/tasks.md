# Tasks

## 1. Чтение в помощнике

- [x] 1.1 Правила чтения в native/bormotograf/src/text и команда `speakable`;
  проверка - эталоны say-dry-run и english-words в тестах Rust, clippy
- [x] 1.2 Сверка с прежним кодом на случайных текстах; проверка - расхождения
  только из #257 и точности длинных чисел
- [x] 1.3 Ошибки #257; проверка - случаи в tests/golden/say-dry-run.jsonl

## 2. Python

- [x] 2.1 speech.py вызывает помощник, num2words удалён; проверка -
  tests/test_speech.py, test_blackbox, test_mcp
- [x] 2.2 `say --dry-run` и `say` на Windows и macOS; проверка - эталоны
  test_blackbox в CI (Windows) и команда speakable на эталонах (macOS)

## 3. Документация

- [x] 3.1 docs/index.md, docs/changes.md, docs/sources.md, лицензии
  помощника; проверка - `native/third_party.py --check`
