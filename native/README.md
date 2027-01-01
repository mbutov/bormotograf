# bormotograf-native

Нативный помощник [Бормотографа](https://mbutov.github.io/bormotograf/): то,
что требует API macOS и Windows и до чего Python не достаёт.

Сейчас он умеет:

* macOS 14.2+: звук выхода без BlackHole (Core Audio process tap).
* macOS 12.3+: экран через ScreenCaptureKit - `bormo record` пишет звонок
  без ffmpeg.
* macOS: микрофон (вход Core Audio) - от имени приложения, без процесса
  Python.
* macOS: приложение "Бормотограф" (`bormotograf host`) - разрешения на
  микрофон, звук и экран получает оно, а не терминал.
* Windows: иконка и сведения о версии в `bormotograf.exe`.
* Linux: звук для bormo на другой машине (`--ssh`): ответ кусками из ssh
  без разрывов на неровной сети (`bormotograf play`), микрофон и выход с
  отметками времени этой машины (`bormotograf listen`); PulseAudio или
  pipewire-pulse, libpulse-simple загружается при запуске.

Исполняемый файл `bormotograf` лежит в пакете `bormotograf_native`, а не среди
команд окружения: там `bormo` и `bormotograf` - команды самого bormotograf.
Отдельно не ставится: его ставит `bormotograf` сам.
Выходит вместе с bormotograf, той же версии.
Он же - готовая программа `bormo` без Python: архивы в
[выпусках](https://github.com/mbutov/bormotograf/releases).
Исходники - каталог `native/` репозитория
[mbutov/bormotograf](https://github.com/mbutov/bormotograf).
