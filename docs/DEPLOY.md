# Переносимый запуск RAGFlow v1.1.0 на Linux (Ubuntu/Debian, Docker Compose, CPU)

Документ описывает **подготовительный этап 0** — развёртывание RAGFlow на Linux и проверку чистого стенда: от клона репозитория до индексации PDF и проверки поиска (retrieval). Поиск здесь не является чатом: чат — отдельный этап Б.

Согласованные этапы:

- **0 — подготовительный (этот документ):** развёртывание Linux и проверка чистого стенда — bootstrap из свежего клона, официальный фиксированный релиз RAGFlow v1.1.0, проверка SHA-256 архива, безопасное извлечение только `docker/`, уникальные локальные секреты, отдельный compose project, только loopback, без `docker.sock`/GPU, без публикации внутренних БД, проверка конфигурации `docker compose config`, получение проверенного PDF; затем на Ubuntu/Debian-хосте — `up`, `/admin` и пользователь, Qwen3 Embedding и Jev через OpenCode Go, локальный API-ключ RAGFlow, создание Dataset, индексация PDF и проверка поиска скриптами из `scripts/`.
- **Б — полноценный чат через OpenCode Go (сейчас заблокирован):** ответы по найденным фрагментам со ссылками на пункты и отказ при отсутствии данных в документе. Официальная документация OpenCode Go позиционирует Go для coding agents; явно разрешены любые клиенты (включая RAG-библиотеки) только для **decision** и **embedding**-запросов. Chat-модели Go для юридического RAG не подтверждены, поэтому `llm_id` пуст, чат не подключён, Jev используется только как decision (не LLM), другие платные сервисы не подключаются.
- **В — собственный интерфейс с визуализацией поиска и контекста:** реализован локальный веб-интерфейс с режимами «Поиск», «Выдержки» (Jev 1.16) и явно недоступной «Генерацией» (подключаемый путь без live-провайдера); `docs/UI.md`.
- **Г — интеграция поиска через MCP для OpenCode:** реализован read-only MCP stdio сервер и подтверждён вызовом Q01 (`docs/MCP.md`).

## Блокер Б и его следствие для этапа 0 (проверено на 27.12.2026)

1. **Полноценный чат через OpenCode Go не подтверждён.** Официальная документация Go: <https://opencode.ai/docs/go/>, Inference API: <https://opencode.ai/docs/console/api/inference>. Embedding и decision можно вызывать любому клиенту; chat — только в рамках coding-agent сценария с мониторингом abuse. Поэтому на чистом стенде настраиваются только `qwen3-embedding-8b` и `jev-1.16`; `llm_id` остаётся пустым, чат (этап Б) не подключается.
2. **Следствие для этапа 0:** UI RAGFlow v1.1.0 требует default embedding И default LLM при создании Dataset в веб-интерфейсе; Jev — тип `decision`, он не заполняет `llm_id`. На чистом стенде без chat-LLM создание Dataset выполняется **API-скриптом** `scripts/create_dataset.py` (поддерживаемый HTTP API v1.1.0), а не через диалог UI. Backend-создание Dataset не требует chat-LLM; индексация и проверка поиска (retrieval) от чата не зависят.

## Ограничения этапа 0 в текущей среде

- **Текущая среда разработки — Windows/Docker Desktop.** В этом репозитории проверены bootstrap, генерация конфигурации и `docker compose config` в чистом временном каталоге. Реальный запуск Linux-стека, SSH-туннель и UI-настройки выполняются на Ubuntu/Debian-хосте по этому документу; второй стек в текущей среде не запускался.
- **Официальный PDF может быть недоступен из сети сервера.** `fetch-pdf` идёт только на официальный URL `https://www.ksp43.ru/assets/files/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf`, без редиректов, проверяет SHA-256 `39eb4a2cd06dda32b529e33822a6357a4c950c65bb471aaac057c72426b02c9d`; при недоступности используется ручная копия с той же проверкой SHA-256. Internet Archive и отправка в архив не используются.

## Требования к Linux-хосту

- Ubuntu/Debian x86_64; рекомендуется 4 CPU, 16 ГБ RAM, 50 ГБ свободного диска.
- Docker Engine ≥ 24.0.0 и Docker Compose plugin ≥ v2.26.1.
- Git, Python 3.10+, стандартные curl/ssh.
- Пользователь имеет доступ к Docker (`docker ps` без sudo или членство в группе `docker`).
- Для Elasticsearch (движок документов по умолчанию в этом runbook) — `vm.max_map_count` ≥ 262144.
- Наружу публикуется только `127.0.0.1`; для удалённого доступа используется SSH-туннель. Внутренние порты Elasticsearch, MySQL, MinIO, Kvrocks, NATS не публикуются.

