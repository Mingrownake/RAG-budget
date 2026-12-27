# HANDOFF: состояние и следующий шаг

**Дата:** 27.12.2026. Начинайте новую сессию с `AGENTS.md`, этого файла, `git status` и `git log -5 --oneline`.

## Где мы сейчас

- **Текущий контур:** Windows-стенд RAGFlow v1.1.0 (`D:\RAGFlow`, compose-проект `ragflow-practice`, CPU-only, только `127.0.0.1`) + локальный UI `web/ksp_ui_server.py` на `http://127.0.0.1:8765/`.
- **Этап Б (полноценный чат через OpenCode Go) — главный блокер:** официального подтверждения chat-сценария OpenCode Go для юридического RAG нет. `llm_id` пуст, `get_configured_provider()` возвращает `None`, `GET /api/capabilities` → `generation.available=false`, `/api/chat` → `503 generation_unavailable`, UI показывает «Генерация недоступна». **Без подтверждения Go не активировать генерацию, не вызывать chat-модели и не подменять провайдера.**
- **Остальные этапы:** этап 0 (Linux bootstrap) подготовлен и проверен автономно, но реальный запуск на Ubuntu/Debian не выполнялся; этап В (UI: «Поиск», «Выдержки» с Jev 1.16, недоступная «Генерация») реализован и проверен live; этап Г (read-only MCP-поиск для OpenCode) реализован и подтверждён Q01. Практические шаги 8–9 (ответы со ссылками и отказ в чате, финальная фиксация) ждут подтверждения этапа Б.
- **Ограничения контура:** только OpenCode Go (embedding/decision); без GPU, Ollama и локальных LLM. `Jev` — decision, а не генератор. «Поиск» и «Выдержки» — не чат.
- **Коммит первой части (штатная авторизация/диагностика):** `c130c8ec3eda435d931ec35fbf7b42a4c62133d5` — `Add official OpenCode client diagnostic auth` (9 файлов). Предыдущие: `71b204e66a21ad0467c229ef7e1367bc5a1b8f8a` (адаптер под постоянную локацию и fail-closed), `49a4a38579a084bf8e135fbad10c3d315df3b306` (адаптер/transport).

## Что уже проверено

**Реально на стенде (27.12.2026):**
- `docker compose -p ragflow-practice -f docker-compose.yml ps`: 6 контейнеров Up (5 healthy); `config --quiet` → OK; `GET http://127.0.0.1/api/v1/system/healthz` → 200 (`status=ok`, все компоненты `ok`).
- `GET http://127.0.0.1:8765/api/capabilities` → 200, `generation.available=false`; UI-сервер слушает `127.0.0.1:8765` (`python -B web/ksp_ui_server.py`).
- Live ранее: «Поиск» Q01 — 200, цель 4.1–4.2 найдена; «Выдержки» Q01 — `supported` (5 цитат, Jev 0.98), Q10 — `insufficient_evidence`; Go usage `rolling 7%`, `weekly 7%`, `monthly 5%`, все `ok`; `/api/chat` — 503. Секреты не выводились.
- OpenCode V2.6.7 через штатный CLI: `/api/info`, `/openapi.json` (174 пути), `/api/experimental/flag` (`no_project=false`), `POST /api/experimental/location/scratch` → `403 ForbiddenError` (scratch не используется). Каталог `D:\RAG-Agent` создан пустым вне проекта; `GET /api/model?location[directory]=D:\RAG-Agent` → 32 модели, `opencode-go/deepseek-v4.1-flash` (`chat`, `enabled`, `active`). Одна пустая сессия с `model/location/permissions=[deny */*]`, без `parentID`/`fork`/prompt, проверена `GET` (фактическая модель с `variant="default"`, локация, единственное правило, 0 сообщений), удалена в `finally`, `GET` после удаления → `SessionNotFoundError`.
- Через официальный **`@opencode/client@2.6.7`** (`scripts/opencode_v2_diagnose.py`): `ok=true`, `stage=complete`; сервис `2.6.7`, локация `D:\RAG-Agent`, каталог 32 модели, target присутствует/enabled/active; сессия создана/проверена/удалена (`session_delete_ok=true`, `session_absent=true`); `D:\RAG-Agent` остался пустым (`entries=0`). Prompt/генерация/модели/инструменты не вызывались.

**Автономно:**
- `python -B -m unittest discover -s tests` → **156 тестов, OK (skipped=2: live MCP и IPv6 connect)**; `tests.test_opencode_v2_provider` — 20, `tests.test_opencode_v2_http` — 15, `tests.test_opencode_v2_diagnose` — 12; `node --check web/static/app.js` и `node --check scripts/opencode_client_bridge/bridge.mjs` — OK; `git diff --check` — OK.
- `deny */*` — правило API-сессии, **не доказанная изоляция ОС**; общий фоновый сервис OpenCode, глобальный конфиг/плагины/MCP и системные политики не изолированы. `D:\RAG-Agent` — постоянный пустой каталог, адаптер его не создаёт и не удаляет; `node_modules` локально устанавливается из lockfile и не коммитится.

