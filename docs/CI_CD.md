# CI/CD

Этот документ описывает как мы проверяем качество кода и собираем проект.

## Ручные проверки

- Формат: `black --check .`
- Линт: `ruff check .`
- Типы: `mypy .`
- Тесты: `pytest -q`

## GitHub Actions

Файл workflow: `.github/workflows/ci.yml`

Что делает:

1. Устанавливает Python 3.12 и `uv`
2. Ставит зависимости: `uv sync --frozen --extra dev`
3. Проверяет формат: `black --check .`
4. Линтит: `ruff check .`
5. Прогоняет `mypy .`
6. Запускает `pytest -q --cov`
7. (Отдельная job) Сборка Docker-образа API: `docker/build-push-action`

## Политика форматирования

- Источник правды — Black; длина строки 80. Ruff не форматирует код, только линтит.
- В PyCharm рекомендуется включить «Reformat with Black», чтобы Option+Cmd+L запускал Black.

## Замечания по типам

- SQLModel/SQLAlchemy иногда конфликтуют с сигнатурами MyPy. Мы используем точечные решения:
    - `sa_column=Column(SAJSON)` для полей с dict → JSON
    - В `enqueue_download` применяем `Session.query(...).filter_by(...)` для совместимости с MyPy.
    - В админке SQLAdmin используем `model = Job` как атрибут класса `JobAdmin`.
