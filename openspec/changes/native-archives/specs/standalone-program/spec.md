# Spec

## ADDED Requirements

### Requirement: Архив программы

Выпуск MUST содержать архивы для Linux x86_64 и aarch64, macOS, Windows x64 и
arm64 и файл с их суммами SHA-256.
Распакованная программа MUST работать из любого каталога без установки чего-либо
ещё.

#### Scenario: Linux

* **WHEN** архив распакован, выполнена `bin/bormo say -o ответ.wav "текст"`
* **THEN** модели скачаны, файл записан, код выхода - 0

#### Scenario: macOS

* **WHEN** архив скачан curl, распакован, выполнена `bin/bormo --version`
* **THEN** напечатана версия выпуска, на Mac с Intel и с Apple Silicon

#### Scenario: Windows

* **WHEN** архив распакован, выполнена `bormo.exe --version`
* **THEN** напечатана версия выпуска

#### Scenario: Лицензии

* **WHEN** архив распакован
* **THEN** в нём есть лицензия bormo и лицензии библиотек, вошедших в программу

### Requirement: Silero без Python

Программа без Python MUST отказать с объяснением, если голос - Silero.

#### Scenario: Голос Silero

* **WHEN** программа без Python выполняет `bormo say --engine silero "текст"`
* **THEN** в stderr сказано, с какой установкой bormo говорит Silero, код
  выхода - 1

## REMOVED Requirements

### Requirement: Возможности, которым нужен Python

**Reason**: обновляться программа без Python теперь умеет сама, Python нужен
только Silero.
**Migration**: требование "Silero без Python" и "Обновление программы из архива"
в `program-update`.
