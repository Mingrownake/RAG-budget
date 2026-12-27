# Подготовительный адаптер OpenCode V2 для этапа Б (не подключён)

**Статус на 27.12.2026:** официальное подтверждение chat-сценария OpenCode Go для юридического RAG не получено, поэтому live-генерация по-прежнему не подключена: `scripts/answer_engine.py` возвращает `get_configured_provider() -> None`, `GET /api/capabilities` сообщает `available=false`, `POST /api/chat` отвечает `503 generation_unavailable`, UI показывает «Генерация недоступна».

В рамках безопасной подготовки добавлен отдельный компактный адаптер `scripts/opencode_v2_provider.py` с классом `OpenCodeV2GenerationProvider` (реализует `GenerationProvider`, метод `generate(messages, *, timeout)`), проверяемый автономно на mock transport и в интеграционных тестах с настоящим stdlib loopback HTTP transport (`scripts/opencode_v2_http.py`) против временного локального HTTP-сервера. Реальных вызовов к действующему OpenCode или OpenCode Go, чтения ключей, создания реальных сессий, изменения настроек/биллинга и обходных переключателей нет; транспорт передаётся только программной инъекцией, генератор не активирован.

## Доказательства официальной схемы V2

Источник: <https://opencode.ai/docs/openapi.json> (получено 27.12.2026; `info.title = "opencode HttpApi"`, `info.version = "0.0.1"`, описание — «Experimental HttpApi surface for selected instance routes.», 174 пути / 214 операций / 628 схем; HTML-справочник — <https://opencode.ai/docs/build/api>). Дополнительно сверены <https://opencode.ai/docs/permissions/>, <https://opencode.ai/docs/agents/>, <https://opencode.ai/docs/models/>, <https://opencode.ai/docs/providers/>, <https://opencode.ai/docs/build/client/> и <https://opencode.ai/docs/cli/>.

Использованные операции и их контракты (без домыслов):

| Операция | Запрос по схеме | Ответ по схеме | Ключевые слова схемы/документации |
| --- | --- | --- | --- |
| `POST /api/experimental/location/scratch` | без тела | `200` → `Location.PublicRef` `{directory: string}` | «Create a persistent working directory for a session without a project.» Помечена как Experimental |
| `POST /api/session` | `{model: Model.Ref {id, providerID, variant?}, location: {directory}, permissions: Permission.Ruleset}`; `additionalProperties: false` | `200` → `{data: Session.Info}` | `permissions`: «Applied on top of the agent's rules.» `location` по умолчанию — рабочий каталог сервера; `parentID` создаёт дочернюю сессию; `id` переиспользует существующую сессию |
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

Один вызов `generate(messages, timeout)` — одна разовая сессия:

1. `POST /api/experimental/location/scratch` (один раз на экземпляр провайдера, кэшируется под lock) — каталог без проекта; возвращается `Location.PublicRef.directory`.
2. `POST /api/session` с ровно тремя полями:
   - `model: {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"}` (константы модуля, переопределить нельзя);
   - `location: {"directory": <scratch>}`;
   - `permissions: [{"action": "*", "resource": "*", "effect": "deny"}]`.
   `id`, `parentID`, `title`, `agent`, `metadata` не передаются: сервер сам создаёт новую сессию без родителя и без истории других пользователей.
3. `POST /api/session/{id}/prompt` с телом `{"text": <prompt>}` (без `files`, `agents`, `skills`). Возврат означает только постановку в очередь.
4. `POST /api/experimental/session/{id}/wait` — ожидание остановки агента; общий дедлайн `timeout` (по умолчанию 30 с, как `GENERATION_TIMEOUT_SECONDS`) ограничивает каждый запрос и проверяется после возврата transport.
5. `GET /api/session/{id}/message?order=asc` — чтение сообщений только что созданной сессии (другие сессии не читаются и не перечисляются).
6. В `finally` — `POST /api/session/{id}/interrupt` (только при таймауте, best-effort) и `DELETE /api/session/{id}` (всегда, best-effort; если генерация уже завершилась успешно, а удаление не удалось — возвращается безопасная ошибка очистки; если уже есть основная ошибка, она не подменяется).

Transport передаётся в конструктор как `transport(method, url, headers, body, timeout) -> (status, raw_bytes)`; сам адаптер транспорт не создаёт. В `scripts/opencode_v2_provider.py` по-прежнему нет сетевых импортов (`urllib.request`, `http.client`, `socket`, `requests`, `httpx`), нет `print`, логирования и записи файлов. Base URL по умолчанию `http://127.0.0.1:4096`, допускается только loopback IP без path/query/credentials (проверка `normalize_loopback_base_url`).

