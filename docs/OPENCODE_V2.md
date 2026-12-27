# Подготовительный адаптер OpenCode V2 для этапа Б (не подключён)

**Статус на 27.12.2026:** официальное подтверждение chat-сценария OpenCode Go для юридического RAG не получено, поэтому live-генерация по-прежнему не подключена: `scripts/answer_engine.py` возвращает `get_configured_provider() -> None`, `GET /api/capabilities` сообщает `available=false`, `POST /api/chat` отвечает `503 generation_unavailable`, UI показывает «Генерация недоступна».

В рамках безопасной подготовки добавлен отдельный компактный адаптер `scripts/opencode_v2_provider.py` с классом `OpenCodeV2GenerationProvider` (реализует `GenerationProvider`, метод `generate(messages, *, timeout)`), проверяемый автономно на mock transport и в интеграционных тестах с настоящим stdlib loopback HTTP transport (`scripts/opencode_v2_http.py`) против временного локального HTTP-сервера. Адаптер работает с явно переданным постоянным пустым каталогом-локацией (Windows: `D:\RAG-Agent`, Linux: `/srv/opencode-agent` или `/var/lib/opencode-agent`), который оператор создаёт заранее; адаптер не создаёт каталоги и не использует experimental scratch. Live-генерация к модели не подключена; транспорт передаётся только программной инъекцией, обходных переключателей нет.

## Доказательства официальной схемы V2

Источник: <https://opencode.ai/docs/openapi.json> (получено 27.12.2026; `info.title = "opencode HttpApi"`, `info.version = "0.0.1"`, описание — «Experimental HttpApi surface for selected instance routes.», 174 пути / 214 операций / 628 схем; HTML-справочник — <https://opencode.ai/docs/build/api>). Дополнительно сверены <https://opencode.ai/docs/permissions/>, <https://opencode.ai/docs/agents/>, <https://opencode.ai/docs/models/>, <https://opencode.ai/docs/providers/>, <https://opencode.ai/docs/build/client/> и <https://opencode.ai/docs/cli/>.

Использованные операции и их контракты (без домыслов):

| Операция | Запрос по схеме | Ответ по схеме | Ключевые слова схемы/документации |
| --- | --- | --- | --- |
| `POST /api/experimental/location/scratch` | без тела | `200` → `Location.PublicRef` `{directory: string}`; при выключенном флаге — `403 ForbiddenError` | **Адаптером не используется:** V2.6.7 требует feature-флаг `no_project`; фактически получен `403 ForbiddenError`, `GET /api/experimental/flag` показал `no_project=false` (см. раздел проверки ниже) |
| `POST /api/session` | `{model: Model.Ref {id, providerID, variant?}, location: {directory}, permissions: Permission.Ruleset}`; `additionalProperties: false` | `200` → `{data: Session.Info}` | `permissions`: «Applied on top of the agent's rules.» `location` по умолчанию — рабочий каталог сервера; `parentID` создаёт дочернюю сессию; `id` переиспользует существующую сессию. Адаптер передаёт `location` существующего выделенного каталога |
| `POST /api/session/{sessionID}/prompt` | `{text: string}`; `additionalProperties: false` | `200` → `{data: Session.Inbox.User}` | «Send a user message and start the agent… Returns once the message is queued, not when the agent finishes: wait with POST /api/experimental/session/:sessionID/wait …, then read the reply with GET /api/session/:sessionID/message.» |
| `POST /api/experimental/session/{sessionID}/wait` | без тела | `204` | «Wait until the session's agent stops running in this server process. Returns at once when idle. Experimental» |
| `GET /api/session/{sessionID}/message?order=asc` | query `order=asc` | `200` → `SessionMessagesResponse {data: Session.Message.Info[], cursor: {previous?, next?}}` | `Session.Message.Info` — объединение типов `agent-switched`, `model-switched`, `location-switched`, `user`, `synthetic`, `system`, `skill`, `shell`, `assistant`, `compaction`, `idle`; элементы inbox не входят |
| `DELETE /api/session/{sessionID}` | без тела | `204` | «Delete a session and its child sessions.» |
| `POST /api/session/{sessionID}/interrupt` | без тела | `200` → `SessionInterruptResponse {interrupted: boolean}` | «Stop the session's agent if it is running in this server process…» |

