# D:\RAG — практикум RAGFlow

## Введение

В этом репозитории начинается практикум по [RAGFlow](https://ragflow.io/) — открытому RAG-движку (лицензия Apache 2.0). RAGFlow разбирает документы с учётом структуры (PDF, DOCX, таблицы и др.), режет их на фрагменты, индексирует и отвечает на вопросы по загруженным материалам со ссылками на источники. Поддерживаются запуск через Docker Compose и из исходников, а также подключение своих LLM, embedding- и rerank-моделей.

Цель практикума — пройти путь от конкретного нормативного документа до проверенных ответов со ссылками на его пункты и убедиться, что на вопрос вне документа система отвечает отказом, а не выдумкой.

> **Статус на 27.12.2026 (обновлён после выполнения скриптов):** RAGFlow v1.1.0 установлен и запущен в изолированном проекте `ragflow-practice` (Docker Compose, CPU, только `127.0.0.1`, вне git: `D:\RAGFlow`); healthz и веб-UI отвечают HTTP 200. В RAGFlow настроены default-модели: `qwen3-embedding-8b` (embedding, Go) и `jev-1.16` (decision, Go); `llm_id` (полноценный чат, этап Б) не задан. Dataset «КСП Кировской области» создан как приватный (`laws`, Russian), PDF загружен и разобран (244 чанка, 61 144 токена), поиск (retrieval) по контрольным вопросам проверен; chat-вызовы не выполнялись, полноценный чат через Go (этап Б) заблокирован. Подробности и команды — в разделе [«Автоматизация RAGFlow через API»](#автоматизация-ragflow-через-api-статус-на-27122026). Среда проверена ([docs/PLAN.md](docs/PLAN.md)); официальный стандарт КСП Кировской области скачан в `data/ksp-kirov/` (каталог исключён из git; прямой доступ к ksp43.ru из этой сети заблокирован, файл получен из архивной копии официального URL — см. `data/ksp-kirov/PROVENANCE.md`); составлены контрольные вопросы ([evaluation/questions.md](evaluation/questions.md)); архитектура обновлена под CPU-сервер без Ollama/GPU: embedding и decision через OpenCode Go, полноценный чат через Go не подтверждён (этап Б — блокер) ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)); учебный маршрут — [docs/LEARNING.md](docs/LEARNING.md). Перенос Docker data на `D:\DockerData` выполнен и проверен: WSL и VHDX на D:, инвентарь совпал с baseline (5 контейнеров, 8 образов, 2 тома), резервная копия сохранена. `RAGFLOW_API_KEY`, `RAGFLOW_BASE_URL` и `OPENCODE_API_KEY` находятся в локальном `.env` (в git не входит); Go usage проверен, Qwen3 Embedding использован при индексировании и retrieval, Jev 1.16 настроен как default decision и используется в режиме «Выдержки» через официальный Go SystemOne (не как LLM). Для чистого Linux-стенда добавлены `deploy/bootstrap.py`, `.env.example`, `docs/DEPLOY.md` и автономные тесты bootstrap; реальный запуск на Ubuntu/Debian не выполнялся (см. этап 0 и docs/DEPLOY.md). Этап Г (MCP-поиск для OpenCode) реализован и проверен вызовом Q01 в родительской сессии; этап В — локальный веб-интерфейс с режимами «Поиск», «Выдержки» (Jev 1.16) и «Генерация» (`web/`, `docs/UI.md`); генеративный runtime не подключён (этап Б и chat через Go остаются заблокированными), выдержки работают через Jev 1.16. В репозитории: этот README, `AGENTS.md`, `.gitignore`, `.env.example`, `.opencode/`, `deploy/`, `mcp/`, `web/`, `scripts/`, `tests/`, `docs/` и `evaluation/`; документ и данные — в `data/` (вне git).

### Материалы подготовки

- [docs/PLAN.md](docs/PLAN.md) — план практикума, проверка среды и сверка с официальным README RAGFlow, статус этапов, ограничения.
- [docs/DEPLOY.md](docs/DEPLOY.md) — этап 0 (развёртывание Linux и проверка чистого стенда): проверка хоста и `vm.max_map_count`, bootstrap, PDF, SSH, `/admin`, Go-модели, Dataset, индексация, проверка поиска, остановка/диагностика; границы этапа 0 → Б → В → Г и блокер Б.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — архитектура для CPU-сервера без Ollama/GPU: разделение поиска, decision и чата, Go embedding/decision, полноценный чат через Go (этап Б) не подтверждён; этап Г — read-only MCP-поиск для OpenCode; этап В — локальный веб-интерфейс визуализации поиска и контекста.
- [docs/MCP.md](docs/MCP.md) — этап Г: read-only MCP stdio сервер поиска по приватному Dataset КСП для OpenCode V2 — установка, подключение, проверка, пример, ограничения.
- [docs/UI.md](docs/UI.md) — этап В: локальный веб-интерфейс КСП на `127.0.0.1:8765` — режимы «Поиск», «Выдержки» (Jev 1.16) и недоступная «Генерация» (подключаемый путь), запуск Windows/Linux/SSH, безопасность, примеры, ограничения.
- [docs/LEARNING.md](docs/LEARNING.md) — учебный маршрут и вопросы для самопроверки.
- [evaluation/questions.md](evaluation/questions.md) — 9 контрольных вопросов по стандарту и отрицательный вопрос про зарплату инспектора (с ключами ответов и опорой на пункты).

## Переносимый запуск на Linux (этап 0 — развёртывание и проверка чистого стенда)

Для чистого клона на Ubuntu/Debian добавлены:

- `deploy/bootstrap.py` — stdlib-only bootstrap: скачивает официальный архив RAGFlow v1.1.0 (`codeload.github.com`, SHA-256 `909f5ff4a41b636d0f0e97ce2c9b7edd9a832c488d8a746f74f38229159a7902`), безопасно извлекает только `docker/`, создаёт уникальные секреты в игнорируемом `.deploy/ragflow/docker/.env` (права `600`), генерирует compose override, проверяет конфигурацию без вывода секретов, получает официальный PDF с проверкой SHA-256 или принимает ручную копию; поддерживает `prepare`, `fetch-pdf`, `check-config`, `up`, `down`, `status`, `doctor`, `logs`.
- `.env.example` — шаблон локального `.env` для скриптов (`RAGFLOW_BASE_URL`, `RAGFLOW_API_KEY`, `OPENCODE_API_KEY`); сам `.env` и `.deploy/` исключены из git.
- `docs/DEPLOY.md` — точные команды от проверки хоста (`vm.max_map_count`) и `git clone <URL>` до SSH-туннеля, `/admin`, создания пользователя, настройки Qwen3 Embedding и Jev через OpenCode Go, локального API-ключа, Dataset, индексации, проверки поиска, остановки без удаления томов, повторного запуска и диагностики.
- `tests/test_deploy_bootstrap.py` — автономные тесты bootstrap без сети: безопасное извлечение, case collision, секреты/идемпотентность, PDF, проверка compose-политик.

Быстрый старт (подробно — в [docs/DEPLOY.md](docs/DEPLOY.md)):

```bash
git clone <REPOSITORY_URL> ragflow-practice && cd ragflow-practice
python3 deploy/bootstrap.py prepare
python3 deploy/bootstrap.py fetch-pdf        # или --manual-file <проверенный PDF>
python3 deploy/bootstrap.py check-config
python3 deploy/bootstrap.py up
curl -fsS http://127.0.0.1/api/v1/system/healthz
python3 deploy/bootstrap.py down             # без -v: тома сохраняются
```

Границы этапа 0: **отдельный** проект `ragflow-lab`, только loopback-порты RAGFlow, внутренние БД не публикуются, без `docker.sock`/GPU/`privileged`; архивный SHA-256 проверяется, PDF берётся только с официального URL или из проверенной ручной копии (без Internet Archive). **Блокер Б:** OpenCode Go официально не подтверждает chat-модели для юридического RAG (документация Go разрешает любому клиенту только embedding/decision), поэтому полноценный чат через Go (этап Б) не подключён — `llm_id` пуст, Jev используется только как decision, другие платные сервисы не подключаются. UI RAGFlow требует default LLM для создания Dataset, поэтому Dataset создаётся API-скриптом без chat-LLM; индексация и проверка поиска (retrieval, не чат) выполняются отдельно. Реальный запуск Linux-стека в текущей среде не выполнялся — проверены только bootstrap, `docker compose config` в чистом временном каталоге и повторный bootstrap; это ограничение этапа 0. Согласованные этапы: **0** — развёртывание Linux и проверка чистого стенда; **Б** — полноценный чат через Go (сейчас блокер); **В** — собственный интерфейс с визуализацией поиска и контекста; **Г** — интеграция поиска через MCP для OpenCode.

## Автоматизация RAGFlow через API (статус на 27.12.2026)

Реализованы компактные stdlib-скрипты (Python 3.10+; проверено на Python 3.14.5) и автономные тесты. Секреты читаются из локального `.env` (или окружения), в вывод не попадают; запросы к RAGFlow идут только на loopback IP без редиректов и прокси, `OPENCODE_API_KEY` отправляется только на официальный `https://opencode.ai/inference/go/v1/usage`. Chat-модели, Jev, DeepSeek и платные fallback не вызывались.

### Файлы

- `scripts/ragflow_common.py` — общий модуль: загрузка `.env`, запрет не-loopback и редиректов, редактирование секретов, RAGFlow HTTP-клиент, проверка Go usage, проверка parser_config, идемпотентные помощники.
- `scripts/check_models.py` — healthz, `GET /api/v1/models/default` (с fallback на `/models` и `/users/me/models`), доступность/назначение `qwen3-embedding-8b` и `jev-1.16`, безопасные base_url провайдеров, Go usage.
- `scripts/create_dataset.py` — создаёт приватный Dataset «КСП Кировской области» (`parse_type=1`, `parser_id=laws`, `language=Russian`, `permission=me`) с Qwen3 Embedding; при наличии совместимого Dataset переиспользует его, несовместимый/дубликат — блокер.
- `scripts/upload_document.py` — сверяет локальный PDF с SHA-256 из `evaluation/questions.md`, загружает только `data/ksp-kirov/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf`; повторный запуск не создаёт дубликат.
- `scripts/parse_document.py` — проверяет лимиты Go usage до индексации, безопасный parser_config (Extractor/VLM выключены) и запускает `POST /api/v1/datasets/{id}/chunks`; ждёт терминальный статус, повторный запуск не переиндексирует завершённый документ.
- `scripts/retrieval_test.py` — retrieval через `POST /api/v1/retrieval` с `keyword=false`, пустыми `cross_languages`, без rerank и LLM-опций; сверяет пункты в top-10 по контрольным вопросам.
- `tests/test_rag_scripts.py` — автономные тесты (без сети): ошибки API и редактирование секретов, loopback/redirect/allowlist, идемпотентность создания/загрузки/парсинга, запрет LLM-опций.

### Команды (из корня `D:\RAG`)

```powershell
python scripts/check_models.py
python scripts/create_dataset.py
python scripts/upload_document.py
python scripts/parse_document.py --timeout 900 --poll-interval 5
python scripts/retrieval_test.py --top-k 10
python -m unittest discover -s tests -v
python -m unittest discover -s tests -p "test_rag_scripts.py" -v
git diff --check
```

### Выполнено и результаты

- **Модели и здоровье:** `check_models.py` — `ok: true`; healthz: `db/redis/doc_engine/storage/message_queue = ok`. Default-модели: `qwen3-embedding-8b` (`embedding`, provider `OpenAI-API-Compatible`, instance `pencode-go-embedding`, base_url `https://opencode.ai/inference/go/openai/v1`) и `jev-1.16` (`decision`, provider `SystemOne`, instance `pencode-go-decision`, base_url `https://opencode.ai/inference/go/systemone/v1`). `llm_id` пуст. В `/api/v1/models` также видна дополнительная запись `jev-1.16` с типом `chat` (`OpenAI-API-Compatible`); она не выбиралась и не вызывалась, default decision — `SystemOne/jev-1.16`.
- **Go usage:** до индексации — `rolling 3%`, `weekly 6%`, `monthly 4%` (все `ok`); после индексации и retrieval — `rolling 4%`, `weekly 6%`, `monthly 4%` (все `ok`). Точный расход в долларах endpoint usage не возвращает; по тарифу Qwen3 Embedding $0.01/1M токенов и 61 144 токенам документа ориентир — менее $0.001 (оценка, не биллинг). Платного fallback не было.
- **Dataset:** `create_dataset.py` создал приватный Dataset `КСП Кировской области` (`id 0481a877390d4bc3946c1d103eb7d4d5`, `parser_id=laws`, `language=Russian`, `permission=me`, embedding `qwen3-embedding-8b@pencode-go-embedding@OpenAI-API-Compatible`). Повторный запуск: `created: false`. Parser config содержит `Extractor:AutoExtractDefault` с выключенными keywords/questions/tags/summary/metadata, `Parser:HipSignsRhyme` с `enable_vision_enhancement=false`, `vlm.llm_id=""`; LLM-опции не включались.
- **Документ:** `upload_document.py` сверил SHA-256 `39eb4a2cd06dda32b529e33822a6357a4c950c65bb471aaac057c72426b02c9d` (693 512 байт) и загрузил PDF (`document_id b76011964b024413adc6e51f80b1d628`); повторный запуск: `uploaded: false`.
- **Парсинг:** документ обработан за 374.97 с: `ingestion_status=COMPLETED`, 244 чанка, 61 144 токена. Первый запуск `parse_document.py` запустил разбор, но скрипт не распознал статус Go API `COMPLETED` и дождался таймаута 900 с; после исправления маппинга статусов (и добавления регрессионного теста) повторный запуск вернул `skipped_start: true` и не запускал разбор повторно. Дубликатов и повторной индексации нет.
- **Retrieval (top-10, гибридный поиск без rerank):** все 9 фактовых вопросов попали в цель: Q01 п.4.1–4.2 — место 1; Q02 п.5.3.1 — 1; Q03 п.5.4.1 — 1; Q04 п.6.2.2 — 1; Q05 п.6.7.2/7.1 — 1; Q06 п.6.6.1 — 1; Q07 «30 рабочих дней» — 1; Q08 п.7.2.6 — 2; Q09 п.7.3.1 — 1. Q10 (негативный, зарплата инспектора) целевого пункта не имеет, что ожидаемо; это проверка поиска (retrieval), а не чата. Ответы полноценного чата через Go и отказ на Q10 не проверялись: этап Б заблокирован (chat через Go для юридического RAG не подтверждён).
- **Ограничения:** `llm_id` пуст, полноценный чат через Go (этап Б) и шаг 8 не проверялись; Jev 1.16 вызывался только как decision в «Выдержках», не как генератор; DeepSeek Flash через Go не вызывался; лимиты Go общие с coding-агентом; `qwen3-embedding-8b` передаётся в Go при индексировании и retrieval (пользователь согласовал); `.env` и секреты не коммитились и не выводились.

## MCP-сервер поиска для OpenCode (этап Г)

Реализован read-only MCP stdio сервер `mcp/ragflow_search_server.py` (Python stdlib) для поиска строго по приватному Dataset «КСП Кировской области» через существующие безопасные функции `scripts/ragflow_common.py` и `scripts/retrieval_test.py`. Сервер не изменяет данные, не вызывает chat/decision и других провайдеров, не печатает секреты и не принимает токены в аргументах; ограничивает вопрос 500 символами, `top_k` — 1..10 (по умолчанию 5), таймаут поиска 45 с и Go usage 15 с; возвращает источники, оценки и фрагменты с пометкой `untrusted`.

- Подключение: только в проектной `.opencode/opencode.jsonc` — `mcp.servers.ragflow-ksp` (`type: local`, `command: ["python", "mcp/ragflow_search_server.py"]`, `cwd: "."`, `protocol: "legacy"`); остальные настройки сохранены. Для Ubuntu/Debian, если нет команды `python`, замените её на `python3`.
- Документация, пример вызова, проверка в OpenCode V2 и ограничения — [docs/MCP.md](docs/MCP.md).
- Автономные тесты: `python -B -m unittest tests.test_mcp_server -v`; полная suite: `python -B -m unittest discover -s tests -v`.
- Live smoke (одна публичная контрольная Q01, один retrieval через Qwen3 Embedding, проверка Go usage до/после): `$env:RAGFLOW_MCP_LIVE_SMOKE='1'; python -B -m unittest tests.test_mcp_server.LiveStdioSmokeTests -v` (снять переменную после запуска).
- Проверено 27.12.2026: V2 CLI `mcp list` → `✓ ragflow-ksp connected`; stdio smoke `initialize` / `tools/list` / `tools/call` по Q01 прошёл, целевой пункт 4.1–4.2 найден, Go usage до/после `rolling 6%`, `weekly 7%`, `monthly 5%` — все `ok`. Проверка вызова в родительской сессии OpenCode выполнена пользователем (Q01) — этап Г подтверждён.

## Локальный веб-интерфейс: поиск, выдержки и подключаемая генерация (этап В)

Реализован собственный локальный веб-интерфейс на `127.0.0.1:8765` с тремя режимами: **«Поиск»**, **«Выдержки»**, **«Генерация»**. Поиск и выдержки — не чат; генерация явно недоступна, пока OpenCode Go не подтвердит chat для юридического RAG.

- `web/ksp_ui_server.py` — stdlib-only HTTP-сервер: фиксированные `web/static/{index.html,app.js,styles.css}`, `GET /api/capabilities` (доступность генерации и лимиты, без секретов) и `POST /api/search`, `/api/excerpts`, `/api/chat`; проверяет `Host`/`Origin`, `Content-Type`, `Content-Length` и лимит 8 КБ; без CORS, журналов запросов, утечки секретов и HTML-инъекций.
- `POST /api/search` — обычный поиск через `search_ksp()` без дублирования логики.
- `POST /api/excerpts` — выдержки через `scripts/answer_engine.py`: до 5 кандидатов, один запрос к официальному Go System One `https://opencode.ai/inference/go/systemone/v1/systemone` (`jev-1.16`, ASCII-ID `F1..F5`, Noul на фрагмент, порог 0.70, проверка схемы ответа, Go usage `ok` до вызова, без fallback). Возвращает только дословные `quote` из источников с источником/оценками; различает `supported`, `insufficient_evidence` и ошибку API Jev `50x jev_api`; номера пунктов не придумывает; фрагменты помечены `untrusted`.
- `POST /api/chat` — подключаемая генерация (`GenerationProvider`), но live-провайдер не зарегистрирован: `503 generation_unavailable` с причиной. Путь с внедряемым тестовым провайдером (только тесты) включает ограниченный контекст (≤5 фрагментов/6000 символов), историю (≤4 сообщений/1200 символов), prompt со строгим JSON и **структурную проверку** (не смысловую): в ответе обязательны маркеры `[S#]`; неизвестные/некорректные/отсутствующие ссылки или ссылка без валидной цитаты отклоняют весь ответ; цитата должна быть непустой (не пробельной) точной подстрокой переданного фрагмента; неиспользованные цитаты исключаются (`unused_citations`), неверные отбрасываются (`dropped_citations`), при пустом контексте — отказ без вызова провайдера.
- UI проверяет `/api/capabilities`: при `generation.available=false` явно показывает «Генерация недоступна» с причиной; при внедрённом провайдере форма генерации включается, UI отображает ответы/отказы, маркеры `[S#]`, проверенные цитаты, контекст и отправляет ограниченную историю чата (последние 4 сообщения/1200 символов).
- UI: русский адаптивный интерфейс с вкладками режимов, состояниями ожидания/ошибки/пустоты/«Недостаточно подтверждения», карточками с источником и раскрываемым текстом, подсветкой пунктов, оценками сходства (не вероятностями), Jev probability и токенами Jev, общей длительностью, просмотром контекста, Go usage до/после и историей страницы в памяти с кнопкой «Очистить».
- Запуск: Windows — `python web/ksp_ui_server.py`; Linux — `python3 web/ksp_ui_server.py`; удалённо — SSH-туннель `ssh -N -L 8765:127.0.0.1:8765 user@host` и `http://127.0.0.1:8765/`. Подробно — [docs/UI.md](docs/UI.md).
- Тесты: `python -B -m unittest tests.test_answer_engine -v`, `python -B -m unittest tests.test_web_ui -v`, полная suite `python -B -m unittest discover -s tests -v`, `node --check web/static/app.js`.
- Проверено 27.12.2026: полная suite — **109 тестов, OK** (1 live-тест MCP пропущен по умолчанию); `node --check` — OK. Live HTTP smoke при Go usage `rolling 7%`, `weekly 7%`, `monthly 5%` (`ok`):
  - Q01, `POST /api/search` (`top_k=1`) — 200, цель 4.1–4.2 найдена, `elapsed_ms=7975.9`;
  - Q01, `POST /api/excerpts` (`top_k=5`) — 200, `supported`, 5/5 дословных цитат, Jev probability 0.98, пункт 4.1–4.2 в цитатах, Jev tokens 4338/89, `elapsed_ms=5543.3`, usage before/after `ok`;
  - Q10, `POST /api/excerpts` (`top_k=5`) — 200, `insufficient_evidence`, 0 цитат, Jev probability 0.01/0.01/0.01/0.01/0.00, Jev tokens 4044/89, `elapsed_ms=16012.4`, usage before/after `ok`;
  - `POST /api/chat` — 503 `generation_unavailable` с причиной про chat-модели; кириллица корректна, утечек секретов и CORS нет.
- Сервер оставлен запущенным на `http://127.0.0.1:8765/`.

## План практикума RAGFlow

1. **Выбрать конкретную КСП и вид проверки.** Зафиксировать тему, границы (нужные разделы и пункты) и набор контрольных вопросов: несколько фактовых по документу и один вопрос, ответа на который в документе заведомо нет.
2. **Проверить редакцию официального стандарта.** Найти выбранный документ в официальном источнике, убедиться, что редакция действующая (с учётом изменений), и сохранить реквизиты: обозначение, наименование, дату введения, ссылку.
3. **Подготовить публичный документ в `data/`.** Скачать официальную публикацию стандарта в `data/` (PDF или DOCX; каталог локальный и в git не попадает). Проверить, что текст читается, а пункты пронумерованы и пригодны для цитирования.
4. **Выбрать способ запуска и модели.** Запуск: Docker Compose (рекомендуется; нужны Docker ≥ 24.0.0 и Docker Compose ≥ v2.26.1, ориентир — 4 CPU, 16 ГБ RAM, 50 ГБ диска) или из исходников (сложнее: Go 1.27, Clang 20, CMake ≥ 4.0 и др.). Модели: CPU-контур без Ollama и GPU; embedding — `qwen3-embedding-8b` и decision — Jev через OpenCode Go, rerank не выбран; полноценный чат через Go (этап Б) не подтверждён. Выбор записать.
5. **Импортировать документ.** Запустить RAGFlow, создать базу знаний, загрузить документ из `data/`, выбрать шаблон разбиения (chunk method) и запустить парсинг.
6. **Проверить разбиение.** Просмотреть чанки: пункты не разорваны, номера и заголовки сохранены, таблицы и приложения читаемы. При необходимости изменить размер чанка/перекрытие или шаблон и переиндексировать.
7. **Проверить поиск.** Убедиться, что на контрольные вопросы поиск (гибридный: векторный + BM25 + rerank) выдаёт нужные пункты, а не только близкие по теме фрагменты; зафиксировать результаты.
8. **Проверить ответы со ссылками на пункты.** Задать контрольные вопросы в чате: ответы должны опираться на документ, а ссылки — вести на конкретные пункты; каждый ответ сверить с текстом стандарта. Отдельно задать **вопрос без ответа** в документе: система должна сообщить, что данных недостаточно, и не придумывать пункты и цитаты.
9. **Зафиксировать итог.** Записать выбранные запуск, модели и настройки разбиения, вопросы и фактические ответы со ссылками, выводы и что осталось улучшить.

**Статус шагов:** 1–3 выполнены; 4 — выбраны Docker Compose и CPU-контур ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)): Go embedding `qwen3-embedding-8b` (проверен при индексировании и retrieval) и decision Jev 1.16 (настроен как default и используется в «Выдержках» как decision), полноценный чат через Go (этап Б) не подтверждён, rerank не выбран; перенос Docker data на `D:\DockerData` выполнен и проверен; RAGFlow v1.1.0 установлен и запущен (healthz/UI HTTP 200); 5–7 выполнены: приватный Dataset создан, PDF загружен (SHA-256 сверен) и разобран (244 чанка), поиск (retrieval) проверен по 9 фактовым вопросам и негативному Q10; 8–9 не начаты — нужен подтверждённый полноценный чат через Go (этап Б, блокер Б), см. раздел [«Автоматизация RAGFlow через API»](#автоматизация-ragflow-через-api-статус-на-27122026).

### Критерии готовности

- документ из `data/` загружен и разобран;
- чанки сохраняют нумерацию пунктов;
- на контрольные вопросы получены ответы со ссылками на верные пункты;
- на вопрос вне документа система отвечает отказом, а не выдумывает ответ.

## AI-связка для OpenCode

В этом проекте настроена схема: **GPT-6.3 Astra (low) планирует и проверяет**, **DeepSeek V4.1 Flash (OpenCode Go) выполняет**.

### Подключение ChatGPT

1. Откройте проект `D:\RAG` в OpenCode 2.x (приложение Rune).
2. В чате выполните `/connect`.
3. Выберите **OpenAI** → **Sign in with ChatGPT**.
4. Войдите в браузере в аккаунт ChatGPT с подпиской Plus или Pro.

Подписка расходуется по лимитам ChatGPT; API-ключ не нужен. После входа создайте новую сессию командой `/new`.

> В PowerShell команда `opencode` из PATH сейчас указывает на старую версию 1.18.11, а приложение Rune работает на OpenCode 2.6.7. Для настройки используйте интерфейс Rune, а не старый CLI.

### Как идёт работа

1. Новая сессия автоматически открывается с агентом **Architect** (`openai/gpt-6.3-astra#low`).
2. Architect изучает проект, предлагает план и ждёт подтверждения.
3. После подтверждения Architect вызывает субагента **Executor** (`opencode-go/deepseek-v4.1-flash#max`).
4. Executor меняет файлы, запускает проверки и возвращает отчёт.
5. Architect проверяет diff и изменённые файлы; при замечаниях отправляет Executor на доработку.
6. Пользователь получает итоговый отчёт.

Служебные агенты (заголовок сессии, summary, compaction) переведены на дешёвую модель OpenCode Go, чтобы не тратить лимит ChatGPT.

### Файлы

- `.opencode/opencode.jsonc` — модель по умолчанию, политика провайдеров и настройки агентов.
- `.opencode/agents/architect.md` — планировщик и ревьюер без права редактирования (кроме чтения и читающих git-команд).
- `.opencode/agents/executor.md` — исполнитель с правом редактирования и запуска команд.

Чтобы заменить модель исполнения на более дешёвую, поменяйте `#max` на `#high` или `#low` в `.opencode/agents/executor.md`. Вариант планировщика меняется в `.opencode/agents/architect.md` и в `providers.openai.models.gpt-6.3-astra.settings.reasoningEffort` в `.opencode/opencode.jsonc`.

### Область действия

Конфигурация и агенты лежат в `D:\RAG\.opencode`, поэтому действуют только в этом проекте и его подпапках. Внутри проекта политика разрешает только провайдеров `openai` и `opencode-go`.

Учётная запись ChatGPT (OAuth-токен) хранится в общих аккаунтах OpenCode, а не в папке проекта: технически OpenCode не умеет привязывать один OAuth-вход к отдельному проекту. В других проектах OpenAI не выбран по умолчанию, но может появиться в `/models`; не выбирайте его там, если не хотите использовать эту подписку вне `D:\RAG`.
