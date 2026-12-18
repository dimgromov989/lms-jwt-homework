# Сервер и автоматическое развёртывание LMS

## Подготовка Ubuntu 24.04 LTS

Нужны сервер с публичным IP, Linux/amd64, SSH-доступ администратора и минимум
2 ГБ RAM. Команды этого раздела выполняются на сервере. На машине разработчика
создайте отдельный ключ CI через `ssh-keygen -t ed25519 -f lms_deploy`.
Публичный файл `lms_deploy.pub` установите в `authorized_keys` пользователя
`deploy`, приватный файл сохраните в GitHub Secret `DEPLOY_SSH_KEY`.
Для CI используется отдельный ключ без парольной фразы.

```bash
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2 ufw
sudo systemctl enable --now docker
sudo adduser --disabled-password --gecos '' deploy
sudo usermod -aG docker deploy
sudo install -d -m 700 -o deploy -g deploy /home/deploy/.ssh
sudo install -m 600 -o deploy -g deploy /dev/null /home/deploy/.ssh/authorized_keys
# Добавьте в authorized_keys строку из своего lms_deploy.pub.
sudo install -d -m 700 -o deploy -g deploy /srv/lms /srv/lms/releases
```

Группа docker даёт права управления хостом. Используйте отдельного пользователя
и отдельный сервер. После добавления группы откройте новую SSH-сессию и проверьте
`docker info` и `docker compose version`. Нужен Compose с поддержкой `up --wait`.

До изменения SSH проверьте вход по ключу в отдельном терминале, сохранив текущую
административную сессию. Создайте `/etc/ssh/sshd_config.d/00-lms.conf`.

```text
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
```

Выполните `sudo sshd -t`, проверьте фактические параметры через
`sudo sshd -T`, затем `sudo systemctl reload ssh`. Для нестандартного SSH-порта
добавьте `Port` в SSH-конфигурацию, откройте именно этот порт до reload и
передайте его в Secret. Здесь пример использует 22.

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
sudo ufw status verbose
```

Проверьте также firewall провайдера. У Docker опубликованные порты могут
обходить правила UFW. В production Compose опубликован только порт Nginx,
а 5432, 6379 и 8000 используют `expose`. Не добавляйте им `ports`.
С внешнего компьютера проверьте доступность 80 и закрытость 5432/6379/8000.

## GitHub Secrets и настройки

В Settings → Secrets and variables → Actions создайте следующие Secrets
в репозитории или в Environment `production`.

| Secret | Значение |
| --- | --- |
| DEPLOY_HOST | IP или DNS-имя сервера |
| DEPLOY_PORT | SSH-порт, по умолчанию 22 |
| DEPLOY_USER | deploy |
| DEPLOY_SSH_KEY | Полный приватный ключ CI, включая BEGIN/END |
| DEPLOY_KNOWN_HOSTS | Проверенная строка known_hosts для сервера |
| DEPLOY_ENV | Полное содержимое заполненного `.env.template` |

Отпечаток host key сверяйте с консолью сервера или доверенным администратором.
Для получения отпечатка на сервере используйте
`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.
Результат `ssh-keyscan -p 22 HOST` сверяйте с этим отпечатком перед сохранением
в `DEPLOY_KNOWN_HOSTS`. Workflow использует StrictHostKeyChecking=yes.

В `DEPLOY_ENV` заполните длинный случайный `DJANGO_SECRET_KEY`, отдельный
`POSTGRES_PASSWORD`, реальный IP/домен в `DJANGO_ALLOWED_HOSTS`, адреса CSRF
и возврата Stripe. Сохраните `localhost,127.0.0.1` для внутренних healthcheck.
При необходимости задайте SMTP и тестовый ключ Stripe. В `.env.template`
нет секретных значений. `.env` не коммитится и не включается в Docker-образ.
Не меняйте пароль существующего PostgreSQL только правкой `.env`, сначала
обновите пароль роли в самой базе.