### Проверка хоста и `vm.max_map_count` (выполнить после входа по SSH)

```bash
uname -sm                      # ожидается: Linux x86_64
nproc                          # рекомендуется >= 4
free -h                        # рекомендуется >= 16 GiB RAM
df -h / /var/lib/docker        # рекомендуется >= 50 ГБ свободного места
docker --version               # Docker >= 24.0.0
docker compose version         # Docker Compose plugin >= v2.26.1
docker ps                      # должно работать без sudo
python3 --version              # Python >= 3.10
git --version
sysctl vm.max_map_count        # должно быть >= 262144
```

Если `vm.max_map_count` меньше 262144:

```bash
sudo sysctl -w vm.max_map_count=262144
echo 'vm.max_map_count=262144' | sudo tee /etc/sysctl.d/99-ragflow.conf
sudo sysctl --system
sysctl vm.max_map_count        # проверить: 262144
```

Настройка должна сохраняться после перезагрузки хоста. Без неё Elasticsearch может не стартовать или упасть при индексации.

## Команды: от SSH и клона до запуска

### 1. Вход на сервер и клон

```bash
ssh user@your-linux-host
git clone <REPOSITORY_URL> ragflow-practice
cd ragflow-practice
```

`<REPOSITORY_URL>` — URL вашего клона этого репозитория (например, SSH/HTTPS URL). В свежем клоне нет `data/`, `.deploy/` и `.env` — это нормально, они создаются локально и исключены из git.

### 2. Bootstrap: проверка релиза, извлечение docker/, секреты

```bash
python3 deploy/bootstrap.py prepare
```

Что делает `prepare`:
- скачивает официальный архив `https://codeload.github.com/infiniflow/ragflow/tar.gz/refs/tags/v1.1.0` и **обязательно** сверяет SHA-256 `909f5ff4a41b636d0f0e97ce2c9b7edd9a832c488d8a746f74f38229159a7902` (тег `v1.1.0`, commit `43ee1ef65c11b15f6979c7a487fed7cc47a3da98`);
- безопасно извлекает только `docker/` в `.deploy/ragflow/docker/` (без symlink/hardlink/path traversal/двойников имён по регистру; `docker/.env` из архива не берётся);
- создаёт `.deploy/ragflow/docker/.env` с уникальными случайными паролями/ключами (права `600`, файл не в git) и `compose.local.yml`;
- пытается получить официальный PDF и проверить его SHA-256; при недоступности официального URL пишет блокер и подсказку ручного варианта (код возврата `2`, стенд при этом подготовлен);
- повторный `prepare` **не перезаписывает** уже созданные `.env`, `compose.local.yml`, `docker/` и `data/`.

Если сеть до официального архива недоступна, заранее скачанный официальный архив можно передать локально (SHA-256 всё равно проверяется):

```bash
python3 deploy/bootstrap.py prepare --archive /path/to/ragflow-v1.1.0.tar.gz
```

Проверка конфигурации без вывода секретов:

```bash
python3 deploy/bootstrap.py check-config
```

`check-config` запускает `docker compose ... config` внутри и проверяет: активны только `es01`, `mysql`, `minio`, `kvrocks`, `nats`, `ragflow-cpu`; нет `privileged`, `docker.sock`, GPU, host-network; порты опубликованы только у `ragflow-cpu` и только на `127.0.0.1`; внутренние БД наружу не публикуются.

> Не запускайте `docker compose config` без `--quiet` в общие логи/переписку: он печатает подставленные значения секретов. Используйте `check-config` или `config --quiet`.

### 3. PDF: официальный URL или ручная копия

```bash
# Официальный URL (без редиректов; проверяется SHA-256)
python3 deploy/bootstrap.py fetch-pdf

# Если официальный URL недоступен — скачайте PDF на машине с доступом к ksp43.ru
# или возьмите доверенную копию, затем передайте на сервер и установите:
python3 deploy/bootstrap.py fetch-pdf --manual-file /path/to/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf
```

Ожидаемый файл: `data/ksp-kirov/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf`, SHA-256 `39eb4a2cd06dda32b529e33822a6357a4c950c65bb471aaac057c72426b02c9d` (значение также читается из `evaluation/questions.md` и сверяется с закреплённым). Неверный SHA-256 — блокер, существующий файл не перезаписывается. Архивные копии и отправка в архив не используются.

### 4. Запуск и health

```bash
python3 deploy/bootstrap.py up
curl -fsS http://127.0.0.1/api/v1/system/healthz
curl -fsS http://127.0.0.1:9381/healthz
```

`up` повторно проверяет/готовит runtime (идемпотентно), проверяет compose-конфигурацию и запускает отдельный проект `ragflow-lab` (изменить: `--project-name` или `RAGFLOW_PROJECT`), затем ждёт health. Тома named volumes создаются Docker Compose и сохраняются при остановке.

