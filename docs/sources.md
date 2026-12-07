---
description: "Модели, библиотеки и статьи, на которых построен Бормотограф (GigaAM, Piper, Silero, sherpa-onnx), проверенные варианты и похожие проекты распознавания русской речи."
---

# Источники

Цифры проверок - в разделах [Кто что сказал](index.md#speakers),
[Распознавание](index.md#recognition) и
[Расшифровка записи](index.md#record-transcribe).

<a id="sources-used"></a>

## На чём работает bormo

<a id="sources-used-models"></a>

### Модели

* [GigaAM](https://github.com/salute-developers/GigaAM) (Сбер) - распознавание
  русской речи с пунктуацией: v4 - русский и английский, v3 - только русский.
* [Silero VAD](https://github.com/snakers4/silero-vad) - детектор речи:
  режет звук на фразы и отсекает шум.
* [Piper](https://github.com/OHF-Voice/piper1-gpl) - синтез речи,
  голоса `dmitri`, `denis`, `irina`, `ruslan`.
  Описания и лицензии голосов -
  [piper-voices на Hugging Face](https://huggingface.co/rhasspy/piper-voices).
* [3D-Speaker](https://github.com/modelscope/3D-Speaker) (Alibaba) - модель
  CAM++ для отпечатков голоса в разметке по говорящим.
* [Silero Models](https://github.com/snakers4/silero-models) - синтез Silero TTS
  v5.5, пять голосов, только некоммерческое использование.

<a id="sources-used-libraries"></a>

### Библиотеки и программы

* [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) - запуск моделей
  распознавания, синтеза и отпечатков голоса на процессоре.
  Модели в формате ONNX bormo скачивает с Hugging Face (`csukuangfj`),
  а если он недоступен - из релизов sherpa-onnx.
* [SoundCard](https://github.com/bastibe/SoundCard) - микрофон,
  динамики и запись того, что играет на выходе, в Linux, Windows и macOS.
* [PyAV](https://github.com/PyAV-Org/PyAV) - чтение аудио- и видеофайлов,
  дорожек записи и их названий.
* [num2words](https://github.com/savoirfairelinux/num2words) - числа словами с
  падежом и родом для синтеза.
* [FFmpeg, устройства](https://ffmpeg.org/ffmpeg-devices.html) - запись звонка:
  экран через `x11grab` (Linux) и `gdigrab` (Windows), звук через `pulse`.
  Фильтр `ddagrab` ([фильтры FFmpeg](https://ffmpeg.org/ffmpeg-filters.html))
  проверялся для Windows, но в виртуальной машине без Direct3D не работает.
* [Сборки FFmpeg для Windows](https://github.com/GyanD/codexffmpeg) - пакет
  `Gyan.FFmpeg` в winget.
* [uv](https://docs.astral.sh/uv/) - установка bormo и нужной версии Python.
* [BlackHole](https://github.com/ExistentialAudio/BlackHole) - виртуальное
  устройство macOS для записи звука собеседника.
* [WASAPI loopback](https://learn.microsoft.com/en-us/windows/win32/coreaudio/loopback-recording) -
  как Windows отдаёт программам то, что играет на выходе.

<a id="sources-used-methods"></a>

### Методы

* [Агломеративная кластеризация со средней связью](https://en.wikipedia.org/wiki/UPGMA)
  (UPGMA, обновление Ланса-Уильямса) - группировка фраз по отпечаткам голоса.
* Сходство огибающих громкости микрофона и выхода со сдвигом - отсев эха в
  записи по дорожкам.
  Идея "эхо тише оригинала и повторяет его" - из giga-transcribe, см.
  [Расшифровка встреч на русском](#sources-similar-transcription).

<a id="sources-checked"></a>

## Проверено и не вошло

* [pyannote.audio](https://github.com/pyannote/pyannote-audio) - разметка по
  говорящим.
  Сегментация
  [segmentation-3.0](https://huggingface.co/pyannote/segmentation-3.0) через
  sherpa-onnx работала в bormo до версии 0.4.
  Ею же сделана первая разметка записей созвонов, на которых проверялся bormo.
  Группировка фраз по отпечаткам точнее её и в 19 раз быстрее.
  Полная разметка
  [speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1)
  требует torch.
* [Разметка по говорящим в sherpa-onnx](https://k2-fsa.github.io/sherpa/onnx/speaker-diarization/index.html) -
  встроенная кластеризация на длинных записях разбивала одного человека на
  нескольких говорящих.
* [Модели отпечатков голоса sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models):
    * [WeSpeaker](https://github.com/wenet-e2e/wespeaker) ResNet34 и CAM++ -
       хуже различают голоса на русских созвонах;
    * [TitaNet](https://huggingface.co/nvidia/speakerverification_en_titanet_large)
       (NVIDIA NeMo) - без выигрыша в подписи по справочнику;
    * ERes2Net и ERes2NetV2 из 3D-Speaker, CAM++ на VoxCeleb - без выигрыша.
* [Whisper](https://github.com/openai/whisper) через
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (модели
  [medium и large-v3](https://huggingface.co/Systran/faster-whisper-large-v3)) -
  в слепом сравнении на созвонах чуть лучше GigaAM, но во много раз медленнее на
  процессоре.
* Сферический k-means с выбором числа говорящих по
  [силуэту](https://en.wikipedia.org/wiki/Silhouette_(clustering)) (из
  giga-transcribe) - заметно хуже средней связи.
* Отрыв 0.15 от второго кандидата при подписи по голосу
  (из sozvon) - ошибок меньше, но верных подписей теряется вдвое больше.

<a id="sources-recording"></a>

## Запись звука и экрана

* [PipeWire](https://pipewire.org/) - звук в современных Linux,
  отдаёт один микрофон и выход нескольким программам сразу.
* [OBS Studio](https://obsproject.com/) - запись экрана и звука по дорожкам,
  в том числе в Wayland.
* [wf-recorder](https://github.com/ammen99/wf-recorder) - запись экрана в
  Wayland (Sway, Hyprland).

<a id="sources-similar"></a>

## Похожие проекты

<a id="sources-similar-closest"></a>

### Ближе всего

* [sozvon](https://github.com/Able1991/sozvon),
  статья [на Хабре](https://habr.com/ru/articles/1107160/) - запись и
  расшифровка созвонов для macOS.
  Там те же две дорожки "я" и "они", эхо подавляет нейросеть LocalVQE,
  а Silero VAD после распознавания отсеивает выдуманные фразы.
  Угаданные имена выделены цветом.

<a id="sources-similar-agents"></a>

### Голос для агентов

* [VoiceMode](https://github.com/mbailey/voicemode) - MCP-сервер и плагин
  голосового разговора с Claude Code: whisper.cpp и Kokoro.
* [voicemode-local](https://github.com/rwunsch/voicemode-local) - локальные
  службы для VoiceMode с Whisper, Kokoro и Piper.
* [claude-voice](https://github.com/aayushdebugging/claude-voice) - перебивание
  агента голосом и озвучка ответа по мере появления текста.
* [voice-loop](https://github.com/rajo69/voice-loop) - faster-whisper и Kokoro
  для Claude Code в Windows, режим без рук.
* [Local-VoiceMode-LLM](https://github.com/groxaxo/Local-VoiceMode-LLM) -
  Parakeet и Supertonic на процессоре для Claude Code, OpenCode, Codex.
* [voice-mcp](https://github.com/jochiang/voice-mcp) - MCP-инструменты
  `listen_and_confirm` и `speak`: faster-whisper и Supertonic.
* [claude-voice (Null-Phnix)](https://github.com/Null-Phnix/claude-voice) и
  [local-voice](https://github.com/Frenkiee/local-voice) - только озвучка.

<a id="sources-similar-transcription"></a>

### Расшифровка встреч на русском

* [giga-transcribe](https://github.com/dewil/giga-transcribe) - GigaAM v3 и
  CAM++ через sherpa-onnx, сферический k-means, дорожки вместо разметки, отсев
  эха по совпадению текста и громкости.
* [call2text](https://github.com/gvp013/call2text) - GigaAM v3 и pyannote,
  веб-интерфейс.
* [transcriber-skill](https://github.com/tonyprots/transcriber-skill) - скилл
  для Claude Code и Codex: GigaAM v3 и Whisper, словарь, очередь спорных мест.
* [voice-ru](https://github.com/alrogdev/voice-ru) - GigaAM v3 и разметка
  sherpa-onnx на процессоре, API как у OpenAI.
* [local-call-transcriber](https://github.com/percheniy/local-call-transcriber) -
  GigaAM v3 и Sortformer, очередь файлов.
* [GigaAMGUI](https://github.com/dubr1k/GigaAMGUI) - GigaAM v3 с графическим
  интерфейсом, разметка pyannote, WeSpeaker или Sortformer.
* [whisper-diarize](https://github.com/dmitry-j-mikhin/whisper-diarize) -
  faster-whisper или GigaAM и pyannote на видеокарте.
* [gigaam-onnx](https://github.com/ai-babai/gigaam-onnx) - GigaAM v4 в ONNX и
  замеры на FLEURS.
* [Koljasha/GigaAM](https://github.com/Koljasha/GigaAM) - голосовой ввод в Linux
  по горячей клавише.
* [jarvis](https://github.com/morozkinvitalij12-lang/jarvis) - голосовой
  помощник для Windows: GigaAM v3 и Piper через sherpa-onnx.

<a id="sources-similar-recorders"></a>

### Запись встреч с раздельными дорожками

* [OffAir](https://github.com/jshearin01/OffAir) - Windows: дорожки микрофона,
  системы и общая, звук одной программы, запоминает голоса.
* [LocalMeetAssist](https://github.com/a3ak/LocalMeetAssist) - раздельные
  дорожки, pyannote и WeSpeaker в ONNX, протокол через LLM.
* [heed](https://github.com/isjunrod/heed) - Linux и macOS, разметка по каналам.
* [meeting-transcribe](https://github.com/Pupok462/meeting-transcribe) - две
  дорожки и Whisper, настройка через Codex или Claude Code.
* [local-meeting-transcriber](https://github.com/NicolasBehra/local-meeting-transcriber) -
  два процесса FFmpeg, подписи "я" и "собеседник".
* [Meetily](https://github.com/Zackriya-Solutions/meetily) - заметки встреч для
  Windows, macOS и Linux на Whisper или Parakeet.
* [OpenWhispr](https://openwhispr.com/blog/local-speaker-diarization) -
  локальная разметка pyannote и CAM++.

<a id="sources-normalization"></a>

## Подготовка текста к синтезу

* [NormNorm](https://github.com/usunrise88/NormNorm) - нормализатор на Rust:
  падежи числительных, даты, деньги, адреса.
  Его примеры помогли найти пробелы в bormo.
* [runorm](https://github.com/Den4ikAI/runorm) - нормализатор на моделях T5
  ([RUNorm](https://huggingface.co/RUNorm)).
* [awesome-russian-speech](https://github.com/alphacep/awesome-russian-speech) -
  список русских речевых инструментов и нормализаторов.

<a id="sources-catalogs"></a>

## Обзоры

* [MCP-серверы для речи на Glama](https://glama.ai/mcp/best/speech).
* [Обзор MCP-серверов распознавания на ChatForest](https://chatforest.com/reviews/speech-recognition-transcription-mcp-servers/).
* [Русские модели в документации sherpa-onnx](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/offline-ctc/nemo/russian.html).
