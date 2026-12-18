# LMS API: JWT и права доступа

## Развёртывание и GitHub Actions

Инструкции по подготовке Ubuntu-сервера, SSH, firewall, Secrets и запуску
находятся в [deploy/README.md](deploy/README.md).
Workflow `.github/workflows/ci-deploy.yml` выполняет тесты → линт → сборку
и проверку контейнеров → деплой. В PR деплой пропускается, в `main` включён.
Серверный стек использует Gunicorn и Nginx, PostgreSQL, Redis, worker и Beat.
Шаблон серверных настроек находится в `.env.template`.
`GET /health/` возвращает 200 при доступной базе и 503 при её отказе.
Состояние реального сервера определяется результатом job `deploy`, а не
наличием конфигурации в репозитории.

## Запуск всего проекта через Docker Compose

Нужны Docker Engine и Docker Compose v2 или новее с поддержкой Linux-контейнеров.
Выполняйте команды из каталога, где находятся `manage.py` и `docker-compose.yml`.
Для первого запуска скопируйте `.env.docker.example` в `.env` и задайте свои
`DJANGO_SECRET_KEY` и `POSTGRES_PASSWORD`. Если `.env` уже существует, перенесите
в него настройки из примера, сохранив свои ключи Stripe и параметры почты.

```powershell
Copy-Item .env.docker.example .env
docker compose up --build -d
```

Compose запускает PostgreSQL, Redis, применение миграций, Django, Celery worker
и Celery Beat. Приложение и задачи ждут готовности базы и Redis и успешного
завершения миграций. Для учебного запуска Django использует `runserver --noreload`.