Для реального HTTP добавлен отдельный stdlib-модуль `scripts/opencode_v2_http.py` с классом `LoopbackHttpTransport`, подключаемый только программной инъекцией в `OpenCodeV2GenerationProvider`:

- строго фиксированный origin `http://127.0.0.1:<port>` или `http://[::1]:<port>` с явным портом (только `http`, без path/query/credentials; `localhost`, `0.0.0.0`, `::`, другие loopback-адреса и URL с другим origin отклоняются до соединения);
- allowlist методов, маршрутов, query и тела ровно под вызовы адаптера (`POST /api/experimental/location/scratch`, `POST /api/session`, `POST /api/session/{id}/prompt`, `POST /api/experimental/session/{id}/wait`, `GET /api/session/{id}/message?order=asc`, `POST /api/session/{id}/interrupt`, `DELETE /api/session/{id}`); тела разрешены только для `session`/`prompt` и ограничены 256 КБ; query только `order=asc` у сообщений;
- заголовки проверяются (имя/значение, без CR/LF и управляющих символов, не более 32 заголовков), запрещены `Host`, `Content-Length`, `Connection`, `Transfer-Encoding`, `Upgrade`, `Proxy-*`, `Expect`, `TE`, `Trailer`, `Keep-Alive`; заголовки и их значения никогда не пишутся в ошибки и логи;
- без redirect: 3xx не преследуется и возвращается адаптеру как статус (адаптер отвергает его как HTTP-ошибку), заголовок `Location` никуда не выводится; без proxy и переменных окружения (`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` игнорируются, используется прямой `http.client`);
- лимит ответа 1 МиБ (проверяется по `Content-Length` и при чтении), общий дедлайн запроса (сокетный таймаут + проверка после `getresponse` и при каждом чтении), корректная обработка JSON и `204 No Content` без тела, безопасные фиксированные ошибки (`LoopbackTransportError`, таймаут остаётся `TimeoutError` для adapter cleanup);
- включающего флага, переменных окружения, CLI или автоподключения нет: `get_configured_provider()` остаётся `None`, UI по-прежнему сообщает недоступность.

Дополнительные заголовки (например, для локальной авторизации) можно передать вызывающим кодом; `Accept: application/json` и `Content-Type: application/json` для JSON-тела выставляются адаптером; заголовки никуда не пишутся.

## Изоляция и проверки ответов

- **Без истории других пользователей:** новая сессия без `id`/`parentID`, без `fork`; адаптер отвергает ответ сессии с `parentID` или `fork`, а также сессию не в scratch-локации. Сообщения читаются только по ID созданной сессии; при наличии `cursor.next` ответ отвергается.
- **Только заданная модель:** модель фиксирована в запросе; `Session.Info.model` (если присутствует) и `model` каждого assistant-сообщения должны совпадать с `opencode-go/deepseek-v4.1-flash` без варианта; сообщение `model-switched` на другую модель отвергается.
- **Без инструментов и записи:** сессионные `permissions` — единственное правило `deny */*` (применяется поверх правил агента); если сервер вернул `Session.Info.permissions`, последним правилом обязан быть этот `deny`. В prompt не передаются `files`, `agents`, `skills`; в сессии допускаются только сообщения `user` (ровно одно, с точным текстом нашего prompt), `assistant` (ровно одно), `idle`, `agent-switched`, `model-switched`. Любые `shell`, `skill`, `system`, `synthetic`, `location-switched`, `compaction` или непустые вложения отвергаются. В assistant-сообщении допускаются только части `text` и `reasoning`; часть `tool`, `finish = "tool-calls"`, `finish = "length" | "content-filter" | "error"`, `error` и пустой текст приводят к ошибке.
- **Без утечек секретов и логов:** исключения transport заменяются фиксированными сообщениями; из HTTP-ошибок берутся только статус и безопасный `_tag`, текст `message` и тело не выводятся; `Session.StructuredError` даёт только `type` и `status`, без `message`/`response`; логирование отсутствует.
- **Таймауты и ошибки:** истёкший дедлайн, `TimeoutError` transport или превышение времени после возврата transport дают `GenerationProviderError("OpenCode V2 request timed out")`; при этом сессия прерывается и удаляется. Невалидный JSON, неожиданные коды/типы, ошибки схемы, чужие сообщения/модель и ошибки очистки дают безопасный `GenerationProviderError`, который `answer_engine.chat_answer` и UI обрабатывают как `generation_format`/`generation_provider` (502) без утечек.

## Важное ограничение: prompt и системная роль

