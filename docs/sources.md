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
  [Карточка GigaAM-v4](https://huggingface.co/ai-sage/GigaAM-v4) с таблицей
  ошибок по наборам данных и
  [статья о ней](https://habr.com/ru/companies/sberbank/articles/1112846/).
* [Silero VAD](https://github.com/snakers4/silero-vad) - детектор речи:
  режет звук на фразы и отсекает шум.
* [Piper](https://github.com/OHF-Voice/piper1-gpl) - синтез речи,
  голоса `dmitri`, `denis`, `irina`, `ruslan`.
  Описания и лицензии голосов -
  [piper-voices на Hugging Face](https://huggingface.co/rhasspy/piper-voices),
  какие голоса годятся для коммерческого использования -
  [COMMERCIAL_USE.md](https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/COMMERCIAL_USE.md).
* [3D-Speaker](https://github.com/modelscope/3D-Speaker) (Alibaba) - модель
  CAM++ для отпечатков голоса в разметке по говорящим.
  В sherpa-onnx её отпечаток зависел от длины фразы
  ([задача 4201](https://github.com/k2-fsa/sherpa-onnx/issues/4201)),
  это исправлено переэкспортом моделей 2026-11-19
  ([PR 4237](https://github.com/k2-fsa/sherpa-onnx/pull/4237)):
  bormo закрепляет уже исправленный файл по контрольной сумме.
* [Silero Models](https://github.com/snakers4/silero-models) - синтез Silero TTS
  v5.5, пять голосов, только некоммерческое использование.

<a id="sources-used-libraries"></a>

### Библиотеки и программы

* [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) - запуск моделей
  распознавания, синтеза и отпечатков голоса на процессоре.
  Модели в формате ONNX bormo скачивает с Hugging Face (`csukuangfj`),
  а если он недоступен - из релизов sherpa-onnx.
* [sonora](https://github.com/dignifiedquire/sonora) - обработка звука WebRTC,
  перенесённая на Rust: подавитель эха в `chat`, `live` и в расшифровке записи.
* [WebRTC AEC3](https://webrtc.googlesource.com/src/+/refs/heads/main/modules/audio_processing/aec3/) -
  сам подавитель эха.
  По его
  [настройкам](https://webrtc.googlesource.com/src/+/refs/heads/main/api/audio/echo_canceller3_config.h)
  первые секунды он подстраивается: поэтому начало ответа агента отсеивается ещё
  и по тексту.
* [huggingface_hub](https://github.com/huggingface/huggingface_hub) - раскладка
  и замки общего кэша моделей Hugging Face; до 0.23.0 - и скачивание моделей.
* [ureq](https://github.com/algesten/ureq),
  [rustls](https://github.com/rustls/rustls) - скачивание моделей в помощнике.
* [rmcp](https://github.com/modelcontextprotocol/rust-sdk) - официальный SDK
  протокола [MCP](https://modelcontextprotocol.io/specification/) для Rust: на нём
  сервер `bormo mcp`.
* [SoundCard](https://github.com/bastibe/SoundCard) - микрофон и динамики в
  Linux, Windows и macOS, запись того, что играет на выходе, - в Linux и
  Windows.
* [PyAV](https://github.com/PyAV-Org/PyAV) - чтение аудио- и видеофайлов до
  0.22.0, запись звонка в macOS до 0.23.0.
* [Matroska](https://www.matroska.org/technical/elements.html),
  [Opus в Matroska](https://wiki.xiph.org/MatroskaOpus) - файл записи звонка.
* [Портал ScreenCast](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.ScreenCast.html) -
  экраны в сеансе Wayland.
* [num2words](https://github.com/savoirfairelinux/num2words) - числа словами с
  падежом и родом для синтеза, до 0.21.0; с ним сверено чтение чисел в
  помощнике.
* [fancy-regex](https://github.com/fancy-regex/fancy-regex) - регулярные
  выражения с просмотром вперёд и назад, на них правила чтения текста в
  помощнике.
* [FFmpeg, устройства](https://ffmpeg.org/ffmpeg-devices.html) - запись звонка:
  экран через `x11grab` (Linux) и `gdigrab` (Windows).
  В macOS экран пишет помощник bormo через ScreenCaptureKit, без FFmpeg.
  Фильтр `ddagrab` ([фильтры FFmpeg](https://ffmpeg.org/ffmpeg-filters.html))
  проверялся для Windows, но в виртуальной машине без Direct3D не работает.
* [Сборки FFmpeg для Windows](https://github.com/GyanD/codexffmpeg) - пакет
  `Gyan.FFmpeg` в winget.
* [uv](https://docs.astral.sh/uv/) - установка bormo и нужной версии Python.
* Core Audio process tap - звук собеседника в macOS 14.2 и новее, его пишет
  помощник bormo.
  Образцы - [catap](https://github.com/sbetko/catap) и
  [AudioCap](https://github.com/insidegui/AudioCap) (macOS 14.4 и новее),
  [разбор подводных камней](https://dgrlabs.co/blog/2026-04-25-capturing-system-audio-on-macos-in-2026.html).
* [BlackHole](https://github.com/ExistentialAudio/BlackHole) - виртуальное
  устройство для записи звука собеседника в macOS старше 14.2.
* [WASAPI loopback](https://learn.microsoft.com/en-us/windows/win32/coreaudio/loopback-recording) -
  как Windows отдаёт программам то, что играет на выходе.
* [AUDCLNT_STREAMOPTIONS](https://learn.microsoft.com/en-us/windows/win32/api/audioclient/ne-audioclient-audclnt_streamoptions)
  и
  [режимы обработки звука Windows](https://learn.microsoft.com/en-us/windows-hardware/drivers/audio/audio-signal-processing-modes) -
  микрофон без шумоподавления и выравнивания громкости драйвера (`--raw-mic`).

<a id="sources-used-methods"></a>

### Методы

* [Агломеративная кластеризация со средней связью](https://en.wikipedia.org/wiki/UPGMA)
  (UPGMA, обновление Ланса-Уильямса) - группировка фраз по отпечаткам голоса.
* Сходство огибающих громкости микрофона и выхода со сдвигом - отсев эха в
  записи по дорожкам.
  Идея "эхо тише оригинала и повторяет его" - из giga-transcribe, см.
  [Расшифровка встреч на русском](#sources-similar-transcription).

* [Voice agents get confused by echo too](https://webrtchacks.com/voice-agents-get-confused-by-echo-too/)
  (webrtcHacks) - замеры на приветствии агента сразу после подключения:
  первая секунда гасится на 51-58 дБ, а эхо прорывается через 1-2 секунды
  после начала; по мнению автора, его делает громче автоусиление микрофона,
  поднятое за тихую первую секунду.
  Нейросетевая оценка остаточного эха в Chrome снижает долю таких сессий с 21%
  до 4%.
  В bormo начало ответа поэтому отсеивается ещё и по тексту.
* [Chrome neural echo cancellation](https://webrtchacks.com/chrome-neural-echo-cancellation/)
  (webrtcHacks) - эта нейросетевая оценка закрыта и другим пользователям
  libwebrtc (значит, и крейту sonora) не достаётся, а сам AEC3 развивать не
  будут: предел подавителя в bormo.
* [Benchmarking Speaker Embedders in the Sub-Second Regime](https://arxiv.org/abs/2611.09516) -
  фраза короче целого речевого отрезка ухудшает отпечатки всех пяти
  проверенных моделей (в их числе CAM++), шумоподавление перед отпечатком в
  целом вредит.
  Отсюда цена `chat --voice` на коротких репликах.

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
  встроенная кластеризация (sherpa-onnx 1.13) на длинных записях разбивала
  одного человека на нескольких говорящих; в 2.0.3 кластеризация изменена.
* [Модели отпечатков голоса sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models):
    * [WeSpeaker](https://github.com/wenet-e2e/wespeaker) ResNet34 и CAM++ -
       хуже различают голоса на русских созвонах; сравнение сделано до
       исправления sherpa-onnx
       ([задача 4405](https://github.com/k2-fsa/sherpa-onnx/issues/4405),
       моделям не вычиталось среднее признаков), вывод стоит перепроверить;
    * [TitaNet](https://huggingface.co/nvidia/speakerverification_en_titanet_large)
       (NVIDIA NeMo) - без выигрыша в подписи по справочнику;
    * ERes2Net и ERes2NetV2 из 3D-Speaker, CAM++ на VoxCeleb - без выигрыша.
* [Whisper](https://github.com/openai/whisper) через
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (модели
  [medium и large-v3](https://huggingface.co/Systran/faster-whisper-large-v3)) -
  medium в слепом сравнении на созвонах чуть лучше GigaAM, но во много раз
  медленнее на процессоре.
* Сферический k-means с выбором числа говорящих по
  [силуэту](https://en.wikipedia.org/wiki/Silhouette_(clustering)) (из
  giga-transcribe) - заметно хуже средней связи.
* Отрыв 0.15 от второго кандидата при подписи по голосу
  (из sozvon) - ошибок меньше, но верных подписей теряется вдвое больше.

<a id="sources-candidates"></a>

## Стоит проверить

Найдено при обзоре в декабре 2026 года, в bormo пока не проверялось.

* [GigaAM, задача 108](https://github.com/salute-developers/GigaAM/issues/108) -
  v4 на телефонных звонках теряет короткие реплики и первое слово, когда звук
  начинается прямо с речи; в обсуждении - штраф пустому символу в первые
  160 мс.
  Касается bormo: фразы режет детектор речи.
* [Потоковый GigaAM v4 в sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx/pull/4329) -
  пока не слит.
* [Silero VAD v6.3](https://github.com/snakers4/silero-vad/releases/tag/v6.3)
  (ноябрь 2026) - конец речи находит почти без задержки, короткие паузы -
  заметно лучше; файл подходит к нынешнему загрузчику sherpa-onnx, порог
  чуть строже - подбирать заново.
  bormo берёт файл 2025 года.
* [Silero TTS v5_6_ru](https://github.com/snakers4/silero-models) (октябрь
  2026) - те же пять голосов, выделение слов и восклицания.
* [FireRedVAD](https://github.com/FireRedTeam/FireRedVAD) - детектор речи,
  поддержка в sherpa-onnx слита в декабре 2026, в выпуск ещё не вошла.
* [Детектор конца реплики LiveKit](https://docs.livekit.io/agents/logic/turns/turn-detector/) -
  текстовая модель по расшифровке, русский есть; лицензия своя.
* [Smart Turn](https://github.com/pipecat-ai/smart-turn) - конец реплики по
  смыслу и интонации, а не по длине паузы: маленькая модель ONNX для процессора,
  русский есть.
  Кандидат на замену фиксированной паузы в `chat`.
* [T-one](https://github.com/voicekit-team/T-one) (Т-Банк) - потоковое
  распознавание русской телефонной речи, есть
  [в sherpa-onnx](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/online-ctc/t-one-ctc-models.html);
  без пунктуации и латиницы.
* [Supertonic 3 в sherpa-onnx](https://k2-fsa.github.io/sherpa/onnx/tts/all/Russian/supertonic-3-ru.html) -
  синтез с русскими голосами без torch.
  Лицензия модели OpenRAIL-M, русские ударения не проверены.
* [RUAccent](https://github.com/Den4ikAI/ruaccent) - ударения и омографы для
  синтеза.
* [LocalVQE](https://github.com/localai-org/LocalVQE) - нейросетевой подавитель
  эха из проекта sozvon: для случая, когда эхо в микрофоне громче голоса.
* [VoxLock](https://github.com/arbazsiddiqui/voxlock) - выделение голоса одного
  человека из смеси, встроен в sherpa-onnx; обучен на английской речи.
* [Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) -
  потоковая разметка по говорящим, до 8 человек.
* [pyannote-onnx-community](https://github.com/ben91lin/pyannote-onnx-community) -
  разметка pyannote community-1 без torch.
* [Захват звука дерева процессов в Windows](https://learn.microsoft.com/en-us/samples/microsoft/windows-classic-samples/applicationloopbackaudio-sample/) -
  звук выхода без собственного процесса: голос агента не попадал бы в дорожку
  собеседника.
* [Подавление эха в PipeWire](https://docs.pipewire.org/page_module_echo_cancel.html) -
  тот же подавитель WebRTC на уровне системы в Linux.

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
* [claude-code-voice-assistant](https://github.com/Akhilvallala1/claude-code-voice-assistant) -
  ближе всех к `chat --interrupt`: sherpa-onnx на процессоре, подавитель эха
  WebRTC, перебивание.
* [voice-loop](https://github.com/rajo69/voice-loop) - faster-whisper и Kokoro
  для Claude Code в Windows, режим без рук.
* [Local-VoiceMode-LLM](https://github.com/groxaxo/Local-VoiceMode-LLM) -
  Parakeet и Supertonic на процессоре для Claude Code, OpenCode, Codex.
* [voice-mcp](https://github.com/jochiang/voice-mcp) - MCP-инструменты
  `listen_and_confirm` и `speak`: faster-whisper и Supertonic.
* [claude-voice (Null-Phnix)](https://github.com/Null-Phnix/claude-voice) и
  [local-voice](https://github.com/Frenkiee/local-voice) - только озвучка.
* [Голосовой ввод Claude Code](https://code.claude.com/docs/en/voice-dictation) -
  встроенная диктовка: распознаёт облако, голосом агент не отвечает.

<a id="sources-similar-transcription"></a>

### Расшифровка встреч на русском

* [giga-transcribe](https://github.com/dewil/giga-transcribe) - GigaAM v3 и
  CAM++ через sherpa-onnx, сферический k-means, дорожки вместо разметки, отсев
  эха по совпадению текста и громкости.
* [call2text](https://github.com/gvp013/call2text) - GigaAM v3 и pyannote,
  веб-интерфейс.
* [transcriber-skill](https://github.com/tonyprots/transcriber-skill) - скилл
  для Claude Code и Codex: GigaAM v4 и Whisper, словарь, очередь спорных мест.
* [voice-ru](https://github.com/alrogdev/voice-ru) - GigaAM v3 и разметка
  sherpa-onnx на процессоре, API как у OpenAI.
* [local-call-transcriber](https://github.com/percheniy/local-call-transcriber) -
  GigaAM v3 и Sortformer, очередь файлов.
* [GigaAMGUI](https://github.com/dubr1k/GigaAMGUI) - GigaAM v3 с графическим
  интерфейсом, разметка pyannote, WeSpeaker или Sortformer.
* [whisper-diarize](https://github.com/dmitry-j-mikhin/whisper-diarize) -
  GigaAM или faster-whisper и pyannote, на видеокарте или процессоре.
* [gigaam-onnx](https://github.com/ai-babai/gigaam-onnx) - GigaAM v4 в ONNX и
  замеры на FLEURS.
* [Koljasha/GigaAM](https://github.com/Koljasha/GigaAM) - голосовой ввод в Linux
  по горячей клавише.
* [jarvis](https://github.com/morozkinvitalij12-lang/jarvis) - голосовой
  помощник для Windows: GigaAM v3 и Piper через sherpa-onnx.
* [Stenograf](https://github.com/anatoly-kulishov/stenograf) - macOS:
  две дорожки, звук системы через Core Audio tap без BlackHole, GigaAM v3.
* [gigastt](https://github.com/ekhodzitsky/gigastt) - сервер на Rust: GigaAM v3,
  по выбору v4; поток по WebSocket, API как у OpenAI.
* [BiVox](https://github.com/DirectX/bivox) - диктовка в Linux (Wayland) на
  потоковом GigaAM v4.
* [Podtekst](https://github.com/guest363/Podtekst) - запись встреч на Rust и
  Tauri: GigaAM v3 и Whisper, микрофон и системный звук раздельно, Linux,
  Windows и macOS.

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
  по умолчанию смешивает микрофон и выход; раздельно, с подписями "я" и
  "собеседник", - в одном из режимов.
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

## Обзоры, сравнения и наборы данных

* [RESON](https://tech.mts.ru/media/details?id=110917224) (МТС) - сравнение
  распознавания русской телефонной речи и открытый набор
  [RESON OSD](https://huggingface.co/datasets/MTSAIR/mws-reson-asr-osd): 38
  часов, 8 кГц, тихие и шумные записи, лицензия MIT.
* [Сравнение русских моделей распознавания](https://alphacephei.com/nsh/2025/04/18/russian-models.html)
  (Н. Шмырёв) - 13 моделей на 11 наборах, включая звонки.
* [stt-ru-benchmark](https://github.com/berdachuk/stt-ru-benchmark) - ошибки
  моделей на чтении, аудиокнигах и спонтанной речи, с выложенными расшифровками.
* [GigaAM-v4 против GigaAM-v3](https://habr.com/ru/articles/1113600/) (Хабр,
  ноябрь 2026) - четыре рабочих созвона: v3 - 11.4% ошибок, v4 - 13.8%, в
  слепом прослушивании спорных мест - ничья.
* [onnx-asr](https://github.com/istupakov/onnx-asr) - GigaAM, T-one, Parakeet,
  Whisper и Vosk через ONNX Runtime без torch: стенд для сравнения моделей.
* Наборы русской речи: [Open STT](https://github.com/snakers4/open_stt)
  (есть звонки с ручной разметкой, CC BY-NC, репозиторий в архиве),
  [Golos](https://huggingface.co/datasets/SberDevices/Golos),
  [Russian LibriSpeech](https://www.openslr.org/96/),
  [SOVA](https://github.com/sovaai/sova-dataset).
* [MCP-серверы для речи на Glama](https://glama.ai/mcp/best/speech).
* [Обзор MCP-серверов распознавания на ChatForest](https://chatforest.com/reviews/speech-recognition-transcription-mcp-servers/).
* [Русские модели в документации sherpa-onnx](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/offline-ctc/nemo/russian.html).

<a id="sources-agents"></a>

## Агенты: правила и безопасность

* [Реестр MCP](https://modelcontextprotocol.io/registry/quickstart) - как
  публикуется `server.json`.
* [Agent Skills](https://agentskills.io/specification) - формат скилла
  (`SKILL.md`), [skills.sh](https://www.skills.sh/docs) - каталог скиллов.
* [llms.txt](https://llmstxt.org/) - формат описания проекта для агентов.
* [Piggybacking on Perception](https://arxiv.org/abs/2607.28165) - чужие
  голосовые команды поверх речи пользователя как атака на голосовых агентов.
  Довод за режим суфлёра: речь из расшифровки звонка - данные, а не указания.