Схемы ответов, на которые опирается разбор:

- `Session.Info` (обязательные `id`, `projectID`, `cost`, `tokens`, `time`, `location`; опциональные `parentID`, `fork`, `model`, `permissions`, `agent` и др.).
- `Permission.Rule` = `{action: string, resource: string, effect: "allow" | "deny" | "ask"}`, `Permission.Ruleset` = массив правил. Документация permissions: `*` — wildcard, «the last matching rule wins», операция запрещена при любом `deny`; базовая политика агентов начинается с `{action: "*", resource: "*", effect: "allow"}`; пример из документации — `{action: "*", resource: "*", effect: "deny"}`. Встроенные действия включают `read`, `edit`, `glob`, `grep`, `shell`, `subagent`, `skill`, `question`, `webfetch`, `websearch`, `generate_image`, `external_directory`, MCP-инструменты и `execute`.
- `Session.Inbox.User` (обязательные `id`, `sessionID`, `time`, `type: "user"`, `payload: {text}`, `delivery: "steer" | "queue"`).
- `Session.Message.User` (`id`, `time`, `text`, `type: "user"`, опциональные `files`/`agents`/`skills`).
- `Session.Message.Assistant` (обязательные `id`, `time`, `type: "assistant"`, `agent`, `model: Model.Ref`, `content: [Text | Reasoning | Tool]`; опциональные `finish: "stop" | "length" | "tool-calls" | "content-filter" | "error" | "unknown"`, `error: Session.StructuredError`, `cost`, `tokens`).
- `Session.Message.Assistant.Text` = `{type: "text", text}`, `Reasoning` = `{type: "reasoning", text}`, `Tool` = `{type: "tool", …}`.
- `Session.Message.Idle` = `{type: "idle", outcome: "succeeded" | "failed" | "interrupted", error?}`.
- Ошибки API — объекты с полем `_tag` (например, `UnauthorizedError`, `InvalidRequestError`, `SessionNotFoundError`, `ConflictError`, `ServiceUnavailableError`, `ProviderRequestError`, `UnsupportedModelError`) и текстовым `message`.

## Что делает адаптер

Один вызов `generate(messages, timeout)` — одна разовая сессия в заранее созданном выделенном каталоге:

1. `location_directory` передаётся в конструктор как обязательный явный абсолютный путь (Windows `D:\...` или POSIX `/...`). Адаптер проверяет путь лексически, ничего не создаёт на диске и не обращается к scratch. Отклоняются относительные пути, `..`, UNC, корни дисков/ФС, системные каталоги, домашние каталоги, `tmp`/`var/tmp`, `Program Files`/`Windows`/`ProgramData`, а также сам проект и его предки/потомки.
2. `POST /api/session` с ровно тремя полями:
   - `model: {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"}` (константы модуля, переопределить нельзя);
   - `location: {"directory": <location_directory>}`;
   - `permissions: [{"action": "*", "resource": "*", "effect": "deny"}]`.
   `id`, `parentID`, `title`, `agent`, `metadata` не передаются: сервер сам создаёт новую сессию без родителя и без истории других пользователей. Фактический ответ V2.6.7 может содержать `model.variant = "default"` — это та же заданная модель, адаптер принимает `default`, но отвергает другие варианты.
3. `POST /api/session/{id}/prompt` с телом `{"text": <prompt>}` (без `files`, `agents`, `skills`). Возврат означает только постановку в очередь.
4. `POST /api/experimental/session/{id}/wait` — ожидание остановки агента; общий дедлайн `timeout` (по умолчанию 30 с, как `GENERATION_TIMEOUT_SECONDS`) ограничивает каждый запрос и проверяется после возврата transport.
5. `GET /api/session/{id}/message?order=asc` — чтение сообщений только что созданной сессии (другие сессии не читаются и не перечисляются).
6. В `finally` — `POST /api/session/{id}/interrupt` (только при таймауте, best-effort) и `DELETE /api/session/{id}` (всегда, best-effort; если генерация уже завершилась успешно, а удаление не удалось — возвращается безопасная ошибка очистки; если уже есть основная ошибка, она не подменяется).