## Где что лежит

- `scripts/answer_engine.py` — Jev-выдержки и подключаемая генерация с проверкой цитат (live-провайдер не подключён).
- `scripts/opencode_v2_provider.py` — адаптер `GenerationProvider` (постоянная локация, fail-closed модель/правила); `scripts/opencode_v2_http.py` — stdlib loopback HTTP transport.
- `scripts/opencode_client_bridge/{package.json,package-lock.json,bridge.mjs}` — официальный `@opencode/client@2.6.7`, `Service.discover()`/`Service.headers()` внутри Node; локальная установка: `npm install --ignore-scripts --no-audit --no-fund` в этом каталоге (без глобальных установок).
- `scripts/opencode_v2_diagnose.py` — безопасная no-prompt диагностика через мост (не UI-маршрут, не генерация).
- `web/` — UI и статика; `mcp/ragflow_search_server.py` — read-only MCP; `deploy/bootstrap.py` — Linux bootstrap; `docs/DEPLOY.md`, `docs/UI.md`, `docs/OPENCODE_V2.md`, `docs/PLAN.md`, `docs/ARCHITECTURE.md`, `docs/MCP.md`.
- Ключи: только локальные `.env` (корень `D:\RAG` и `D:\RAGFlow`) — **не выводить, не коммитить, не копировать в docs/ответы**. `README.md` — ежедневные команды Windows и отдельные Linux/bootstrap/SSH команды.

## С чего начать следующей сессии

1. Прочитать `AGENTS.md`, `docs/HANDOFF.md`, `docs/OPENCODE_V2.md`; проверить `git status` и `git log -5 --oneline`. Не перезаписывать чужие изменения.
2. Для ежедневного запуска/остановки Windows-стенда следовать верхнему разделу `README.md` (Docker Desktop, `D:\RAGFlow` compose, отдельное окно `D:\RAG` для UI; без `-v` и без повторной индексации). При занятом `8765` — проверить владельца порта и `CommandLine` процесса; останавливать только подтверждённый `web/ksp_ui_server.py`; иначе использовать `--port 8766` (или другой).
3. **Главный следующий шаг — получить официальное письменное подтверждение/решение по OpenCode Go для chat в юридическом RAG.** Пока подтверждения нет: оставить `llm_id` пустым, `get_configured_provider() → None`, UI `available=false`, не вызывать chat-модели и не добавлять обходной переключатель.
4. После подтверждения (отдельный этап с ревью):
   - решить вопрос system prompt/агента (API принимает только user-text; либо принять сериализацию, либо согласовать отдельного агента) и чистого профиля/сервера;
   - подключить официальные auth-заголовки из `@opencode/client`/`Service.headers()` в loopback HTTP transport (сейчас `bridge.mjs` использует их только в диагностике) либо использовать официальный клиентский транспорт; без передачи заголовков в Python/логи;
   - подключить адаптер в `get_configured_provider()` (без bypass-флага) и проверить на реальном сервере `prompt`/`wait`/`interrupt`, модельный ответ со структурными цитатами Q01, отказ Q10, удаление сессии, лимиты Go/биллинг;
   - проверить Linux-локацию (`/srv/opencode-agent` или `/var/lib/opencode-agent`) и только затем — шаг 8/9 практикума; при необходимости отдельно выполнить этап 0 на чистом Ubuntu/Debian по `README.md`/`docs/DEPLOY.md`.

## Команды проверки

```powershell
# из D:\RAG
python -B -m unittest discover -s tests -v
python -B -m unittest tests.test_opencode_v2_provider -v
python -B -m unittest tests.test_opencode_v2_http -v
python -B -m unittest tests.test_opencode_v2_diagnose -v
node --check web/static/app.js
node --check scripts/opencode_client_bridge/bridge.mjs
git diff --check
```

Безопасная диагностика (создаёт и удаляет максимум одну пустую сессию, **не генерация**; нужен уже работающий OpenCode V2 и пустой `D:\RAG-Agent`):

```powershell
python -B scripts/opencode_v2_diagnose.py
```

## Безопасные границы

- Не читать и не выводить credentials/заголовки; авторизация — внутри официального `@opencode/client`; не открывать чужие сессии и данные.
- Не запускать новые сервисы OpenCode (мост использует `Service.discover()`, только уже работающий); не менять `.env`, глобальные/проектные политики, настройки OpenCode, Docker и `D:\RAG-Agent` без явного разрешения.
- Не выполнять `prompt`/генерацию/вызовы моделей и не включать live-провайдера до подтверждения Go; не использовать `scratch`; не добавлять обходные переключатели; `deny */*` не считать песочницей ОС.
- Не коммитить и не push без явной просьбы; не выводить секреты и полные сырые ответы API/логи.
