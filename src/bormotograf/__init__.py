"""Распознавание и синтез русской речи на своём компьютере."""

from importlib.metadata import PackageNotFoundError, version

try:  # версия - одна, из pyproject.toml через метаданные установленного пакета
    __version__ = version("bormotograf")
except PackageNotFoundError:  # исходники без установки
    __version__ = "неизвестна"