Схема `POST /api/session/{sessionID}/prompt` принимает только пользовательский `text` (плюс вложения/скиллы/агенты, которые адаптер не использует); передать отдельные роли `system`/`assistant` или свой системный prompt в `session.create` схема не позволяет (только `agent` из настроенных агентов). Поэтому адаптер детерминированно сериализует `messages` от `build_generation_messages()` (системный prompt + ограниченная история + текущий вопрос с уже отобранными фрагментами) в один пользовательский текст с явными метками. Встроенный системный prompt агента OpenCode и глобальные инструкции при этом остаются на стороне сервера. Это функциональное ограничение (не обход изоляции) и один из пунктов проверки после подтверждения.

## Тесты

`tests/test_opencode_v2_provider.py` (18 тестов, mock transport, без сети и секретов) проверяет:

- протокол `GenerationProvider` и точную последовательность/методы/URL/заголовки/тела запросов по схеме;
- повторный вызов: scratch переиспользуется, но каждая генерация получает новую сессию и удаляет её;
- loopback-валидацию base URL, обязательность transport, отсутствие сетевых импортов/логов/`print`;
- сериализацию prompt, валидацию ролей и лимит длины;
- полный путь `chat_answer` через адаптер до проверенных цитат (`status=answered`, цитата `[S1]`, один поиск, без секретов), отказ модели и отказ при неверных цитатах;
- недоступность в UI: `get_configured_provider() is None`, `get_provider_info().available == False`, `/api/capabilities` → `available=false`;
- ошибки HTTP (санитизированы, без `message`/секретов), невалидный JSON, неверные результаты transport;
- нарушения контракта scratch/session/prompt/messages: parent/fork, чужая локация/модель/права, чужие сообщения и типы, tool-части, `finish=tool-calls`, ошибки модели, `idle=failed`, cursor.next, лишние/отсутствующие сообщения;
- таймауты transport и по дедлайну (вызов `interrupt` перед `delete`), ошибки очистки после успеха и после основной ошибки, валидацию `timeout` до любых запросов.

`tests/test_opencode_v2_http.py` (15 тестов, только временный локальный HTTP-сервер на `127.0.0.1`/`::1`, без внешней сети и реальных секретов; IPv6-подключение пропускается, если среда запрещает connect на `::1`) проверяет:

- конструктор loopback transport: только `http://127.0.0.1:<port>` / `http://[::1]:<port>`, явный порт, отказ от `localhost`, `https`, пути/query/credentials, неверных портов и лимитов;
- отказ до соединения для чужих origin, запрещённых методов/маршрутов/query/body (включая `GET /api/session`, `command`, `shell`, `/api/fs/*`, неверный `order`, `%2F` в ID, `PUT`/`PATCH`, отсутствие/наличие лишнего тела);
- валидацию заголовков (запрет `Host`/`Content-Length`/`Connection`/`Transfer-Encoding`/`Proxy-*`/`Expect`, CR/LF, нестроковых, дублей, слишком длинных/много), отсутствие утечек значений заголовков и логов;
- игнорирование `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` (прямой `http.client`);
- лимит ответа (по `Content-Length` и чтению), прямой таймаут, возврат 3xx без преследования `Location`;
- программную инъекцию без флага/env/CLI: модуль не импортирует `os`/`subprocess`, адаптер не импортирует transport, `get_configured_provider()` → `None`;
- реальный HTTP-путь `chat_answer` → адаптер → `LoopbackHttpTransport` → временный сервер → структурная проверка русских цитат (`status=answered`, точная русская цитата `[S1]`, один поиск, без секретов);
- изоляцию двух последовательных запросов: один scratch, две разные сессии, разные контексты без утечки первого запроса/истории во второй, обе сессии удалены;
- HTTP-ошибки 502 и невалидный JSON: безопасные сообщения без `message`/секретов, сессия удалена; ошибка очистки после успешной генерации; таймаут с `interrupt` и `delete`; отказ при 302-редиректе с удалением сессии; превышение размера ответа через адаптер;
- реальное IPv6-подключение к `http://[::1]:<port>` (если среда разрешает connect на `::1`; в текущей среде тест пропущен — проверка connect возвращает `PermissionError`, поэтому валидация origin `::1` и отказ чужого origin проверены отдельно, а live-проверка IPv6 остаётся ограничением среды).

Проверено 27.12.2026: `python -B -m unittest tests.test_opencode_v2_provider -v` — 18 тестов, OK; `python -B -m unittest tests.test_opencode_v2_http -v` — 15 тестов, OK (skipped=1: IPv6 connect в этой среде); полная suite `python -B -m unittest discover -s tests` — 142 теста, OK (2 skipped: live MCP и IPv6 connect); `git diff --check` — без замечаний. README не менялся (остаётся инструкцией запуска).

## Блокеры и что потребуется после подтверждения

**Блокеры сейчас:**

