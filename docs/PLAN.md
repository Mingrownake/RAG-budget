# План практикума RAGFlow

**Статус на 27.12.2026:** на рабочем Windows-стенде RAGFlow v1.1.0 установлен и запущен в изолированном проекте `ragflow-practice` (Docker Compose, CPU, только `127.0.0.1`, каталог `D:\RAGFlow` вне git): 6 контейнеров работают, healthz/UI отвечают HTTP 200. В RAGFlow настроены default-модели `qwen3-embedding-8b` (embedding, OpenCode Go) и `jev-1.16` (decision, OpenCode Go); `llm_id` пуст. Приватный Dataset «КСП Кировской области» (`laws`, Russian) создан, публичный PDF загружен (SHA-256 сверен) и разобран (244 чанка, 61 144 токена), retrieval проверен по 9 фактовым вопросам (все в top-10) и негативному Q10. Go usage проверялся до/после (`rolling 7%`, `weekly 7%`, `monthly 5%`, все `ok`), платного fallback и chat-вызовов не было. В локальном веб-интерфейсе (этап В) реализованы режимы «Поиск», «Выдержки» с Jev 1.16 (дословные цитаты) и явно недоступная «Генерация» (подключаемый путь без live-провайдера); live HTTP smoke по Q01/Q10 подтвердил выдержки и отказ при отсутствии подтверждения. Для чистого Linux-запуска (Ubuntu/Debian, Docker Compose CPU) в рамках подготовительного этапа 0 добавлены `deploy/bootstrap.py`, `.env.example`, `docs/DEPLOY.md` и автономные тесты: официальный архив v1.1.0 проверяется по SHA-256, создаются уникальные секреты в игнорируемом `.deploy/`, порты только loopback, внутренние БД не публикуются. Реальный Linux-стек в текущей среде не запускался — проверялся `docker compose config` в чистом временном каталоге и повторный bootstrap. **Блокер Б:** полноценный чат через OpenCode Go официально не подтверждён (Go предназначен для coding agents; embedding/decision разрешены любому клиенту), поэтому этап Б не подключён: `llm_id` пуст, Jev используется только как decision. UI-создание Dataset требует default LLM, поэтому Dataset создаётся API-скриптами без chat-LLM; индексация и проверка поиска (retrieval) от чата не зависят. Для безопасной подготовки этапа Б добавлены отдельный адаптер локального OpenCode V2 API (`scripts/opencode_v2_provider.py`), проверенный на mock transport, и stdlib loopback HTTP transport (`scripts/opencode_v2_http.py`), проверенный интеграционно на временном локальном HTTP-сервере; они не подключены к UI/`get_configured_provider()`; контракты схемы, изоляция, тесты и список требований после подтверждения — в `docs/OPENCODE_V2.md`. Согласованные этапы: **0** — развёртывание Linux и проверка чистого стенда; **Б** — полноценный чат через Go (сейчас блокер); **В** — собственный интерфейс с визуализацией поиска и контекста (реализован и проверен, `docs/UI.md`); **Г** — интеграция поиска через MCP для OpenCode (реализован и проверен вызовом Q01 в родительской сессии, `docs/MCP.md`). Исторические детали о переносе Docker data на `D:\DockerData`, baseline и установке сохранены ниже; актуальные команды — в `docs/DEPLOY.md` и README.

## Цель и границы

Цель — пройти путь от официального стандарта КСП Кировской области до проверенных ответов со ссылками на его пункты и убедиться, что на вопрос вне документа система отвечает отказом, а не выдумкой.

Согласованные этапы проекта: **0** — развёртывание Linux и проверка чистого стенда (подготовительный); **Б** — полноценный чат через OpenCode Go (сейчас заблокирован: chat для юридического RAG официально не подтверждён); **В** — собственный интерфейс с визуализацией поиска и контекста (реализован и проверен, `docs/UI.md`); **Г** — интеграция поиска через MCP для OpenCode (реализован и проверен вызовом Q01 в родительской сессии, `docs/MCP.md`). Поиск (retrieval) — не чат: он проверяется отдельно на этапе 0.

## Документ