### 5. SSH-туннель с рабочей машины (если сервер удалённый)

```bash
ssh -N -L 18080:127.0.0.1:80 -L 19380:127.0.0.1:9380 -L 19381:127.0.0.1:9381 user@your-linux-host
```

- Веб-UI и Admin UI: `http://127.0.0.1:18080/` и `http://127.0.0.1:18080/admin`
- API для скриптов: `http://127.0.0.1:18080/api/v1/` (или `http://127.0.0.1:19380/api/v1/`; в локальном `.env` укажите `RAGFLOW_BASE_URL=http://127.0.0.1:18080`)
- Если работаете прямо на сервере, туннель не нужен: `http://127.0.0.1/` и `http://127.0.0.1:9380/`.

Порты сервера остаются на loopback; не открывайте их в firewall и не меняйте compose на `0.0.0.0`.

### 6. Вход в `/admin` и создание пользователя

1. Откройте `http://127.0.0.1:18080/admin` (через SSH-туннель; на сервере — `http://127.0.0.1/admin`).
2. Первичный суперпользователь: `admin@ragflow.io`. Начальный пароль сгенерирован в `.deploy/ragflow/docker/.env` (`ADMIN_DEFAULT_PASSWORD`); прочитайте его локально на сервере, не выводите в отчёты/логи. Изменение переменной после первого старта пароль не меняет.
3. В Admin UI: **Users → New user**, заполните `Email`, `Name` (опционально), `Password`, `Confirm password`, **Confirm**. Оставьте новому пользователю тип `Normal`; суперпользователь нужен только для администрирования.
4. Войдите в обычный веб-UI (`http://127.0.0.1:18080/`) созданным пользователем для настройки моделей и работы с Dataset. При необходимости смените пароль начального администратора.

### 7. Модели этапа 0: OpenCode Go embedding и decision (без чата)

На этапе 0 нужны только embedding и decision; полноценный чат (этап Б) заблокирован и не настраивается. Откройте **User settings → Model providers** под обычным пользователем. Нужны только два провайдера; `OPENCODE_API_KEY` — ключ OpenCode Go, хранится только в UI/`.env`, не в git.

1. **Qwen3 Embedding (embedding):**
   - провайдер `OpenAI-API-Compatible`, instance name `pencode-go-embedding`;
   - Base URL: `https://opencode.ai/inference/go/openai/v1`;
   - API Key: `OPENCODE_API_KEY`;
   - добавить модель `qwen3-embedding-8b`, тип **Embedding** (max context 32 768), проверить модель и сохранить.
2. **Jev (decision, не LLM):**
   - провайдер `SystemOne`, instance name `pencode-go-decision`;
   - Base URL: `https://opencode.ai/inference/go/systemone/v1`;
   - API Key: тот же `OPENCODE_API_KEY`;
   - добавить модель `jev-1.16`, тип **Decision**, проверить и сохранить.
3. **Set default models:** выберите Embedding = `qwen3-embedding-8b`, Decision = `jev-1.16`; **LLM не выбирайте** (оставьте пустым) — полноценный чат относится к этапу Б и заблокирован. Не добавляйте chat-модели и не помечайте Jev как LLM. UI может показать предупреждение у Dataset-диалога — создание Dataset идёт через API-скрипт (см. ниже).

### 8. Локальный API-ключ RAGFlow и `.env` для скриптов

1. В обычном UI нажмите аватар → **API** → создайте/скопируйте локальный RAGFlow API key.
2. На сервере/рабочей машине в корне клона:

```bash
cp .env.example .env
chmod 600 .env
# отредактируйте .env:
# RAGFLOW_BASE_URL=http://127.0.0.1:18080  (или http://127.0.0.1 на сервере)
# RAGFLOW_API_KEY=<ключ из UI>
# OPENCODE_API_KEY=<ключ Go для проверки usage>
```

`.env` исключён из git; ключи не печатайте.

### 9. Dataset, индексация и проверка поиска (retrieval, не чат)

Из корня клона (репозиторий скриптов):

```bash
python3 scripts/check_models.py
python3 scripts/create_dataset.py
python3 scripts/upload_document.py
python3 scripts/parse_document.py --timeout 900 --poll-interval 5
python3 scripts/retrieval_test.py --top-k 10
```