Transport передаётся в конструктор как `transport(method, url, headers, body, timeout) -> (status, raw_bytes)`; сам адаптер транспорт не создаёт. В `scripts/opencode_v2_provider.py` по-прежнему нет сетевых импортов (`urllib.request`, `http.client`, `socket`, `requests`, `httpx`), нет `print`, логирования и записи файлов. Base URL по умолчанию `http://127.0.0.1:4096`, допускается только loopback IP без path/query/credentials (проверка `normalize_loopback_base_url`).

Для реального HTTP добавлен отдельный stdlib-модуль `scripts/opencode_v2_http.py` с классом `LoopbackHttpTransport`, подключаемый только программной инъекцией в `OpenCodeV2GenerationProvider`:

- строго фиксированный origin `http://127.0.0.1:<port>` или `http://[::1]:<port>` с явным портом (только `http`, без path/query/credentials; `localhost`, `0.0.0.0`, `::`, другие loopback-адреса и URL с другим origin отклоняются до соединения);
- allowlist методов, маршрутов, query и тела ровно под вызовы адаптера (`POST /api/session`, `POST /api/session/{id}/prompt`, `POST /api/experimental/session/{id}/wait`, `GET /api/session/{id}/message?order=asc`, `POST /api/session/{id}/interrupt`, `DELETE /api/session/{id}`); маршрут `POST /api/experimental/location/scratch` явно запрещён; тела разрешены только для `session`/`prompt` и ограничены 256 КБ; query только `order=asc` у сообщений;
- заголовки проверяются (имя/значение, без CR/LF и управляющих символов, не более 32 заголовков), запрещены `Host`, `Content-Length`, `Connection`, `Transfer-Encoding`, `Upgrade`, `Proxy-*`, `Expect`, `TE`, `Trailer`, `Keep-Alive`; заголовки и их значения никогда не пишутся в ошибки и логи;
- без redirect: 3xx не преследуется и возвращается адаптеру как статус (адаптер отвергает его как HTTP-ошибку), заголовок `Location` никуда не выводится; без proxy и переменных окружения (`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` игнорируются, используется прямой `http.client`);
- лимит ответа 1 МиБ (проверяется по `Content-Length` и при чтении), общий дедлайн запроса (сокетный таймаут + проверка после `getresponse` и при каждом чтении), корректная обработка JSON и `204 No Content` без тела, безопасные фиксированные ошибки (`LoopbackTransportError`, таймаут остаётся `TimeoutError` для adapter cleanup);
- включающего флага, переменных окружения, CLI или автоподключения нет: `get_configured_provider()` остаётся `None`, UI по-прежнему сообщает недоступность.

Дополнительные заголовки (например, для локальной авторизации) можно передать вызывающим кодом; `Accept: application/json` и `Content-Type: application/json` для JSON-тела выставляются адаптером; заголовки никуда не пишутся.

## Изоляция и проверки ответов

