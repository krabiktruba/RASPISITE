## База данных и миграции (раунд 46)

Структура базы описывается моделями Django, а не SQL-скриптами. Скрипты
`database/create_db.py`, `add_*.py`, `limit_pairs.py`, `split_tags.py`
удалены.

### Первый запуск (или полное пересоздание базы)

1. Создать пустую базу (имя по умолчанию `schedule_db`):
   `psql -U postgres -c "CREATE DATABASE schedule_db"`
   Пересоздать: сначала `psql -U postgres -c "DROP DATABASE schedule_db"`.
2. Создать таблицы: `python manage.py migrate`
3. Заполнить справочники (курсы, смены, дни недели):
   `python manage.py init_reference`
4. Создать администратора и при желании загрузить демо-данные:
   `python database/seed_demo.py`

### После изменения моделей

1. `python manage.py makemigrations`
2. Посмотреть созданный файл в `schedule/migrations/` или `diary/migrations/`
   и добавить его в проект вместе с изменением модели.
3. `python manage.py migrate`

Тест `MigrationFilesTests` падает, если модели изменились, а миграция не
создана.

### Настройки окружения

Образец со всеми переменными (`DJANGO_DEBUG`, `DJANGO_SECRET_KEY`,
`DJANGO_ALLOWED_HOSTS`, `DJANGO_HTTPS`, `DB_NAME`, `DB_USER`,
`DB_PASSWORD`, `DB_HOST`, `DB_PORT`, `EMAIL_HOST_USER`,
`EMAIL_HOST_PASSWORD`) лежит в `env.example`. Перед показом сайта по сети
обязательно `DJANGO_DEBUG=0`, свой `DJANGO_SECRET_KEY` и
`DJANGO_ALLOWED_HOSTS`.

### Проверка

    python manage.py test --noinput --parallel

Карта покрытия тестами (необязательно):

    pip install coverage
    coverage run --source=schedule,diary manage.py test --noinput
    coverage report -m
