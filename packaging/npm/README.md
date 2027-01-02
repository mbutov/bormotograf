# Бормотограф (bormo)

Локальное распознавание и синтез русской речи: голосовой разговор с агентом,
расшифровка звонков и встреч, озвучка текста.
Всё считается на вашем компьютере.

```bash
npm install -g bormotograf
bormo setup      # модели, около 320 МБ
bormo --help
```

Без установки - `npx bormotograf --help`.

Программа готовая, Python не нужен.
Системы: Linux (glibc 2.17 и новее) и Windows на x64 и arm64, macOS.
Голосов Silero в ней нет, с ними - установка через uv.

Обновить - `npm install -g bormotograf@latest`.
Документация - <https://mbutov.github.io/bormotograf/>.