- **Без истории других пользователей:** новая сессия без `id`/`parentID`, без `fork`; адаптер отвергает ответ сессии с `parentID` или `fork`, а также сессию не в настроенной выделенной локации. Сообщения читаются только по ID созданной сессии; при наличии `cursor.next` ответ отвергается.
- **Только заданная модель (fail-closed):** модель фиксирована в запросе; `Session.Info.model` обязателен — при отсутствии, `null` или несовпадении с `opencode-go/deepseek-v4.1-flash` адаптер отказывает до `prompt` и удаляет созданную сессию в `finally`. Серверный вариант `default` принимается, другие варианты (`low`/`high` и т. п.) отвергаются; `model` каждого assistant-сообщения и сообщение `model-switched` на другую модель также отвергаются.
- **Выделенный каталог без автосоздания:** путь обязан быть явным абсолютным (Windows/POSIX), не совпадать с проектом/его предками/потомками и не указывать на корень, домашний, системный или временный каталог; адаптер не создаёт каталог и не использует scratch. Каталог должен быть создан оператором заранее и оставаться пустым. Конфигурация `deny */*` и проверки адаптера **не доказывают изоляцию на уровне ОС**: это ограничения API-сессии, а не песочница процесса/файловой системы.
- **Без инструментов и записи (fail-closed):** `Session.Info.permissions` обязателен и должен быть ровно списком из одного правила, точно равного `{"action": "*", "resource": "*", "effect": "deny"}`. Отсутствие, `null`, пустой список, лишние правила (в том числе несколько `deny` или `allow` перед `deny`), неверные `action`/`resource`/`effect` или лишние ключи в правиле — отказ до `prompt` с удалением созданной сессии в `finally`. В prompt не передаются `files`, `agents`, `skills`; в сессии допускаются только сообщения `user` (ровно одно, с точным текстом нашего prompt), `assistant` (ровно одно), `idle`, `agent-switched`, `model-switched`. Любые `shell`, `skill`, `system`, `synthetic`, `location-switched`, `compaction` или непустые вложения отвергаются. В assistant-сообщении допускаются только части `text` и `reasoning`; часть `tool`, `finish = "tool-calls"`, `finish = "length" | "content-filter" | "error"`, `error` и пустой текст приводят к ошибке.
- **Без утечек секретов и логов:** исключения transport заменяются фиксированными сообщениями; из HTTP-ошибок берутся только статус и безопасный `_tag`, текст `message` и тело не выводятся; `Session.StructuredError` даёт только `type` и `status`, без `message`/`response`; логирование отсутствует.
- **Таймауты и ошибки:** истёкший дедлайн, `TimeoutError` transport или превышение времени после возврата transport дают `GenerationProviderError("OpenCode V2 request timed out")`; при этом сессия прерывается и удаляется. Невалидный JSON, неожиданные коды/типы, ошибки схемы, чужие сообщения/модель и ошибки очистки дают безопасный `GenerationProviderError`, который `answer_engine.chat_answer` и UI обрабатывают как `generation_format`/`generation_provider` (502) без утечек.

## Важное ограничение: prompt и системная роль

Схема `POST /api/session/{sessionID}/prompt` принимает только пользовательский `text` (плюс вложения/скиллы/агенты, которые адаптер не использует); передать отдельные роли `system`/`assistant` или свой системный prompt в `session.create` схема не позволяет (только `agent` из настроенных агентов). Поэтому адаптер детерминированно сериализует `messages` от `build_generation_messages()` (системный prompt + ограниченная история + текущий вопрос с уже отобранными фрагментами) в один пользовательский текст с явными метками. Встроенный системный prompt агента OpenCode и глобальные инструкции при этом остаются на стороне сервера. Это функциональное ограничение (не обход изоляции) и один из пунктов проверки после подтверждения.

## Проверка на действующем OpenCode V2.6.7 (27.12.2026)

Выполнена только через штатный CLI установленного V2.6.7 (полный путь к `opencode-cli.exe`, автоматическая service discovery/авторизация CLI; credentials, заголовки и сырые ответы не выводились):