1. **Нет официального подтверждения OpenCode Go для чата по юридическому RAG.** Адаптер не подключён к `get_configured_provider()`, live-вызовы и создание сессий не выполнялись; UI честно сообщает недоступность. Без подтверждения Go и отдельного решения подключать нельзя.
2. **Доступность модели `opencode-go/deepseek-v4.1-flash` в project-less scratch-локации не подтверждена.** Документация Models/Providers говорит, что каталог, credentials и configuration привязаны к локации, а провайдер должен быть доступен в текущем проекте; в `.opencode/opencode.jsonc` проекта есть политики только для `openai` и `opencode-go`, MCP `ragflow-ksp` и default-агент. Scratch-сессия не должна наследовать проектный конфиг, но тогда провайдер Go должен быть настроен глобально/для scratch-локации; это не проверялось (реальные вызовы запрещены). Без этого live-запуск получит `Model unavailable`/`UnsupportedModelError`.
3. **Экспериментальные маршруты схемы.** `POST /api/experimental/location/scratch` и `POST /api/experimental/session/{sessionID}/wait` помечены Experimental («may change without compatibility guarantees»), а `wait` действует «in this server process». Нужна проверка на конкретной версии OpenCode V2 и понимание поведения при рестарте сервера.
4. **Глобальный конфиг/общий сервер.** V2 по умолчанию использует общий фоновый сервер на пользователя ОС; глобальные `~/.config/opencode`, плагины, MCP и инструкции схемой не изолируются. Сессионный `deny */*` и проверки ответа защищают от вызова инструментов, но для строгой гарантии «без доступа к проекту/данным» нужен выделенный чистый профиль/сервер (`opencode --standalone` или отдельный OS-пользователь) либо отдельное подтверждение, что глобальная конфигурация безопасна.
5. **Роль system prompt.** Схема не позволяет передать свой system/assistant в новую сессию; используется сериализация в один user-text, а системный prompt встроенного агента остаётся. Нужно решить: принять это или после подтверждения завести отдельного project-less агента с нужным system prompt и режимом `steps`/permissions (изменение настроек — только после одобрения).
6. **Локальная авторизация API.** Схема предусматривает `401 UnauthorizedError`, но не описывает получение заголовков локального сервиса; SDK-документация упоминает `Service.headers(endpoint)`. Адаптер и loopback transport принимают заголовки от вызывающего кода программно, но реальный источник токена/заголовков не настроен и не проверялся.
7. **Scratch-каталог персистентный.** В OpenAPI нет операции удаления scratch-локации; адаптер кэширует один каталог на экземпляр и удаляет только сессию. Нужна политика очистки/принятия этого каталога.
8. **Реальный OpenCode V2 не проверялся.** Loopback HTTP transport проверен только на временном локальном HTTP-сервере (реальные JSON/204/ошибки/таймауты/редиректы/изоляция), но не на действующем OpenCode: не подтверждены фактическая версия API, поведение экспериментальных маршрутов, заголовки локальной авторизации и отсутствие редиректов/прокси на реальном сервере. Live-успех не имитируется. В текущей среде также не проверен реальный connect на `::1` (ОС возвращает `PermissionError`); IPv6-origin поддержан и проверен валидацией/юнит-отказом, но не живым подключением.

**Что потребуется после официального подтверждения (отдельным этапом, с ревью):**

- письменное подтверждение Go/условий для юридического RAG и контроль лимитов/биллинга (проверка `usage` до/после генерации, без изменения настроек биллинга);
- loopback-only HTTP transport уже реализован (`scripts/opencode_v2_http.py`) и проверен на временном локальном сервере (`tests/test_opencode_v2_http.py`); после подтверждения нужны проверка его работы с действующим OpenCode (официальные заголовки локальной авторизации, версия API, отсутствие редиректов/прокси, лимиты, отсутствие логов/секретов) и программная инъекция только после отдельного одобрения;
- проверка `GET /api/model` для scratch-локации и доступности `opencode-go/deepseek-v4.1-flash` (без fallback на другую модель/проект);
- проверка на тестовом сервере: `POST /api/session` возвращает нашу модель/локацию/permissions; `DELETE` реально удаляет сессию; `wait`/`interrupt` работают; в контексте нет проектных инструкций и MCP; сервер не запускает `ragflow-ksp`;
- решение по system prompt/агенту и по глобальной конфигурации/выделенному серверу;
- после этого — аккуратное подключение в `get_configured_provider()` (без обходного переключателя) и live-проверка Q01 (ответ с проверенными цитатами) и Q10 (отказ), затем обновление `docs/UI.md`, `docs/PLAN.md`, `docs/ARCHITECTURE.md`.