| Параметр | Значение |
| --- | --- |
| Наименование | Стандарт внешнего государственного финансового контроля «Общие правила проведения контрольного мероприятия» |
| Утверждён | распоряжением председателя Контрольно-счётной палаты Кировской области от 05.12.2022 № 34 |
| Редакция | в редакции распоряжения от 18.11.2025 № 32 (актуальная на 27.12.2026) |
| Официальный раздел | <https://www.ksp43.ru/about/regulatory?start=7>; карточка документа — <https://www.ksp43.ru/about/regulatory/1809> (запись от 18.11.2025) |
| Файл на сайте | <https://www.ksp43.ru/assets/files/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf> |
| Локальная копия | `data/ksp-kirov/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf` (`data/` в git не попадает; происхождение — в `data/ksp-kirov/PROVENANCE.md`) |
| Формат | PDF 1.5, 97 с., A4, текстовый слой (не скан), шрифты встроены, 23 приложения; метаданные ABBYY FineReader 14, создан 13.01.2026 |
| Размер, SHA-256 | 693 512 байт; `39eb4a2cd06dda32b529e33822a6357a4c950c65bb471aaac057c72426b02c9d` |

### Доступ к официальному сайту (блокер и как получен файл)

- Прямой доступ к `ksp43.ru` из этой сети не работает: TCP:443 соединяется, но TLS-рукопожатие и HTTP-запрос обрываются без ответа (`curl` — ошибка 35, Python — `SSLEOFError`, HTTP — пустой ответ). DNS и другие сайты в порядке; внешний IP сети находится в Германии, похоже на блокировку по IP/региону со стороны сайта.
- Живой список раздела и карточка `about/regulatory/1809` прочитаны через читающий прокси Google Translate (HTML): запись 1809 — последняя опубликованная редакция «Общих правил…» (18.11.2025), карточка встраивает PDF `assets/files/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf`.
- PDF получен из официального URL через снимок Internet Archive (Save Page Now, 27.12.2026 13:32 GMT, снят с живого сайта): `Last-Modified 13.01.2026`, размер 693 512 байт, SHA-256 у ответа SPN и `id_`-копии совпал. Это не подмена другим документом, но копия архивная: перед финальным использованием желательно скачать файл напрямую с `ksp43.ru` и сверить SHA-256.
- Пригодность для цитирования: `pdfinfo`/`pdftotext` (Poppler 25.07.0) — 97 страниц, извлекается 205 460 символов, пункты пронумерованы (4.3, 5.4.1, 6.6.2, 7.2.6 и т. д.), есть приложения № 1–23; OCR не требуется.

## Проверка среды

