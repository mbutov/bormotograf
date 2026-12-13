# bormotograf-native

Нативный помощник [Бормотографа](https://mbutov.github.io/bormotograf/): то,
что требует API macOS и Windows и до чего Python не достаёт.

Сейчас он умеет:

* macOS 14.2+: звук выхода без BlackHole (Core Audio process tap).
* macOS 12.3+: экран через ScreenCaptureKit - `bormo record` пишет звонок
  без ffmpeg.
* macOS: микрофон (вход Core Audio) - от имени приложения, без процесса
  Python.
* macOS: приложение "Бормотограф" (`bormo-native host`) - разрешения на
  микрофон, звук и экран получает оно, а не терминал.
* Windows: иконка и сведения о версии в `bormo-native.exe`.

Отдельно не ставится: его ставит `bormotograf` сам.
Новая версия выходит, только когда он менялся, вместе с bormotograf той же
версии; следующие выпуски bormotograf ставят её, пока помощник не изменится.
Исходники - каталог `native/` репозитория
[mbutov/bormotograf](https://github.com/mbutov/bormotograf).