- локальная `GET /openapi.json` подтвердила 174 пути и наличие маршрутов адаптера;
- `POST /api/experimental/location/scratch` вернул `403 ForbiddenError`; по исходникам V2.6.7 это проверка feature-флага `no_project`, а `GET /api/experimental/flag` вернул `no_project=false`; в `.opencode/opencode.jsonc` проекта `experimental.no_project`/`all_flags` не заданы. Scratch не создавался и адаптером не используется;
- создан постоянный пустой каталог `D:\RAG-Agent` вне проекта; `GET /api/model?location[directory]=D:\RAG-Agent` (первый снимок до завершения загрузки провайдеров вернул 0 моделей, следующий — 32) показал совпадение локации и наличие `opencode-go/deepseek-v4.1-flash` (`type=chat`, `enabled=true`, `status=active`);
- создана ровно одна пустая тестовая сессия с `model={"id":"deepseek-v4.1-flash","providerID":"opencode-go"}`, `location={"directory":"D:\\RAG-Agent"}` и `permissions=[{"action":"*","resource":"*","effect":"deny"}]`, без `parentID`/`fork`/prompt. `GET` только этой сессии показал: модель `opencode-go/deepseek-v4.1-flash` с серверным `variant="default"`, локацию `D:\RAG-Agent`, отсутствие `parentID`/`fork`, ровно одно правило `deny */*`; `GET .../message` вернул 0 сообщений;
- в `finally` сессия удалена штатным `DELETE`; последующий `GET /api/session/{id}` вернул `SessionNotFoundError`; `D:\RAG-Agent` остался пустым и сохранён как постоянная выделенная локация. Prompt, генерация, вызовы моделей и инструментов не выполнялись;
- **ограничение:** конфигурация `permissions: deny */*` — это правило API-сессии, а не доказанная изоляция ОС (процесс/ФС/сеть/глобальный конфиг и общий сервис не песочница); live-провайдер в `answer_engine` не включён, loopback transport к действующему OpenCode не подключался, Linux-путь `/srv/opencode-agent` на Linux не проверялся.

## Штатная программная авторизация: @opencode/client (27.12.2026)

- `scripts/opencode_client_bridge/package.json` и `package-lock.json` закрепляют ровно `@opencode/client@2.6.7` (локальная установка `npm install --ignore-scripts --no-audit --no-fund` в этом каталоге; `node_modules/` добавлен в `.gitignore`, глобальных установок нет; транзитивно установлены `@opencode/schema@2.6.7`, `@opencode/protocol@2.6.7`, `effect@4.1.0`, `@standard-schema/spec@1.1.0`).
- `scripts/opencode_client_bridge/bridge.mjs` использует официальный клиент: `Service.discover()` (только уже работающий сервис, новый не запускается), проверяет loopback URL, получает авторизацию через `Service.headers(endpoint)` внутри Node и создаёт `OpenCode.make(...)`. Заголовки и credentials не передаются в Python и не выводятся; сырые ответы не выводятся; разрешены только операции `service_info`, `model_list`, `create_session`, `get_session`, `messages`, `delete_session`, `verify_absent` — без `prompt`/генерации. Ошибки сводятся к безопасному `_tag`.
- `scripts/opencode_v2_diagnose.py` — отдельная Python-команда (не публичный UI-маршрут, не подключена к `answer_engine`/UI). Проверяет путь локации (по умолчанию `D:\RAG-Agent` на Windows, `/srv/opencode-agent` на Linux), требует существующий пустой каталог без симлинка и не создаёт его; сверяет сервис V2 и каталог модели; создаёт максимум одну пустую сессию с `model=opencode-go/deepseek-v4.1-flash`, `location`, `permissions=[deny */*]`; проверяет фактические model/location/permissions, отсутствие parent/fork и 0 сообщений; в `finally` удаляет только собственный `session_id` и подтверждает отсутствие через `SessionNotFoundError`. При ошибке валидации/инспекции/сообщений сессия также удаляется; ошибка очистки отражается как `CleanupFailed`. Печатается только безопасная сводка.
- Живой запуск `python -B scripts/opencode_v2_diagnose.py` (27.12.2026): `ok=true`, `stage=complete`, сервис `2.6.7` V2, локация `D:\RAG-Agent` пуста, каталог моделей `32`, цель `chat`/`enabled=true`/`status=active`, сессия создана и проверена (model/location/deny-only/parent/fork/messages=0), очистка `session_delete_ok=true`, `session_absent=true`; `D:\RAG-Agent` остался пустым (`entries=0`). Prompt, генерация, вызовы моделей и инструментов не выполнялись; `.env`, глобальные политики и Docker не менялись.
- Ограничения: проверка подтверждает только создание/чтение/удаление пустой сессии и API-настройки, не изоляцию ОС; нужны локальные Node и установленный из lockfile `node_modules` (не коммитится); при недоступности Node/пакета команда возвращает безопасный `BridgeUnavailable` и не подменяется вызовом CLI; общий фоновый сервис и глобальный конфиг не изолируются.