Требования — из официального [README RAGFlow](https://github.com/infiniflow/ragflow) (ветка `main`, получен 27.12.2026): рекомендуемая стартовая конфигурация — 4 ядра CPU, 16 ГБ RAM, 50 ГБ свободного диска (фактические требования зависят от движка документов, объёма данных, парсинга и параллелизма; локальные модели требуют дополнительных ресурсов); Docker ≥ 24.0.0, Docker Compose ≥ v2.26.1. Для Elasticsearch нужен `vm.max_map_count` ≥ 262144 (с Infinity не требуется). Запуск из исходников требует Go 1.27, Clang 20, LLD 20, CMake ≥ 4.0, PCRE2 (для Docker не нужен).

| Ресурс | Факт (27.12.2026) | Требование RAGFlow | Вывод |
| --- | --- | --- | --- |
| CPU | AMD Ryzen 7 5800X, 8 ядер / 16 потоков, 3.8 ГГц | ≥ 4 ядра | ✔ с запасом; DeepDoc в RAGFlow 1.x — CPU-инференс |
| RAM | 32 ГБ на хосте; лимит Docker VM (WSL2) — 15.58 GiB (16 730 968 064 байт); `.wslconfig` отсутствует | 16 ГБ RAM | ✔/⚠ хост проходит; WSL2-лимит на нижней границе; локальная LLM не планируется |
| GPU / локальные модели | GPU не используется; Ollama и локальные LLM/эмбеддинги не устанавливаются | не требуется (DeepDoc — CPU) | ✔ для CPU-сервера; GPU-стек не нужен |
| Диск | C: ~70.5 ГБ свободно из 223.6 ГБ; D: ~120.8 ГБ свободно из 476.9 ГБ; Docker data перенесены на `D:\DockerData\DockerDesktopWSL` (19.1 GiB) | 50 ГБ свободно | ✔ после переноса запас достаточен на C: и D: |
| Docker | Docker Engine 29.9.3, Docker Desktop 4.99.0 (245822), WSL2 backend, overlayfs; 5 остановленных контейнеров других проектов, запущенных — 0; хранилище на D: | Docker ≥ 24.0.0 | ✔ |
| Docker Compose | v5.7.0 | ≥ v2.26.1 | ✔ |
| WSL2 | WSL 3.0.3.0, ядро 6.18.54.1, дистрибутив `docker-desktop` (WSL2), `BasePath=D:\DockerData\DockerDesktopWSL\main`, HypervisorPresent = True | — (Docker Desktop WSL2) | ✔ |
| OpenCode Go | `OPENCODE_API_KEY` хранится в локальном `.env` (в git не входит, не выводится); публичный `GET /v1/models` — HTTP 200, 42 модели (34 chat, 5 decision, 3 embedding); подключены default-модели `qwen3-embedding-8b` (embedding) и `jev-1.16` (decision), `llm_id` пуст; `GET /v1/usage` — `rolling 7%`, `weekly 7%`, `monthly 5%`, все `ok` | embedding/decision для RAG; полноценный чат через Go (этап Б) не подтверждён | ✔/◐ лимиты `ok`; Qwen3 использован при индексировании/retrieval; Jev 1.16 используется в «Выдержках» как decision; чат (этап Б) — блокер |
| RAGFlow | установлен v1.1.0 (тег `43ee1ef65c11b15f6979c7a487fed7cc47a3da98`), проект `ragflow-practice`, 6 контейнеров работают, healthz/UI HTTP 200; Dataset «КСП Кировской области» создан, PDF разобран (244 чанка, 61 144 токена), поиск (retrieval) проверен: 9/9 фактовых в top-10 | — | ✔ установка и проверка поиска выполнены; полноценный чат (этап Б) не подключён |

**Вывод:** Docker Compose — выбранный способ запуска (Docker и Compose новее минимумов; Go/CMake/Clang на хосте отсутствуют, исходная сборка не нужна). Контур — CPU-only: без GPU и без Ollama. На Windows-стенде настроены Qwen3 Embedding и Jev через OpenCode Go, лимиты проверены, Dataset создан, PDF разобран, поиск (retrieval) проверен; полноценный чат через Go (этап Б) заблокирован, так как chat для юридического RAG официально не подтверждён. Следующие шаги — этап 0 на чистом Linux-хосте (реальный запуск и проверка чистого стенда); этап Б — после подтверждения провайдера. Этапы В (локальный веб-интерфейс, `docs/UI.md`) и Г (MCP-поиск, `docs/MCP.md`) реализованы и проверены.

### Инвентаризация Docker Desktop (baseline до переноса и сверка после)

Baseline снят до остановки Docker Desktop и сохранён в `D:\DockerData-backup-2026-12-27\baseline-inventory.txt`; после переноса инвентарь сверен с ним и совпал.

- **Запущенных контейнеров: 0.** Все 5 контейнеров — `Exited (0)`, политика `unless-stopped`; активных нагрузок нет.
- **Контейнеры и compose-проекты:**
  - `slot` (`D:\slot\deploy\compose.yml`): `slot-frontend-1` (`slot-frontend`), `slot-api-1` (`slot-api`), `slot-db-1` (`postgres:18`); сеть `slot_default`.
  - `ais-revizor` (`D:\ang\deploy\compose.yml`): `ais-revizor-backend-1` (`ais-revizor-backend`, образ `044d0d14526a`), `ais-revizor-postgres-1` (`postgres:17-alpine`); сеть `ais-revizor_default`.
- **Образы: 8**, суммарно 2.686 ГБ: `deploy-frontend:latest`, `deploy-api:latest`, `slot-frontend:latest`, `slot-api:latest`, `ais-revizor-backend:latest`, `postgres:17`, `postgres:17-alpine`, `postgres:18`; digest'ы после переноса совпали с baseline.
- **Тома (named volumes): 2**, суммарно 114.7 МБ:
  - `slot_postgres_data` (66.22 МБ) → `/var/lib/postgresql`;
  - `ais-revizor_revizor_pgdata` (48.52 МБ) → `/var/lib/postgresql/data`.
- **Bind mounts:** не обнаружены ни у одного из 5 контейнеров.
- **Build cache:** 53 записи, 2.162 ГБ (reclaimable 1.745 ГБ); не очищался.
- **Файлы данных Docker до переноса:** `%LOCALAPPDATA%\Docker\wsl\disk\docker_data.vhdx` — 20 507 000 832 байт (19.1 GiB); `%LOCALAPPDATA%\Docker\wsl\main\ext4.vhdx` — 100 663 296 байт (96 МиБ).

### Перенос Docker Desktop на D: — выполнен и проверен

- **Штатный механизм:** Docker Desktop → Settings → Resources → Advanced → **Disk image location** → выбрать `D:\DockerData` → Apply. Перенос выполнен пользователем через GUI; ручное редактирование `settings-store.json` и перемещение VHDX не применялись.
- **Фактические пути:** `CustomWslDistroDir=D:\DockerData\DockerDesktopWSL`; WSL-дистрибутив `docker-desktop` имеет `BasePath=D:\DockerData\DockerDesktopWSL\main`; файлы `D:\DockerData\DockerDesktopWSL\disk\docker_data.vhdx` (20 507 000 832 байт) и `D:\DockerData\DockerDesktopWSL\main\ext4.vhdx` (100 663 296 байт) на месте; старые файлы в `%LOCALAPPDATA%\Docker\wsl\` отсутствуют.
- **Место:** C: ~70.5 ГБ свободно (освободилось ~18.9 ГБ), D: ~120.8 ГБ свободно; для RAGFlow (50 ГБ) достаточно.
- **Сверка инвентаря:** 0 запущенных контейнеров; 5 контейнеров в тех же состояниях; 8 образов с теми же digest'ами; 2 тома (66.22 и 48.52 МБ); сети `slot_default` и `ais-revizor_default`; compose-проекты `slot` (exited(3)) и `ais-revizor` (exited(2)); build cache 53 записи / 2.162 ГБ — всё совпадает с baseline. Чужие проекты и их данные не изменялись.
- **Резервная копия:** `D:\DockerData-backup-2026-12-27\` сохранена и не удалялась: `wsl\disk\docker_data.vhdx` и `wsl\main\ext4.vhdx` (SHA-256 копий совпали с исходными до переноса: `9B96DC1C1F4832F9DA2DACBAA71710276763CD6E303697907DEFA1AF9EF9D5E3` и `B784E105BB259D1A120D7286683449CEC289E4EC180D5357B1D60A4870BF888F`), `baseline-inventory.txt`, `SHA256SUMS.txt`. Копия лежит на том же диске D:, что и целевой путь; от ошибки переноса защищает, от отказа диска — нет (для внешней копии стоит скопировать на другой носитель).

## Установка RAGFlow v1.1.0 (Docker Compose, CPU) — выполнена

- **Релиз:** стабильный `v1.1.0` (опубликован 07.12.2026, не prerelease; тег указывает на коммит `43ee1ef65c11b15f6979c7a487fed7cc47a3da98`). Исходный архив официального тега `https://codeload.github.com/infiniflow/ragflow/tar.gz/refs/tags/v1.1.0` (SHA-256 `909F5FF4A41B636D0F0E97CE2C9B7EDD9A832C488D8A746F74F38229159A7902`) распакован без `.git` в `D:\RAGFlow` (каталог `docker/` тега, вне `D:\RAG`).
- **Изоляция:** отдельный compose-проект `ragflow-practice` (`D:\RAGFlow\docker-compose.yml`), сеть `ragflow-practice_ragflow`, 5 новых named volume (`ragflow-practice_esdata01`, `kvrocks_data`, `minio_data`, `mysql_data`, `nats_data`). Физически Docker data находится на `D:\DockerData\DockerDesktopWSL`, bind-логи и конфиги — в `D:\RAGFlow`. Чужие проекты `slot` и `ais-revizor` не запускались и не изменялись; их контейнеры, образы, тома и baseline-копия сохранены.
- **Профили и сервисы:** `elasticsearch,cpu,metadata-mysql`; запущены `es01`, `mysql`, `minio`, `kvrocks`, `nats`, `ragflow-cpu`. Профили GPU, `tei-cpu`/`tei-gpu`, `sandbox` (с docker socket), `clickhouse` (в OSS-сборке не используется) и прочие не включались. `docker compose config` подтвердил отсутствие `privileged`, `docker.sock` и host-network; `ragflow-cpu` работает с `privileged=false`, монтирует только `entrypoint.sh`, `service_conf.yaml.template` и `ragflow-logs`.
- **Секреты и доступ:** все дефолтные пароли в `D:\RAGFlow\.env` заменены случайными уникальными значениями (генерировались локально, в отчёт и git не выводятся), `ADMIN_DEFAULT_PASSWORD` задан (пароль суперпользователя хранится только в `D:\RAGFlow\.env`), `RAGFLOW_CONNECTOR_KEY` задан, регистрация отключена (`REGISTER_ENABLED=0`, `ENABLE_REGISTER=0`), `ALLOW_ANY_HOST=0`. Файл `.env` и установочные файлы не коммитились.
- **Публикация портов только на localhost:** `127.0.0.1:80` (веб-UI и `/api/v1`), `127.0.0.1:443`, `127.0.0.1:9380` (API), `127.0.0.1:9381` (admin), `127.0.0.1:1200` (ES), `127.0.0.1:3306` (MySQL), `127.0.0.1:9000/9001` (MinIO), `127.0.0.1:6379` (Kvrocks), `127.0.0.1:4222/8222` (NATS). Проверено по `Get-NetTCPConnection` и `docker inspect`: все порты RAGFlow слушают `127.0.0.1`, конфликтов с существующими `127.65.71.*:443` (`ag_dns`) нет.
- **Проверка запуска:** `docker compose ps` — 6 контейнеров `Up`, у 5 зависимостей статус `healthy` (у `ragflow-cpu` healthcheck в образе не определён); `GET http://127.0.0.1:80/api/v1/system/healthz` → HTTP 200, `{"db":"ok","redis":"ok","doc_engine":"ok","storage":"ok","message_queue":"ok","status":"ok"}`; `HEAD http://127.0.0.1/` → HTTP 200 (`nginx/1.31.10`, HTML UI); прямой `GET http://127.0.0.1:9380/api/v1/system/healthz` → HTTP 200. В логах — `Init default super user successfully`, `RAGFlow Go Version: v1.1.0`, серверы API/ingestor/syncer запущены.
- **Состояние после установки:** модели `qwen3-embedding-8b` (embedding) и `jev-1.16` (decision) подключены как default, `llm_id` пуст; Dataset «КСП Кировской области» создан, PDF загружен (SHA-256 сверен) и разобран (244 чанка, 61 144 токена), поиск (retrieval) проверен по 9 фактовым вопросам и Q10; полноценный чат через Go (этап Б) не подключён — блокер; подробности — в README и `docs/ARCHITECTURE.md`.
- **Управление:** запуск/остановка — из `D:\RAGFlow`: `docker compose -p ragflow-practice -f docker-compose.yml up -d` / `down` (без `-v`, чтобы не удалить тома). Установочные файлы и `.env` с секретами не коммитить.

## Проверка OpenCode Go

Дата проверки: 27.12.2026. Источники: [OpenCode Go docs](https://opencode.ai/docs/go/), [Console models](https://opencode.ai/docs/console/models), [Inference API](https://opencode.ai/docs/console/api/inference), публичный `GET https://opencode.ai/inference/go/v1/models` (HTTP 200).

### Что проверено

- **Ключ и usage:** `OPENCODE_API_KEY` находится только в локальном `.env` (в git не входит, не выводится); `GET https://opencode.ai/inference/go/v1/usage` проверен 27.12.2026: `rolling 3%→4%`, `weekly 6%`, `monthly 4%`, все `ok`. Точный расход в долларах endpoint не возвращает; общий allowance делится с coding-агентом, а включённый «Use balance» может списывать средства с баланса сверх лимита. Ключи не выводились, биллинг не менялся.
- **Публичный каталог:** 42 модели: 34 chat, 5 decision, 3 embedding. Ключевые для RAG:

| Модель | Тип | Контекст | Цена | Лимит на Go (list price) | ZDR | limited_regions | Endpoint Go |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `qwen3-embedding-8b` | embedding | 32 768 | $0.01 / 1M входных токенов | $10/мес | true | false | `https://opencode.ai/inference/go/openai/v1/embeddings` |
| `text-embedding-3-small` | embedding | 8 192 | $0.02 / 1M | $10/мес | false | true | тот же |
| `gemini-embedding-2` | embedding | 8 192 | $0.20 / 1M | $10/мес | false | false | тот же |
| `jev-1.16` | decision | 64 000 | $0.021 / 1M входа (скидка 50% до 31.12.2026) | $10/мес | true | true | `https://opencode.ai/inference/go/systemone/v1/systemone` |
| `jev-1.14` | decision | 64 000 | $0.042 / 1M входа | $10/мес | true | true | тот же |

- **Лимиты по документации Go:** тариф Go — $10/мес; платные модели делят один общий месячный allowance (5 часов — 20% месячного лимита, неделя — 50%, месяц сбрасывается в биллинговом цикле). Decision- и embedding-модели идут по list price без скидки Go; их месячный лимит равен сумме подписки ($10 на Go, $40 на Go Plus). `GET /inference/go/v1/usage` возвращает метры `rolling`, `weekly`, `monthly` (`status`: `ok`/`rate-limited`, `percent` 0–100, `resetsAt`); без ключа — 401, без покрытия Go — 403.
- **Доступ для RAG:** официально decision- и embedding-запросы не требуют `x-opencode-session`, их может вызывать любой клиент (RAG-библиотека, скрипт) с ключом Go. Embedding — через OpenAI-совместимый `/inference/go/openai/v1/embeddings`, decision (Jev) — через System One `/inference/go/systemone/v1/systemone`.
- **Полноценный чат через Go (этап Б):** текстовые (chat) модели в каталоге Go есть и технически доступны по API, но документация позиционирует Go для coding agents и отслеживает трафик на злоупотребления; явная поддержка «любых клиентов, включая RAG» указана только для decision и embedding. **Chat через OpenCode Go для юридического RAG не подтверждён** — этап Б заблокирован; `llm_id` пуст, Jev остаётся decision-моделью, другие платные сервисы не подключаются.
- **Проверка моделей:** `qwen3-embedding-8b` использован при индексировании и retrieval (244 чанка, 61 144 токена; ориентир по тарифу $0.01/1M токенов — менее $0.001, оценка, не биллинг). `jev-1.16` настроен как default decision, виден в `/api/v1/models`, но не вызывался; синтетический вызов Jev не выполнялся.
- **Условия для этапа Б:** официальное подтверждение chat-сценария для юридического RAG (или отдельное решение о другом провайдере); контроль лимитов Go и отсутствия доплат; затем — настройка `llm_id` в RAGFlow и проверка ответов со ссылками и отказа на Q10. Подготовительная часть без live-вызовов: адаптер OpenCode V2 `scripts/opencode_v2_provider.py`, `tests/test_opencode_v2_provider.py` (mock transport) и stdlib loopback HTTP transport `scripts/opencode_v2_http.py`, `tests/test_opencode_v2_http.py` (временный локальный HTTP-сервер; только `opencode-go/deepseek-v4.1-flash`, разовая project-less scratch-сессия, `deny */*`, удаление сессии); не подключён, детали и остаточные блокеры — `docs/OPENCODE_V2.md`.

## MCP-поиск для OpenCode (этап Г)

- Реализован read-only MCP stdio сервер `mcp/ragflow_search_server.py` (Python stdlib) для поиска строго по приватному Dataset КСП через `scripts/ragflow_common.py` и `scripts/retrieval_test.py`; без изменения данных, chat/decision и других провайдеров; лимиты: вопрос 500 символов, `top_k` 1..10, retrieval 45 с, Go usage 15 с; фрагменты помечаются как недоверенные. Документация и пример — `docs/MCP.md`.
- Подключение только в проектной `.opencode/opencode.jsonc` (`mcp.servers.ragflow-ksp`, `type: local`, `cwd: "."`, `protocol: "legacy"`), остальные настройки сохранены.
- Автономные тесты `tests/test_mcp_server.py` (протокол, валидация, ошибки, redaction, read-only, лимиты). Полная suite сейчас: 109 тестов, OK (1 live smoke по умолчанию skipped). Live stdio smoke по публичному контрольному Q01 прошёл: целевой пункт 4.1–4.2 найден, Go usage до/после `ok`, доплат и chat/decision-вызовов не было.
- OpenCode V2 (2.6.7) `mcp list`: `✓ ragflow-ksp connected`; каталог Code Mode получил namespace `ragflow-ksp`. Проверка вызова инструмента в родительской сессии выполнена пользователем (Q01) — этап Г подтверждён.

## Локальный веб-интерфейс: поиск, выдержки и подключаемая генерация (этап В)

- Реализован `web/ksp_ui_server.py` (Python stdlib-only) на `127.0.0.1:8765` и статические файлы `web/static/index.html`, `app.js`, `styles.css`: фиксированная статика и `POST /api/search`, `/api/excerpts`, `/api/chat`; проверка `Host`/`Origin`, `Content-Type`, `Content-Length` и лимита 8 КБ; без CORS, журналов запросов, утечек секретов и HTML-инъекций. Поиск переиспользует `search_ksp()` без дублирования логики.
- Режим «Поиск» сохранён; «Выдержки» (`scripts/answer_engine.py`) берут до 5 кандидатов, делают один запрос к официальному Go System One (`jev-1.16`, ASCII-ID `F1..F5`, Noul на фрагмент, порог 0.70, проверка схемы, Go usage `ok` до вызова, без fallback), возвращают только дословные `quote` из источников и различают `supported`, `insufficient_evidence` и ошибку API Jev; номера пунктов не придумываются, фрагменты помечены `untrusted`.
- Режим «Генерация» явно недоступен в UI с причиной (`/api/capabilities` → `available=false`, `/api/chat` → `503 generation_unavailable`): live-провайдер не подключён, пока Go не подтвердит chat для юридического RAG. Подключаемый `GenerationProvider` и путь prompt + ограниченный контекст (≤5 фрагментов/6000 символов) + история (≤4 сообщений/1200 символов) + структурированные ответы проверены тестовым провайдером только в тестах; проверка цитат структурная, не смысловая: обязательные маркеры `[S#]`, отклонение ответа без ссылок/с неизвестными или некорректными ссылками/ссылкой без валидной цитаты даже при других валидных, запрет пробельных цитат, исключение неиспользованных цитат, отбрасывание неверных, отказ при пустом контексте; секреты редактируются. При внедрённом провайдере UI включается через `/api/capabilities`, отображает ответы/цитаты и отправляет ограниченную историю чата.
- UI русский, адаптивный, без внешних ресурсов: вкладки режимов, состояния ожидания/ошибки/пустоты/«Недостаточно подтверждения», карточки с источником и раскрываемым текстом, подсветка пунктов, оценки сходства (не вероятности), Jev probability и токены Jev, длительность, контекст, Go usage до/после, история страницы в памяти с кнопкой «Очистить». Документация — `docs/UI.md`.
- Проверено 27.12.2026: `tests.test_answer_engine` — 33 теста, OK; `tests.test_web_ui` — 18 тестов, OK; полная suite — 109 тестов, OK (1 live-тест MCP skipped по умолчанию); `node --check` — OK. Live HTTP smoke при Go usage `rolling 7%`, `weekly 7%`, `monthly 5%` (`ok`): поиск Q01 (`top_k=1`) — 200, цель 4.1–4.2 найдена; Q01 `excerpts` (`top_k=5`) — `supported`, 5/5 дословных цитат, Jev probability 0.98, Jev tokens 4338/89, `elapsed_ms` 5543.3; Q10 `excerpts` (`top_k=5`) — `insufficient_evidence`, 0 цитат, Jev probability 0.01..0.00, Jev tokens 4044/89, `elapsed_ms` 16012.4; `/api/chat` — 503 `generation_unavailable` с причиной; CORS и утечек секретов нет. Локальный сервер оставлен запущенным на `http://127.0.0.1:8765/`.
- Подготовительный адаптер этапа Б (27.12.2026): `scripts/opencode_v2_provider.py` — `GenerationProvider` для официального локального API V2 на injected transport (сам адаптер не создаёт транспорт, без сети/логов), контракты сверены с `https://opencode.ai/docs/openapi.json`; изоляция — новая сессия в scratch-локации без проекта, модель `opencode-go/deepseek-v4.1-flash`, `permissions: [{"action":"*","resource":"*","effect":"deny"}]`, без вложений/инструментов, прерывание при таймауте и удаление сессии. `scripts/opencode_v2_http.py` — stdlib loopback HTTP transport: фиксированный origin `127.0.0.1`/`::1` с явным портом, allowlist методов/маршрутов/заголовков, без redirect/proxy/логов, лимиты времени/размера, 204/JSON и безопасные ошибки; инъекция только программная, без включающего флага. `tests/test_opencode_v2_provider.py` — 18 тестов, `tests/test_opencode_v2_http.py` — 15 тестов (временный локальный HTTP-сервер; IPv6-connect пропущен в этой среде из-за запрета ОС), OK; полная suite — 142 теста, OK (2 skipped: live MCP и IPv6 connect); полный путь `chat_answer` через адаптер и реальный HTTP на временной фикстуре до структурных русских цитат, изоляция двух запросов, ошибки/очистка/таймаут/редирект проверены. Live-вызовы к действующему OpenCode/Go не выполнялись, адаптер не подключён (`get_configured_provider()` → `None`, UI по-прежнему `available=false`); оставшиеся блокеры (подтверждение Go, доступность модели в scratch-локации, experimental-маршруты, глобальный конфиг, system prompt, локальная авторизация, персистентный scratch, проверка на реальном OpenCode V2) — в `docs/OPENCODE_V2.md`.

## Этапы практикума

| № | Шаг | Статус |
| --- | --- | --- |
| 1 | Выбрать КСП, вид проверки, тему, границы, контрольные вопросы | ✔ выполнено: стандарт КСП Кировской области, 9 вопросов + отрицательный — `evaluation/questions.md` |
| 2 | Проверить редакцию официального стандарта, сохранить реквизиты | ✔ выполнено (с оговоркой о доступе): утв. 05.12.2022 № 34, в ред. от 18.11.2025 № 32 |
| 3 | Подготовить документ в `data/` | ✔ выполнено: PDF в `data/ksp-kirov/`, формат и текст проверены |
| 4 | Выбрать способ запуска и модели | ◐ Windows-стенд запущен (healthz/UI HTTP 200); Qwen3 Embedding и Jev 1.16 через OpenCode Go настроены (Jev используется в «Выдержках» как decision); Go usage проверен; rerank не выбран; полноценный чат через Go (этап Б) не подтверждён; подготовлен переносимый Linux-bootstrap этапа 0, реальный Linux-запуск ещё не выполнялся |
| 5 | Импортировать документ в RAGFlow | ✔ выполнено на Windows-стенде; для Linux — этап 0, команды `scripts/create_dataset.py`, `upload_document.py`, `parse_document.py` в `docs/DEPLOY.md` |
| 6 | Проверить разбиение на чанки | ✔ выполнено на Windows-стенде: 244 чанка, 61 144 токена, Extractor/VLM выключены; пункты сохраняются в выдаче |
| 7 | Проверить поиск по контрольным вопросам | ✔ выполнено на Windows-стенде: 9/9 фактовых вопросов в top-10 (8/9 на 1-м месте), Q10 без целевого пункта; Linux-повтор — этап 0 (на чистом Linux-хосте) |
| 8 | Проверить ответы со ссылками и отказ на вопрос вне документа | — не начато; заблокировано этапом Б: полноценный чат через Go для юридического RAG не подтверждён (блокер Б). Поиск (retrieval) проверен отдельно и чатом не является |
| 9 | Зафиксировать настройки, ответы, выводы | — не начато; предварительные результаты и ограничения зафиксированы в README/docs/DEPLOY.md |

### Критерии готовности (итог практикума)

- документ из `data/` загружен и разобран;
- чанки сохраняют нумерацию пунктов;
- на контрольные вопросы получены ответы со ссылками на верные пункты;
- на вопрос вне документа система отвечает отказом, а не выдумывает ответ.

## Ограничения

- Рабочий Windows-стенд: RAGFlow v1.1.0 запущен (`D:\RAGFlow`, compose-проект `ragflow-practice`, вне git); default Qwen3 Embedding/Jev настроены; Dataset и документ обработаны; использовался OpenCode Go embedding и decision Jev 1.16 в «Выдержках», chat-вызовы не выполнялись. Для чистого Linux-стенда создан `deploy/bootstrap.py`; реальный запуск на Ubuntu/Debian (этап 0) ещё не выполнялся; этап Б (полноценный чат через Go; блокер) не начат — подготовлены mock-адаптер и loopback HTTP transport локального OpenCode V2 (проверены на временном локальном сервере) без подключения (`docs/OPENCODE_V2.md`); этап В (локальный веб-интерфейс с поиском, выдержками и подключаемой, но недоступной генерацией, `docs/UI.md`) реализован и проверен; этап Г (MCP-поиск для OpenCode, `docs/MCP.md`) реализован и подтверждён вызовом Q01 в родительской сессии пользователя.
- Установочные файлы, `.env` с секретами и сторонний код не коммитились; `D:\RAGFlow` не содержит вложенного `.git` внутри `D:\RAG`.
- OpenCode Go usage проверен: лимиты `ok` (текущие `rolling 7%`, `weekly 7%`, `monthly 5%`), Qwen3 Embedding использован при индексировании/retrieval/выдержках, Jev 1.16 использован как decision в «Выдержках»; полноценный чат через Go для юридического RAG не подтверждён (блокер Б).
- Резервная копия Docker data сохранена на `D:\DockerData-backup-2026-12-27` (не удалять) и лежит на том же диске D:, что и целевые данные.
- Прямой доступ к `ksp43.ru` заблокирован из этой сети; использована архивная копия официального PDF (SHA-256 зафиксирован), живые страницы читались через прокси.
- Актуальность редакции проверена на 27.12.2026; при возобновлении работы стоит перепроверить раздел «Нормативная правовая база».
- Локальные модели, Ollama и GPU не используются и не проверялись.
