# RAG-стенд КСП Кировской области

В репозитории два независимых контура: текущий Windows-стенд (ежедневный запуск ниже) и чистый Ubuntu/Debian-сервер (bootstrap и SSH-туннель — в отдельных разделах; не смешивайте команды и порты стендов). Статус и следующие шаги — [docs/HANDOFF.md](docs/HANDOFF.md), подробности — [docs/DEPLOY.md](docs/DEPLOY.md), [docs/UI.md](docs/UI.md).

## Текущий Windows-стенд: ежедневный запуск, проверка и остановка (PowerShell)

Нужен запущенный Docker Desktop. Команды RAGFlow выполняются в `D:\RAGFlow`, команды UI — в `D:\RAG`; повторная индексация не нужна.

1. Запуск RAGFlow (без `-v`, данные и тома сохраняются):

```powershell
Set-Location D:\RAGFlow
docker compose -p ragflow-practice -f docker-compose.yml up -d
docker compose -p ragflow-practice -f docker-compose.yml ps
```

2. Проверка RAGFlow (ожидается `status = ok`):

```powershell
Invoke-RestMethod http://127.0.0.1/api/v1/system/healthz
```

3. Запуск UI в отдельном окне PowerShell (остановка — `Ctrl+C` в этом окне):

```powershell
Set-Location D:\RAG
python web\ksp_ui_server.py
```

4. Откройте в браузере: RAGFlow — `http://127.0.0.1/`, Admin — `http://127.0.0.1/admin`, локальный UI — `http://127.0.0.1:8765/`. В UI доступны «Поиск» и «Выдержки»; «Генерация» (чат) пока недоступна: `GET http://127.0.0.1:8765/api/capabilities` возвращает `generation.available=false` (chat OpenCode Go для юридического RAG официально не подтверждён).

5. Если порт `8765` уже занят (например, UI остался фоновым процессом без окна):

```powershell
Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object LocalAddress,LocalPort,OwningProcess
$uiPid = (Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object -First 1).OwningProcess
Get-CimInstance Win32_Process -Filter "ProcessId=$uiPid" | Select-Object ProcessId,Name,CommandLine
```

Убедитесь, что в `CommandLine` действительно `web\ksp_ui_server.py` (или `web/ksp_ui_server.py`), а процесс — Python этого проекта. Только если это подтверждено и окно терминала отсутствует, остановите именно его: `Stop-Process -Id $uiPid`. Если порт занят другим процессом или командная строка не совпадает — не останавливайте его; запустите UI на другом порту: `python web\ksp_ui_server.py --port 8766` и откройте `http://127.0.0.1:8766/`.

6. Остановка RAGFlow (без `-v`):

```powershell
Set-Location D:\RAGFlow
docker compose -p ragflow-practice -f docker-compose.yml stop
```

Остановка UI — `Ctrl+C` в его окне либо `Stop-Process` только после проверки выше. После остановки/повторного запуска индексацию не повторяйте.

## Linux-сервер (Ubuntu/Debian): хост, клон, bootstrap и запуск

Только для отдельного Linux-стенда; с текущим Windows-стендом команды и порты не смешивать.

Нужны Ubuntu/Debian x86_64, 4 CPU, 16 ГБ RAM, 50 ГБ диска, Docker ≥ 24.0.0, Docker Compose ≥ v2.26.1, Git, Python 3.10+.

Штатные команды на сервере:

```bash
ssh user@your-linux-host
docker --version && docker compose version && python3 --version && git --version
nproc && free -h && df -h / /var/lib/docker
sysctl vm.max_map_count                 # проверка; нужно >= 262144
git clone <REPOSITORY_URL> ragflow-practice && cd ragflow-practice
python3 deploy/bootstrap.py prepare
python3 deploy/bootstrap.py check-config
python3 deploy/bootstrap.py up
curl -fsS http://127.0.0.1/api/v1/system/healthz
curl -fsS http://127.0.0.1/api/v1/admin/ping
```

Если `sysctl vm.max_map_count` меньше 262144 (только в этом случае):