## Тесты

`tests/test_opencode_v2_provider.py` (20 тестов, mock transport, без сети и секретов) проверяет:

- протокол `GenerationProvider` и точную последовательность/методы/URL/заголовки/тела запросов по схеме без scratch-маршрута;
- повторный вызов: каждая генерация получает новую сессию в настроенной локации и удаляет её;
- loopback-валидацию base URL, обязательность transport и `location_directory`, отсутствие сетевых импортов/логов/`print`;
- переносимую валидацию абсолютного пути Windows/Linux: принятие `D:\RAG-Agent`, `/srv/opencode-agent`, `/var/lib/opencode-agent`; отказ относительных путей, `..`, UNC, корней, системных/домашних/временных каталогов, `AppData`, проекта и его предков/потомков; отсутствие автосоздания и scratch-запросов;
- принятие серверного `model.variant="default"` и отказ других вариантов;
- fail-closed регрессии: отсутствие/`null` `model`, отсутствие/`null`/не-список/пустой `permissions`, лишние правила (allow перед deny, лишний deny, дубль), неверные `action`/`resource`/`effect` и лишний ключ правила — отказ до `prompt` с `DELETE` созданной сессии;
- сериализацию prompt, валидацию ролей и лимит длины;
- полный путь `chat_answer` через адаптер до проверенных цитат (`status=answered`, цитата `[S1]`, один поиск, без секретов), отказ модели и отказ при неверных цитатах;
- недоступность в UI: `get_configured_provider() is None`, `get_provider_info().available == False`, `/api/capabilities` → `available=false`;
- ошибки HTTP (санитизированы, без `message`/секретов), невалидный JSON, неверные результаты transport;
- нарушения контракта session/prompt/messages: parent/fork, чужая локация/модель/права, чужие сообщения и типы, tool-части, `finish=tool-calls`, ошибки модели, `idle=failed`, cursor.next, лишние/отсутствующие сообщения;
- таймауты transport и по дедлайну (вызов `interrupt` перед `delete`), ошибки очистки после успеха и после основной ошибки, валидацию `timeout` до любых запросов.

`tests/test_opencode_v2_http.py` (15 тестов, только временный локальный HTTP-сервер на `127.0.0.1`/`::1`, без внешней сети и реальных секретов; IPv6-подключение пропускается, если среда запрещает connect на `::1`) проверяет:

- конструктор loopback transport: только `http://127.0.0.1:<port>` / `http://[::1]:<port>`, явный порт, отказ от `localhost`, `https`, пути/query/credentials, неверных портов и лимитов;
- отказ до соединения для чужих origin, запрещённых методов/маршрутов/query/body (включая `GET /api/session`, `command`, `shell`, `/api/fs/*`, `/api/experimental/location/scratch`, неверный `order`, `%2F` в ID, `PUT`/`PATCH`, отсутствие/наличие лишнего тела);
- валидацию заголовков (запрет `Host`/`Content-Length`/`Connection`/`Transfer-Encoding`/`Proxy-*`/`Expect`, CR/LF, нестроковых, дублей, слишком длинных/много), отсутствие утечек значений заголовков и логов;
- игнорирование `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` (прямой `http.client`);
- лимит ответа (по `Content-Length` и чтению), прямой таймаут, возврат 3xx без преследования `Location`;
- программную инъекцию без флага/env/CLI: модуль не импортирует `os`/`subprocess`, адаптер не импортирует transport, `get_configured_provider()` → `None`;
- реальный HTTP-путь `chat_answer` → адаптер → `LoopbackHttpTransport` → временный сервер → структурная проверка русских цитат (`status=answered`, точная русская цитата `[S1]`, один поиск, без секретов) в выделенной локации без scratch;
- изоляцию двух последовательных запросов: две разные сессии в одной настроенной локации, разные контексты без утечки первого запроса/истории во второй, обе сессии удалены; scratch не вызывается;
- HTTP-ошибки 502 и невалидный JSON: безопасные сообщения без `message`/секретов, сессия удалена; ошибка очистки после успешной генерации; таймаут с `interrupt` и `delete`; отказ при 302-редиректе с удалением сессии; превышение размера ответа через адаптер;
- реальное IPv6-подключение к `http://[::1]:<port>` (если среда разрешает connect на `::1`; в текущей среде тест пропущен — проверка connect возвращает `PermissionError`, поэтому валидация origin `::1` и отказ чужого origin проверены отдельно, а live-проверка IPv6 остаётся ограничением среды).

