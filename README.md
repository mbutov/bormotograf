# Бормотограф

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mbutov/bormotograf/main/docs/assets/wordmark-dark.svg">
    <img alt="бормотограф" src="https://raw.githubusercontent.com/mbutov/bormotograf/main/docs/assets/wordmark-light.svg" width="420">
  </picture>
</p>

* [Описание](#overview)
* [Установка](#install)
* [Структура проекта](#structure)
* [Разработка](#development)
* [Сайт](#site)

<a id="overview"></a>

## Описание

Распознавание и синтез русской речи на своём компьютере, без облака и без
GPU.

* Голосовой разговор с агентом: вы говорите, агент отвечает текстом и
  голосом.
* Расшифровка звонка в реальном времени: ваш микрофон и собеседник
  раздельно.
* Записи встреч и голосовые в текст, с разметкой по говорящим и именами
  знакомых по голосу.
* Озвучка текста.

Документация: https://mbutov.github.io/bormotograf/

Описание для агентов: https://mbutov.github.io/bormotograf/llms.txt

<a id="install"></a>

## Установка

Linux и macOS:

```
curl -fsSL https://mbutov.github.io/bormotograf/install.sh | sh
```

Windows (PowerShell):

```
irm https://mbutov.github.io/bormotograf/install.ps1 | iex
```

Подробнее, в том числе подключение к агентам, - в документации.

<a id="structure"></a>

## Структура проекта

* `src/bormotograf` - код утилиты `bormo`.
* `skills/bormo` - скилл для агентов в формате Agent Skills.
* `docs/index.md` - документация, из неё собирается сайт.
* `llms.txt` - описание утилиты для агентов.
* `install.sh`, `install.ps1` - установщики, публикуются на сайте.
* `.github/workflows/ci.yml` - проверка пакета и сборка сайта.

<a id="development"></a>

## Разработка

Нужен [uv](https://docs.astral.sh/uv/).

```
uv sync
.venv/bin/bormo --help
```

Установить свою копию как команду: `uv tool install --force .`

<a id="site"></a>

## Сайт

Сайт https://mbutov.github.io/bormotograf/ собирается в GitHub Pages при
каждом изменении ветки `master`.

* `docs/index.md` превращается в `index.html`.
* Рядом кладутся `llms.txt`, установщики и архив скилла
  `bormo-skill.zip`.