```bash
sudo sysctl -w vm.max_map_count=262144
echo 'vm.max_map_count=262144' | sudo tee /etc/sysctl.d/99-ragflow.conf && sudo sysctl --system
```

Если `prepare` вернул код `2` (официальный PDF недоступен), установите проверенную ручную копию и повторите `check-config` и `up`:

```bash
python3 deploy/bootstrap.py fetch-pdf --manual-file /path/to/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf
```

## Linux-сервер: SSH-туннель с компьютера пользователя

Только для Linux-стенда: на Windows-стенде RAGFlow и UI открываются напрямую на `127.0.0.1`. Отдельный терминал на компьютере пользователя; один туннель для браузера (порты `18080` и `8765`). Серверные команды и `.env` остаются на сервере.

```bash
ssh -N -L 18080:127.0.0.1:80 -L 8765:127.0.0.1:8765 user@your-linux-host
```

Браузер: `http://127.0.0.1:18080/admin`, `http://127.0.0.1:18080/` и UI `http://127.0.0.1:8765/`.

## Linux-сервер: `/admin`, пользователь, модели и ключи

1. В браузере через туннель откройте `http://127.0.0.1:18080/admin`, войдите как `admin@ragflow.io` с паролем `ADMIN_DEFAULT_PASSWORD` из `.deploy/ragflow/docker/.env` (не выводите в логи). Создайте пользователя `Normal` (**Users → New user**) и войдите им в `http://127.0.0.1:18080/`.
2. **User settings → Model providers**:
   - Qwen3 Embedding: провайдер `OpenAI-API-Compatible`, Base URL `https://opencode.ai/inference/go/openai/v1`, модель `qwen3-embedding-8b` (Embedding), API Key: ключ OpenCode Go (`OPENCODE_API_KEY`).
   - Jev: провайдер `SystemOne`, Base URL `https://opencode.ai/inference/go/systemone/v1`, модель `jev-1.16` (Decision, не LLM), API Key: тот же ключ OpenCode Go (`OPENCODE_API_KEY`).
   - **Set default models**: выберите Embedding `qwen3-embedding-8b` и Decision `jev-1.16`, LLM оставьте пустым.
3. Аватар → **API**: создайте локальный RAGFlow API key. На сервере в корне клона создайте `.env`, только если его ещё нет, и заполните редактором (не перезаписывайте существующий):

```bash
[ -f .env ] || cp .env.example .env
chmod 600 .env
# откройте редактором, например: nano .env
```

Значения в `.env` на сервере (скрипты работают на сервере, поэтому только loopback):

```dotenv
RAGFLOW_BASE_URL=http://127.0.0.1
RAGFLOW_API_KEY=<ключ RAGFlow>
OPENCODE_API_KEY=<ключ OpenCode Go>
```

## Linux-сервер: Dataset, индексация и UI

```bash
python3 scripts/check_models.py
python3 scripts/create_dataset.py
python3 scripts/upload_document.py
python3 scripts/parse_document.py --timeout 900 --poll-interval 5
python3 scripts/retrieval_test.py --top-k 10
python3 web/ksp_ui_server.py            # UI: http://127.0.0.1:8765/ через SSH-туннель
```

Режимы UI и ограничения — [docs/UI.md](docs/UI.md); диагностика — [docs/DEPLOY.md](docs/DEPLOY.md).

## Linux-сервер: повторный запуск

После перезагрузки сервера:

```bash
cd ragflow-practice
python3 deploy/bootstrap.py up
python3 web/ksp_ui_server.py
```

## Linux-сервер: остановка

```bash
# UI: Ctrl+C в терминале, где запущен web/ksp_ui_server.py
python3 deploy/bootstrap.py down        # без -v: тома и данные сохраняются
```

<details>
<summary>Проверка установки</summary>

```bash
python3 -B -m unittest discover -s tests -v
python3 -B -m unittest tests.test_answer_engine -v
```

Пути: `deploy/`, `scripts/`, `mcp/`, `web/` — код; `tests/` — тесты; `docs/` — документация.
</details>