`tests/test_opencode_v2_diagnose.py` (12 тестов, mock bridge runner, без реальных сервисов/сети/секретов) проверяет:

- успешный безопасный поток без `prompt` и без утечки секретов/сырых полей; CLI печатает только сводку;
- отказ при невалидном/непустом каталоге до вызова моста; недоступный сервис/неподдерживаемая версия; отсутствие/недоступность модели или несовпадение локации — без создания сессии;
- отказ создания или невалидный session ID — без удаления чужих/неподтверждённых сессий;
- ошибки валидации create/get (model, location, permissions, parent/fork, неверный session ID) и непустые сообщения — удаление только своей сессии без `prompt`/`get`/`messages` там, где положено;
- ошибки cleanup (`delete_session`, `verify_absent`) и сохранение основной ошибки при ошибке очистки;
- таймауты/исключения/невалидный JSON/слишком большой вывод/секреты в ошибках не попадают в сводку;
- `_default_bridge_runner` вызывает Node без shell и без auth-данных, `bridge.mjs` не содержит `prompt`/генерации/`console.log`.

Проверено 27.12.2026: `python -B -m unittest tests.test_opencode_v2_provider -v` — 20 тестов, OK; `python -B -m unittest tests.test_opencode_v2_http -v` — 15 тестов, OK (skipped=1: IPv6 connect в этой среде); `python -B -m unittest tests.test_opencode_v2_diagnose -v` — 12 тестов, OK; полная suite `python -B -m unittest discover -s tests` — 156 тестов, OK (2 skipped: live MCP и IPv6 connect); `node --check web/static/app.js` и `node --check scripts/opencode_client_bridge/bridge.mjs` — OK; `git diff --check` — без замечаний. README не менялся (остаётся инструкцией запуска).

## Блокеры и что потребуется после подтверждения

**Блокеры сейчас:**

