# Pilot RAG

[![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/new/template/rW9quU)

Один экземпляр для одного пилота. Разработчик загружает документы, проверяет чат и создаёт гостевую ссылку. Гость задаёт вопросы без аккаунта и может открыть процитированный фрагмент или отдельную страницу PDF.

## Запуск на Railway

1. Нажмите **Deploy on Railway** и выберите рабочее пространство.
2. Укажите `OPENAI_API_KEY`, сохраните настройки и нажмите **Deploy**. Шаблон подключит том `/data`, выделит HTTPS-адрес и сгенерирует `ADMIN_PASSWORD`.
3. Откройте домен сервиса и войдите в админку с паролем из **Variables → ADMIN_PASSWORD**.

Настройки и содержимое шаблона можно посмотреть на [странице Pilot RAG в Railway](https://railway.com/deploy/rW9quU).

## Запуск локально

Скопируйте настройки в .env рядом с compose.yaml. Укажите секрет администратора длиной от 16 символов и действующий ключ OpenAI. Для самостоятельного запуска в Docker используйте:

```env
ADMIN_PASSWORD=
OPENAI_API_KEY=
```

```sh
docker compose up --build -d
```

Откройте [http://localhost:8000](http://localhost:8000) и войдите с паролем администратора. SQLite и документы сохраняются в Docker-томе pilot-data. Локальная гостевая ссылка предназначена для проверки на этой машине. Railway выдаёт адрес, который можно отправить заказчику.

Для разработки без Docker установите Python 3.12, создайте виртуальное окружение и установите зависимости из requirements.txt. Перед python -m pilot передайте ADMIN_PASSWORD и OPENAI_API_KEY через окружение. Переменная DATA_DIR задаёт каталог данных, по умолчанию data.

## Как создать свой шаблон Railway

Откройте Railway → **Workspace settings → Templates → New Template** и укажите свой GitHub-репозиторий с исходниками как источник одного сервиса.

| Параметр сервиса | Значение |
| --- | --- |
| Сборка | Dockerfile из корня репозитория |
| Healthcheck path | /health |
| Public Networking | HTTP с доменом Railway, порт 8000 |
| Persistent volume | /data, 512 МБ или больше |
| Реплики | 1 |
| ADMIN_PASSWORD | `${{secret(48)}}` |
| OPENAI_API_KEY | Обязательное поле при развёртывании. Оставьте ключ пустым в шаблоне |
| PORT | 8000 |
| RAILWAY_RUN_UID | 0. Приложение настраивает права на том и запускается от пользователя с UID 10001 |

Нажмите **Create Template** и скопируйте URL шаблона. Railway выдаёт его после создания. Этот URL используется кнопкой **Deploy on Railway**. [Создание шаблона](https://docs.railway.com/templates/create) · [Ссылка и кнопка Deploy](https://docs.railway.com/templates/publish-and-share)

После развёртывания откройте HTTPS-домен сервиса. Пароль администратора находится в переменной ADMIN_PASSWORD развёрнутого сервиса. При подключении собственного домена можно явно задать PUBLIC_BASE_URL, например `https://pilot.example.com`. Приложение использует этот адрес для гостевых ссылок.

### Вариант через Railway Infrastructure as Code

В .railway/railway.ts описаны сервис, сборка, healthcheck, переменные и том /data. В выбранном окружении добавьте shared-переменную OPENAI_API_KEY, а локально задайте PILOT_GITHUB_REPO в формате owner/repository. Для другой ветки задайте PILOT_GITHUB_BRANCH.

Установите SDK командой `npm install --prefix .railway railway`. С актуальным Railway CLI свяжите каталог с отдельным проектом через railway link, затем запустите railway config plan и railway config apply. После создания сервиса включите **Generate Domain** в **Networking**. Сервисные домены Railway задаются в интерфейсе. Если нужен шаблон для повторного развёртывания, в настройках готового проекта выберите **Generate Template from Project** и замените значение OPENAI_API_KEY обязательным полем ввода. [Railway IaC](https://docs.railway.com/infrastructure-as-code) · [Публичный домен](https://docs.railway.com/networking/domains/working-with-domains)

## Первый пилот

1. Войдите в админку и загрузите PDF с текстовым слоем или UTF-8 Markdown. Дождитесь статуса **Ready**.
2. Откройте **Preview chat** и задайте вопрос, ответ на который точно есть в документах.
3. В **Guest access** выберите срок и лимит, нажмите **Create link** и скопируйте ссылку. Откройте её в приватном окне.
4. В ответе раскройте **References** и откройте источник. У PDF можно открыть процитированную страницу. При необходимости отзовите доступ кнопкой **Revoke**.

MVP рассчитан на 50 документов и 96 МиБ исходных файлов, до 12 МиБ на файл. Текст документов передаётся в OpenAI для эмбеддингов, а найденные фрагменты передаются вместе с вопросом при генерации ответа. Для ответа по умолчанию используется gpt-5.6-luna через Responses API. Модель можно задать переменной CHAT_MODEL. Векторы, исходники, очередь индексации и настройки ссылок находятся в файле pilot.sqlite3 на постоянном томе.
