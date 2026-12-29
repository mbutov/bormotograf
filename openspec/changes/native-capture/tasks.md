# Tasks

- [x] 1.1 `Outlet` в stream.rs и захват каждой системы через него; проверка -
  тесты Rust, clippy, `bormotograf mic` в трёх ОС
- [x] 1.2 Писатель журнала journal.rs и команда `capture` для микрофона и
  выхода; проверка - тесты Rust и tests/test_capture.py: журнал читает
  system/journal.py
- [x] 1.3 `capture` принимает звук другой машины; проверка - тесты Rust на
  часы и частоту, tests/test_capture.py с подменённым ssh
- [x] 1.4 Рабочий процесс и сторож запускают помощника, `service/capture.py`
  удалён; проверка - tests/test_hub.py, tests/test_supervisor.py,
  tests/test_chain.py
- [x] 1.5 Память и задержка до и после - в design.md
- [ ] 1.6 Проверка на настоящих устройствах в Linux, macOS и Windows
- [x] 1.7 docs/index.md, docs/changes.md; проверка - сборка сайта