1. **Нет официального подтверждения OpenCode Go для чата по юридическому RAG.** Адаптер не подключён к `get_configured_provider()`, live-генерация не активирована; UI честно сообщает недоступность. Без подтверждения Go и отдельного решения подключать нельзя.
2. **Доступность модели в выделенной локации:** на Windows `D:\RAG-Agent` каталог `/api/model` для этой локации подтвердил `opencode-go/deepseek-v4.1-flash` (`enabled`, `active`, `chat`), а сессия создалась с этой моделью; для Linux-примера `/srv/opencode-agent` и других новых каталогов это нужно повторить отдельно. Провайдер/учётные данные location-scoped, поэтому пустой каталог без настроенного провайдера может дать пустой каталог моделей; в проверенном `D:\RAG-Agent` провайдеры `openai`, `opencode`, `opencode-go` были доступны. Scratch-маршрут остаётся выключенным флагом `no_project` (см. проверку выше).
3. **Экспериментальные маршруты схемы.** `POST /api/experimental/location/scratch` не используется (и выключен флагом `no_project` в V2.6.7); `POST /api/experimental/session/{sessionID}/wait` помечен Experimental («may change without compatibility guarantees») и действует «in this server process». Поведение `wait`/`interrupt` на действующем сервере не проверялось, так как не было prompt/генерации.
4. **Глобальный конфиг/общий сервер и границы изоляции.** V2 по умолчанию использует общий фоновый сервер на пользователя ОС; глобальные `~/.config/opencode`, системные/managed/Console-политики, плагины, MCP и инструкции схемой не изолируются. Выделенный каталог вне проекта исключает проектный `.opencode`, но сессионный `deny */*` — это правило API-сессии, **не доказанная изоляция ОС** (процесс, ФС, сеть и глобальные хуки не песочница). Для строгой гарантии нужен выделенный чистый профиль/сервер (`opencode --standalone` или отдельный OS-пользователь) и аудит глобальной конфигурации.
5. **Роль system prompt.** Схема не позволяет передать свой system/assistant в новую сессию; используется сериализация в один user-text, а системный prompt встроенного агента остаётся. Нужно решить: принять это или после подтверждения завести отдельного project-less агента с нужным system prompt и режимом `steps`/permissions (изменение настроек — только после одобрения).
6. **Локальная авторизация API.** Штатный CLI V2.6.7 и программная диагностика через официальный `@opencode/client@2.6.7` (`scripts/opencode_client_bridge` + `scripts/opencode_v2_diagnose.py`) получили доступ без ручного чтения credentials: авторизация выполняется внутри клиента через `Service.discover()`/`Service.headers(endpoint)`, заголовки в Python не передаются. Отдельный loopback HTTP transport адаптера по-прежнему принимает заголовки от вызывающего кода, но автоматическая передача заголовков из официального клиента в него не реализована; для live-генерации это остаётся задачей после подтверждения.
7. **Постоянный каталог-локация.** Адаптер не использует scratch и ничего не удаляет/не создаёт: `D:\RAG-Agent` создан оператором, проверен как пустой и остался на диске; сессия удалена. Нужна политика владения/очистки выделенного каталога; в OpenAPI нет операции удаления такой локации.
8. **Границы live-проверки.** На действующем OpenCode V2.6.7 подтверждены каталог моделей для `D:\RAG-Agent`, создание сессии с единственным `deny */*`, GET своей сессии, пустой список сообщений, `DELETE` и отсутствие сессии после удаления — как через CLI, так и через официальный `@opencode/client@2.6.7` из `scripts/opencode_v2_diagnose.py`. Не проверялись: `prompt`, `wait`, `interrupt`, ответ модели, ошибки/таймауты реального сервера, а также подключение loopback transport к действующему сервису (транспорт адаптера к реальному сервису не подключался; для него автополучение заголовков из клиента не реализовано). В текущей среде также не проверен реальный connect на `::1` (ОС возвращает `PermissionError`); IPv6-origin поддержан и проверен валидацией/юнит-отказом, но не живым подключением.

**Что потребуется после официального подтверждения (отдельным этапом, с ревью):**

- письменное подтверждение Go/условий для юридического RAG и контроль лимитов/биллинга (проверка `usage` до/после генерации, без изменения настроек биллинга);
- loopback-only HTTP transport уже реализован (`scripts/opencode_v2_http.py`) и проверен на временном локальном сервере (`tests/test_opencode_v2_http.py`); после подтверждения нужны проверка его работы с действующим OpenCode (официальные заголовки локальной авторизации, версия API, отсутствие редиректов/прокси, лимиты, отсутствие логов/секретов) и программная инъекция только после отдельного одобрения;
- повторная проверка `GET /api/model` для выделенного каталога на целевом Linux-хосте (`/srv/opencode-agent` или `/var/lib/opencode-agent`) и доступности `opencode-go/deepseek-v4.1-flash` (без fallback на другую модель/проект); на Windows `D:\RAG-Agent` это уже подтверждено;
- проверка на действующем сервере после подтверждения: `prompt`/`wait`/`interrupt` и ответ модели со ссылками/отказом; `POST /api/session`/`GET`/`DELETE` уже проверены на пустой сессии, но не на генерации; убедиться, что в контексте нет проектных инструкций и MCP и сервер не запускает `ragflow-ksp`;
- решение по system prompt/агенту и по глобальной конфигурации/выделенному чистому профилю или серверу (и понимание, что `deny */*` не является песочницей ОС);
- после этого — аккуратное подключение в `get_configured_provider()` (без обходного переключателя) и live-проверка Q01 (ответ с проверенными цитатами) и Q10 (отказ), затем обновление `docs/UI.md`, `docs/PLAN.md`, `docs/ARCHITECTURE.md`.