Откройте [Swagger UI](http://localhost:8000/api/docs/),
[ReDoc](http://localhost:8000/api/redoc/) или [админку](http://localhost:8000/admin/).
Для администратора и группы модераторов выполните следующие команды.

```powershell
docker compose exec web python manage.py loaddata moderators
docker compose exec web python manage.py createsuperuser
docker compose ps -a
docker compose logs -f web worker beat
```

Внешний доступ к Django ограничен адресом `127.0.0.1` и портом `WEB_PORT`
(по умолчанию 8000). PostgreSQL и Redis доступны внутри сети Compose через
`expose` по адресам `db:5432` и `redis:6379`.
Worker, Beat и миграции используют эту же сеть.
Настройки Django и Celery передаются через `env_file: .env`, параметры
PostgreSQL Compose берёт из этого же файла.

Данные базы, Redis с AOF и расписание Beat сохраняются в отдельных именованных
volumes `postgres_data`, `redis_data` и `beat_data`. Команда остановки сохраняет их.

```powershell
docker compose down
```

Для повторного запуска используйте `docker compose up -d`.
Для запуска после изменений кода используйте `docker compose up --build -d`.
Команда `docker compose down -v` удаляет volumes вместе с данными.
Масштабировать Beat для одного расписания до нескольких процессов не следует.

Письма по умолчанию выводятся в логи worker. Для SMTP и Stripe заполните
переменные из `.env.docker.example`. При смене `WEB_PORT` также измените порт
в `STRIPE_SUCCESS_URL` и `STRIPE_CANCEL_URL`.
В контейнерах `localhost` обозначает сам контейнер, поэтому адреса базы и Redis
в примере используют имена сервисов.

Проверка конфигурации и приложения.

```powershell
docker compose config --quiet
docker compose exec web python manage.py check
docker compose exec web python manage.py test
```

Тесты Django создают отдельную тестовую базу в PostgreSQL. Для обычного локального
запуска без контейнеров используйте `.env.example`. При отсутствии
`DATABASE_ENGINE=postgresql` проект использует SQLite.

## Celery, Redis и периодические задачи

Настройки читаются из `.env` в корне проекта через python-dotenv.
Переменные окружения процесса имеют приоритет. При первом запуске скопируйте
`.env.example` в `.env` и настройте `CELERY_BROKER_URL`,
`CELERY_RESULT_BACKEND` и параметры почты. Файл `.env` исключён из Git.

Нужен работающий Redis. Пример использует базы Redis 0 для брокера и 1 для результатов.
Django и Celery используют одну таймзону `DJANGO_TIME_ZONE`, по умолчанию
`Europe/Moscow`. Встроенный Celery Beat ежедневно в 03:00 запускает задачу
`lms.tasks.deactivate_inactive_users`. Для этого расписания запускайте один процесс Beat.

После установки зависимостей и миграций откройте отдельные терминалы в каталоге проекта.

```powershell
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
python manage.py migrate
python manage.py runserver
```

Worker для локальной проверки в Windows.

```powershell
python -m celery -A config worker --loglevel=info --pool=solo
```

Для Linux можно использовать стандартный пул worker. Beat запускается отдельной командой.

```powershell
python -m celery -A config beat --loglevel=info
```

После успешного PUT или PATCH курса либо его урока контроллер вызывает
`notify_course_updated.delay_on_commit(course_id)`. Задача публикуется после фиксации
транзакции. При ошибке валидации, отказе доступа или откате транзакции она не публикуется.
Задача отправляет отдельное письмо каждому активному подписчику именно этого курса.
Адреса других подписчиков в письмо не попадают. Ошибка отправки видна как ошибка задачи.

Поле курса `updated_at` доступно только для чтения. Перед обновлением контроллер
сравнивает `timezone.now() - updated_at` с четырьмя часами. При интервале меньше четырёх
часов письмо не ставится в очередь. При интервале от четырёх часов ставится одна задача.
Любая успешная правка курса или урока обновляет `updated_at`, поэтому последовательные
частые правки откладывают следующее уведомление. Создание курса также устанавливает
начальную дату. При переносе урока проверяются оба затронутых курса.

По умолчанию письма выводятся в консоль worker. Для отправки через SMTP задайте
`EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` и заполните
`EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`,
`EMAIL_USE_TLS` и `DEFAULT_FROM_EMAIL`.

Периодическая задача блокирует активных пользователей, чей `last_login` старше
одного календарного месяца. Для пользователей без входов используется `date_joined`.
Ровно месяц не считается превышением срока. Все подходящие пользователи обновляются
одним SQL UPDATE. Успешный вход через JWT обновляет `last_login`.

## Документация и оплата курсов

После установки зависимостей и применения миграций доступны
Swagger UI по `/api/docs/`, ReDoc по `/api/redoc/` и OpenAPI по `/api/schema/`.
Для защищённых запросов в Swagger нажмите Authorize и введите JWT access.
Схема описывает параметры, тела запросов, ответы и ошибки.

Цена курса задаётся владельцем через поле `price`, например `125.49`.
Старые курсы имеют цену 0, перед оплатой установите положительную цену.
Валюта задаётся на сервере, по умолчанию USD. При передаче в Stripe сумма
умножается на 100, так что 125.49 превращается в 12549 центов.

Настройте переменные окружения по образцу `.env.example`. Настройки читаются
из окружения процесса. Для PowerShell можно задать их так.

```powershell
$env:STRIPE_SECRET_KEY = "sk_test_ваш_тестовый_ключ"
$env:STRIPE_CURRENCY = "usd"
$env:STRIPE_SUCCESS_URL = "http://localhost:8000/api/docs/?session_id={CHECKOUT_SESSION_ID}"
$env:STRIPE_CANCEL_URL = "http://localhost:8000/api/docs/"
python manage.py runserver
```

Ключ получите в тестовом окружении Stripe. Данные настоящих карт для учебной проверки
не нужны. После открытия checkout_url используйте тестовую карту из документации Stripe.
URL возврата задаются сервером и должны вести на вашу страницу результата.
В примере они ведут на Swagger UI.

| Запрос | Результат |
| --- | --- |
| POST /api/payments/ | Покупка курса, тело `{"course": 1, "request_id": "UUID"}` |
| GET /api/payments/ | Пагинированный список своих платежей |
| GET /api/payments/{id}/ | Сохранённые данные своего платежа |
| POST /api/payments/{id}/sync/ | Получение актуального статуса из Stripe и сохранение в модели |

POST покупки возвращает данные платежа и `checkout_url`. Запись хранит пользователя,
курс, снимок цены и названия, валюту, ID продукта, цены и сессии Stripe, ссылки
и статусы. Цена и владелец платежа определяются сервером. Оплатить может любой
авторизованный пользователь по ID курса.

Повторите тот же `request_id` после сетевой ошибки, чтобы продолжить покупку.
Для новой покупки используйте новый UUID. Если UUID не передан, он генерируется сервером.
При ошибке Stripe возвращается 503. Уже созданные этапы сохраняются вместе с
`payment_id` и `request_id` для повтора. Платежи доступны только создавшему их пользователю.
Пользователь и курс с платежами защищены от удаления, API возвращает 400.

Статус сессии может быть `open`, `complete` или `expired`, статус оплаты —
`unpaid`, `paid` или `no_payment_required`. До создания сессии статус записи
`pending`, после сбоя создания — `failed`. Синхронизация выполняется явным запросом
к `sync/`. Переход на success_url сам по себе не подтверждает оплату.

Интеграционные тесты Stripe используют моки SDK. Для проверки в тестовом Stripe
задайте свой ключ и пройдите Checkout по возвращённой ссылке.

```powershell
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py loaddata moderators
python manage.py createsuperuser
python manage.py runserver
python manage.py test
```

Откройте /admin/ и добавьте нужного пользователя в группу Moderators.
Права группы на API заданы в контроллерах, поэтому Django admin permissions
для работы API не требуются.

| Маршрут | Действие |
| --- | --- |
| POST /api/users/ | Регистрация: username, email, password |
| POST /api/token/ | Вход: username, password. Ответ содержит access и refresh |
| POST /api/token/refresh/ | Обновление access: refresh |
| GET /api/users/ | Список публичных профилей |
| GET /api/users/{id}/ | Чтение профиля |
| PUT, PATCH, DELETE /api/users/{id}/ | Изменение и удаление своего профиля |
| /api/courses/, /api/lessons/ | Списки, создание, просмотр, изменение и удаление |

Во все защищённые запросы передавайте Authorization: Bearer <access>.
Для курса укажите title и при необходимости description. Для урока также
укажите course (ID курса). Владелец определяется сервером. Урок можно
привязать только к курсу того же владельца. Удаление курса удаляет его уроки.

Обычный пользователь видит и изменяет только свои курсы и уроки.
Модератор читает и редактирует любые, но не создаёт и не удаляет их.
Чужие профили содержат только id, username и first_name. Пароль не
возвращается в ответах. Платёжные данные в проекте не хранятся.

Для запуска вне локального окружения задайте DJANGO_DEBUG=0,
DJANGO_SECRET_KEY и DJANGO_ALLOWED_HOSTS через переменные окружения.

В названии и описании курса или урока разрешены обычный текст и ссылки
на youtube.com и его поддомены. У урока есть необязательное поле `video_url`
для HTTP(S)-ссылки, например `https://www.youtube.com/watch?v=abc123`.
При ссылке на сторонний сайт API возвращает 400 с ошибкой в соответствующем поле.
Списки курсов и уроков поддерживают
`?page=2&page_size=5`. По умолчанию возвращается 10 записей, максимум 50.

`POST /api/courses/{id}/subscription/` без тела переключает подписку текущего пользователя.
Первый запрос создаёт подписку и возвращает 201, повторный снимает её и возвращает 200.
В обоих ответах есть сообщение `detail` и новое значение `is_subscribed`.
Для явной отписки также доступен `DELETE` по тому же адресу. При отсутствии подписки он возвращает 404.
Подписаться можно на любой существующий курс по его ID. В списке доступных курсов
и в карточке курса `is_subscribed` показывает подписку пользователя, выполнившего запрос.

Для проверки в Postman запустите локальный сервер, импортируйте
[коллекцию подписок](postman/subscriptions.postman_collection.json) и выполните её целиком в Collection Runner.
Переменная `baseUrl` по умолчанию указывает на `http://127.0.0.1:8000`.
Коллекция регистрирует временного пользователя, получает JWT, проверяет подписку в карточке
и списке курсов, снимает подписку и удаляет созданные данные.

Отчёт о покрытии сохранён в `coverage.txt`. Для повторной проверки:

```powershell
python -m pip install -r requirements-dev.txt
python -m coverage run --source=lms,config manage.py test
python -m coverage report -m --omit="*/test*.py" > coverage.txt
```
