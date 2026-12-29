# Tasks

## 1. Проверка до кода

- [x] 1.1 Пробная программа вне native/ на крейте `pulseaudio`: перечень,
  устройства по умолчанию, запись с монитора, воспроизведение в выбранный
  выход с обрывом, задержка записи; проверка - на PulseAudio (рабочий
  компьютер) и PipeWire (ноутбук был недоступен - pipewire-pulse в
  контейнере, ноутбук - в 7.1) имена и id совпадают с `soundcard`,
  итог - в design.md, раздел Context
- [x] 1.2 Помощник с крейтом `pulseaudio` собирается во всех пяти целях
  release.yml; проверка - зелёный native.yml на ветке

## 2. Подменённые устройства

- [x] 2.1 `BORMOTOGRAF_FAKE_DEVICES` в помощнике: `devices` из devices.json,
  `mic` из файла в темпе реального времени с `fail_after`, `play` в
  played-<id>.f32 до места обрыва; проверка - тесты Rust
- [x] 2.2 Сценарии спецификации в tests/test_blackbox.py на подменённых
  устройствах, без моделей там, где можно (`BORMO_TEST_MODELS`), пропуск,
  если помощник подмену не умеет; проверка - после задачи 6.1 проходят во
  всех трёх ОС CI

## 3. Помощник: Linux

- [x] 3.1 `devices`, `mic` (любой источник, в том числе монитор) и `play` с
  `--device` на крейте `pulseaudio`; нет сервера - сообщение и код не 0;
  проверка - тесты Rust на разборе и подмене, сверка перечня с `pactl` на
  рабочем компьютере
- [x] 3.2 `play` и `listen` для `--ssh` - на том же крейте, pulse.rs и
  libloading уходят; проверка - тесты remote в test_audio.py и
  `bormo say --ssh` (ноутбук был недоступен - ssh на рабочий компьютер,
  ноутбук - в 7.1)

## 4. Помощник: Windows

- [x] 4.1 `devices`: конечные точки WASAPI, выходы ещё раз как loopback,
  имена и id как у `soundcard`; проверка - сверка с `soundcard` на
  виртуалке cs-win11
- [x] 4.2 `mic` с `--loopback` и `--raw`, нули в тишине loopback; проверка -
  тест Rust на дополнении нулями, запись с виртуалки
- [x] 4.3 `play` с `--device` (WASAPI, AUTOCONVERTPCM); проверка - тест Rust
  на подменённом Sink, воспроизведение на виртуалке

## 5. Помощник: macOS

- [x] 5.1 `devices`: устройства CoreAudio, имена и id как у `soundcard`;
  проверка - сверка с `soundcard` на тестовом Mac
- [x] 5.2 `play` с `--device`: IOProc на выходе, моно по каналам, пересчёт
  частоты (линейный, как у `mic`: блочный rubato держит хвост до конца
  звука); проверка - тест Rust на сведении каналов, воспроизведение на
  тестовом Mac

## 6. Python через помощника

- [x] 6.1 audio.py: список из `bormotograf devices`, `Device` с
  `recorder` через `mic`, `play` через протокол `play` (общий с remote.py);
  `_raw_recorder`, `native.AppDevice`, `capture.py stream` уходят; проверка -
  test_audio.py на подменённом JSON, test_native, test_chain
- [x] 6.2 record.py: `--setup` и звук без фонового процесса - через
  audio.py, без `soundcard`; проверка - test_record и сценарии record в
  test_blackbox
- [x] 6.3 `soundcard` убран из pyproject.toml, uv.lock, report.py; проверка -
  все тесты проходят без `soundcard` в окружении, сценарии 2.2 - на
  помощнике во всех трёх ОС CI

## 7. Проверка на настоящих устройствах

- [x] 7.1 Linux: рабочий компьютер и ноутбук (оба PulseAudio),
  виртуалка с PipeWire - `devices`, `check`, `chat --interrupt`, `live`,
  `record` 10 минут, `say --ssh`, гарнитура выдернута посреди записи (до
  #247), час записи без разрывов.
  Не всё на каждой машине: чего где не было - в design.md
- [x] 7.2 Windows: виртуалка cs-win11 (по договорённости о замке
  /tmp/cs-win11.lock) и, с разрешения владельца на звук, домашний PC -
  `devices`, `check`, `chat --raw-mic`, `live`, `record`
- [x] 7.3 macOS: тестовый Mac - `devices`, `check`, `chat --interrupt`,
  `live` (process tap и BlackHole, если стоит), `record`, разрешения у
  "Бормотограф"
- [x] 7.4 Linux: гарнитура выдернута посреди `record` и `live` после #247 -
  строка в stderr и запись дальше, на настоящей карте с разъёмом

## 8. Документация

- [x] 8.1 docs/index.md (раздел "Как сделано" и лицензии крейтов помощника,
  если нужно), docs/changes.md ("Не выпущено": устройства - через помощника,
  `soundcard` больше не ставится), native/THIRD-PARTY-LICENSES.md
  (`python native/third_party.py`); проверка - `third_party.py --check` и
  сборка сайта
