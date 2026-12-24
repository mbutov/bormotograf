"""Заглушка старого места bormotograf.sysmute (#223): удалить в 0.21.0 (#226).

Команду `python -m bormotograf.sysmute unmute ID` (и `volume ID X`) bormo до
0.19.0 сохранял на случай сбоя, а выполняет её сторож или следующий запуск
фонового процесса - возможно, уже новой версией после `bormo update`. Без
заглушки микрофон остался бы выключенным.
"""

if __name__ == "__main__":
    import runpy

    runpy.run_module("bormotograf.system.sysmute", run_name="__main__")