- `check_models.py` проверит healthz, default-модели и Go `usage`; при не-ok лимитах индексация не запускается.
- `create_dataset.py` создаёт приватный Dataset «КСП Кировской области» (`laws`, `Russian`) или переиспользует совместимый; без chat-LLM (этап Б заблокирован).
- `upload_document.py` сверяет SHA-256 PDF и загружает его без дубликатов.
- `parse_document.py` проверяет Go usage до индексации, запускает разбор с выключенными Extractor/VLM и ждёт завершения; повторный запуск не переиндексирует.
- `retrieval_test.py` выполняет гибридный поиск top-10 без rerank/LLM-опций и сверяет, попал ли целевой пункт в top-k. Это проверка поиска, а не чат: ответы по фрагментам и отказ на вопрос вне документа относятся к этапу Б.
- Если лимиты Go не `ok` или API вернул ошибку — скрипты останавливаются с блокером; платного fallback нет.

После проверки поиска можно открыть локальный веб-интерфейс (этап В): `python3 web/ksp_ui_server.py` → `http://127.0.0.1:8765/`; на удалённом хосте — SSH-туннель `ssh -N -L 8765:127.0.0.1:8765 user@your-linux-host`. В интерфейсе доступны «Поиск» и «Выдержки» (Jev 1.16, дословные цитаты через официальный Go SystemOne, при не-`ok` usage запрос блокируется); «Генерация» явно недоступна, пока Go не подтвердит chat для юридического RAG. Подробно, включая ограничения и Windows-запуск, — `docs/UI.md`.

### 10. Остановка, повторный запуск, диагностика

```bash
python3 deploy/bootstrap.py down       # docker compose down БЕЗ -v; тома сохраняются
python3 deploy/bootstrap.py up         # повторный запуск; prepare идемпотентен
python3 deploy/bootstrap.py status
python3 deploy/bootstrap.py check-config
python3 deploy/bootstrap.py doctor
python3 deploy/bootstrap.py logs --tail 200
```

Не используйте `down -v` / `docker compose down -v`: это удалит тома с Dataset и индексами. `down` без `-v` сохраняет named volumes. Для ручной диагностики:

```bash
cd .deploy/ragflow/docker
docker compose -p ragflow-lab --env-file .env -f docker-compose.yml -f compose.local.yml ps
curl -fsS http://127.0.0.1/api/v1/system/healthz
curl -fsS http://127.0.0.1:9381/healthz
```

Bootstrap и скрипты не печатают секреты; не выводите содержимое `.deploy/ragflow/docker/.env` и корневого `.env` в тикеты/логи.

## Границы этапа 0 → Б → В → Г

- **0 (этот документ):** развёртывание Linux и проверка чистого стенда — bootstrap, официальный архив/хеш, безопасное `docker/`, локальные секреты, loopback-конфигурация, `prepare`/`check-config` smoke в чистом временном каталоге, PDF; на Ubuntu/Debian-хосте — `up`, `/admin` и пользователь, Qwen3 Embedding + Jev через Go, API-ключ, Dataset, индексация, проверка поиска (retrieval). В текущей Windows-среде реальный Linux-запуск не выполнялся (см. «Ограничения этапа 0»).
- **Б (заблокирован):** полноценный чат через OpenCode Go — ответы по найденным фрагментам со ссылками на пункты и отказ при отсутствии данных в документе. Не подключается, пока провайдер официально не подтвердит chat-сценарий для юридического RAG; `llm_id` пуст, Jev остаётся decision-моделью, другие платные сервисы не используются. Поиск и индексация от чата не зависят и чатом не называются.
- **В (реализован):** собственный локальный веб-интерфейс на `127.0.0.1:8765` (`web/ksp_ui_server.py`, `web/static/`, `scripts/answer_engine.py`): режимы «Поиск», «Выдержки» (Jev 1.16, до 5 кандидатов, ASCII-ID, порог 0.70, дословные цитаты, различие `insufficient_evidence` и ошибки API Jev, без fallback) и «Генерация» (подключаемый `GenerationProvider`, live-провайдер не подключён — `/api/capabilities` показывает недоступность с причиной, `/api/chat` — 503 `generation_unavailable`; путь с ограниченным контекстом/историей и структурной проверкой маркеров `[S#]` и точных цитат проверен тестовым провайдером). При доступном провайдере UI отображает ответы/цитаты и передаёт ограниченную историю чата. Проверяет `Host`/`Origin`, работает без CORS, внешних ресурсов и журналов запросов, фрагменты помечает как недоверенные. Запуск, SSH, пример и ограничения — `docs/UI.md`.
- **Г (реализован и подтверждён):** интеграция поиска через MCP для OpenCode — read-only MCP stdio сервер `mcp/ragflow_search_server.py`, подключённый в `.opencode/opencode.jsonc`; поиск строго по приватному Dataset КСП через `scripts/`-функции, без изменения данных и chat/decision, с проверкой Go usage и пометкой фрагментов как недоверенных. Установка, проверка в OpenCode V2, пример и ограничения — `docs/MCP.md`.
