# Proposal

## Why

Этап 2 переноса bormo на Rust (#233, план - #230), вторая половина: синтез
голосами Piper.
Без него `say` не может обойтись без Python.

## What Changes

* Помощник `bormotograf` получает команду `synth`: голос загружается один раз,
  дальше текст - в stdin, звук - в stdout.
* Python вызывает её вместо модуля sherpa_onnx.
* sherpa-onnx и sherpa-onnx-core закрепляются точной версией 1.13.8.

Вне изменения: голоса Silero (torch) и их ударения, распознавание,
скачивание моделей - на Python до следующих этапов.

## Capabilities

### New Capabilities

* `speech-synthesis`: синтез речи голосами Piper: голоса, скорость, паузы,
  ошибки.

### Modified Capabilities

Нет.

## Impact

* Обещание совместимости 1.0 не задето: ключи `say`, голоса и форматы прежние.
* Лицензии не меняются: espeak-ng (GPL) - в библиотеке из пакета
  sherpa-onnx-core, как и раньше, в помощнике его кода нет.
* Код: native/bormotograf/src/voice, src/bormotograf/voice/piper.py, tts.py.
