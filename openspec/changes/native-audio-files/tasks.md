# Tasks

## 1. Проверка крейтов до кода

- [x] 1.1 Пробная программа вне native/ на symphonia 0.6 и opusic-sys
  и rusty_aac читает эталонные файлы всех форматов спецификации, включая
  HE-AAC v1 и v2; проверка - длительность и корреляция с PyAV не ниже 0.99
  (Opus - 0.97), итог - в design.md, раздел Context
- [x] 1.2 Помощник с symphonia, opusic-sys и rubato собирается во всех пяти
  целях release.yml (zig manylinux2014 x86_64 и aarch64, macOS universal2,
  Windows x64 и arm64); проверка - зелёный прогон сборки на ветке, размер
  помощника записан в design.md

## 2. Эталонные файлы

- [x] 2.1 tests/golden/audio/: фраза в ogg (Opus и Vorbis), m4a (AAC-LC и
  HE-AAC), mp3, wav (16 кГц моно, 44.1 кГц стерео, 8 кГц), flac, mp4, mkv,
  webm, файл с чужим расширением, видео без звука, обрезанные mp3 и ogg,
  .mka с дорожками "микрофон", "собеседники", "вместе", недописанная .mka;
  проверка - README каталога с командами ffmpeg, которыми файлы сделаны, и
  размер каталога меньше 1 МБ
- [x] 2.2 Сценарии спецификации через `bormo transcribe` и `bormo say -o` в
  tests/test_blackbox.py, пропуск без моделей распознавания; проверка - на
  0.19.0 с PyAV все проходят локально

## 3. Чтение в помощнике

- [x] 3.1 Команда `probe`: JSON с длительностью и дорожками, коды 3 и 4,
  названия дорожек и длительность Matroska своим разбором EBML; проверка -
  тест Rust на разборе Matroska и сверка с PyAV в tests/ (CI macOS)
- [x] 3.2 Команда `decode` с пересчётом частоты и сведением каналов, AAC -
  rusty_aac с вычетом задержки кодировщика, оборванный файл - до последнего
  блока; проверка - сверка с PyAV по длительности (50 мс: хвост
  DiscardPadding в Matroska), сдвигу (не больше 5 мс) и корреляции после
  выравнивания на долю отсчёта (0.99, Opus - 0.97) на всех эталонных файлах,
  tests/test_audiofile_pyav.py
- [x] 3.3 audiofile.py, transcribe.py, daemon.py вызывают помощник вместо
  PyAV, ошибки - те же сообщения; проверка - test_transcribe, test_blackbox
  и сценарии 2.2 с моделями проходят, память при чтении часа записи не
  больше, чем на 0.19.0

## 4. Запись wav и Ogg Opus в помощнике

- [x] 4.1 Команда `encode` для wav и `.ogg`/`.opus` (OpusHead, OpusTags,
  granule, pre-skip); проверка - ffprobe видит Opus 48 кГц моно, файл
  читается обратно `decode`, длительность совпадает до 20 мс, opusinfo (если
  есть) без предупреждений
- [x] 4.2 tts.write_audio пишет через помощник; проверка - сценарии
  "Формат файла say -o" для wav и ogg, test_tts

## 5. m4a и mp3 у say -o

- [x] 5.1 Записать решения владельца в design.md и спецификацию; проверка -
  `openspec validate native-audio-files --strict`
- [x] 5.2 mp3 через LAME в помощнике, если владелец его оставил, иначе убрать
  из `say -o`, MCP `say` и справки; проверка - сценарии `say -o` для mp3 и
  текст лицензии LAME в пакете помощника, либо обновлённые
  tests/golden/cli.json и mcp.json
- [x] 5.3 m4a: AAC-LC rusty_aac, упаковка MP4 с esds и edit list; проверка -
  сценарии `say -o` для m4a, ffprobe видит AAC LC, сдвиг при чтении обратно
  не больше 5 мс

## 6. Зависимости и выпуск

- [x] 6.1 `av` только для macOS (`sys_platform == 'darwin'`), uv.lock
  обновлён; проверка - CI на Linux и Windows без PyAV в окружении проходит
- [x] 6.2 Лицензии крейтов и libopus - в пакете bormotograf-native;
  проверка - файлы лицензий видны в собранном .whl

## 7. Проверка на машинах трёх ОС

- [ ] 7.1 Linux, Windows (домашний PC) и тестовый Mac: `bormo transcribe` на
  эталонных файлах и `bormo say -o` во всех форматах без ffmpeg в PATH;
  проверка - итог по каждой ОС в комментарии к #232

## 8. Документация

- [x] 8.1 docs/index.md ("transcribe: файлы в текст", "say: текст
  голосом", "Распознавание"): форматы перечислены явно вместо "любой, который
  понимает ffmpeg"; docs/changes.md, "Не выпущено"; справка `transcribe` и
  `say`; skills/bormo и llms.txt, если меняется список форматов `say -o`;
  проверка - `zensical build --strict` и test_blackbox (справка) проходят

## Workflow follow-up

- Архивировать изменение после вливания в main и зелёного CI.