Шаблон Nginx обслуживает HTTP на порту 80 для первичной проверки по IP.
Для работы с учётными данными через интернет настройте HTTPS с сертификатом
для своего домена. Добавьте TLS-server в `deploy/nginx.conf`, публикацию 443
и read-only mount сертификатов в Compose. Перенаправляйте HTTP на HTTPS,
кроме внутреннего `/health/`. Nginx должен сам устанавливать
`X-Forwarded-Proto`, как в текущей конфигурации. После проверки HTTPS задайте
`DJANGO_SECURE_SSL_REDIRECT=1`, `DJANGO_COOKIE_SECURE=1`, HTTPS-адреса CSRF и
Stripe. `DJANGO_HSTS_SECONDS` включайте после проверки сертификата.

## Pipeline

Workflow запускается на каждом push и на PR в main. Ошибка любого этапа
останавливает следующие этапы через `needs`.

1. `test` устанавливает зависимости, проверяет миграции и OpenAPI, выполняет
   Django-тесты с PostgreSQL и Redis.
2. `lint` запускает Ruff для синтаксических ошибок и неопределённых имён,
   `bash -n` и ShellCheck для shell-скриптов.
3. `build` собирает образ с тегом SHA коммита, запускает production Compose,
   применяет миграции, собирает static, проверяет Gunicorn, Nginx, Celery ping,
   HTTP и автоматический перезапуск после аварии Gunicorn. Проверенный образ
   сохраняется в артефакт на два дня.
4. `deploy` запускается только для main после успешного build. Из PR и веток
   задания доступ к серверу не выполняется. Деплои сериализованы, текущий
   деплой не отменяется новым push.

Деплой передаёт готовый образ и конфигурацию через SSH/SCP. Сервер не собирает
образ заново и не требует GitHub-токена или доступа к registry. Каталог релиза
находится в `/srv/lms/releases/SHA`, `.env` имеет права 600, каталоги закрыты
через umask 077. Скрипт использует flock, проверяет Compose, ждёт готовности
базы/Redis, сохраняет SQL-бэкап, применяет миграции и collectstatic, запускает
сервисы, проверяет HTTP и worker. После успеха `/srv/lms/current` указывает
на текущий релиз. Файл `/srv/lms/current-image` содержит тег образа.

После настройки Secrets слейте PR в main или запустите workflow вручную для
main. Сам PR автоматически не сливается. Статус job `deploy` должен быть зелёным.
Проверьте `http://SERVER_IP/health/`, `/api/docs/` и `/admin/`.

## Эксплуатация и проверка критериев

```bash
cd /srv/lms/current
export LMS_IMAGE=$(cat /srv/lms/current-image)
docker compose -f compose.production.yml ps
docker compose -f compose.production.yml logs --tail=100 web nginx worker beat
docker compose -f compose.production.yml exec web python manage.py createsuperuser
docker compose -f compose.production.yml exec web python manage.py loaddata moderators
curl --fail http://127.0.0.1/health/
```

Docker запускается через systemd, сервисы имеют `restart: unless-stopped`.
После перезагрузки сервера контейнеры должны вернуться в работу. Проверьте
это и доступ по внешнему IP отдельно после первого успешного развёртывания.
Volumes сохраняют PostgreSQL, Redis AOF, static и состояние Beat.
Один экземпляр Beat обслуживает одно расписание.

Предыдущие релизы и бэкапы не удаляются автоматически. Для отката образа
используйте Compose предыдущего релиза с `LMS_IMAGE=lms-app:PREVIOUS_SHA`.
Сначала проверьте совместимость схемы базы. Автоматического отката миграций
нет. Не выполняйте `down -v` на сервере с нужными данными.

GitHub Actions подтверждает тесты и контейнерную проверку без доступов
к серверу. Реальный деплой, закрытые порты и запуск после перезагрузки
можно подтвердить только после настройки сервера и Secrets.

Документация, использованная при настройке,
[GitHub Secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets),
[порядок запуска Compose](https://docs.docker.com/compose/how-tos/startup-order/),
[Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/).
