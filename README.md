# RAG-стенд КСП Кировской области на Linux

Инструкция для чистого Ubuntu/Debian-сервера: RAGFlow v1.1.0 в Docker Compose (CPU, только `127.0.0.1`), индексация стандарта КСП и локальный UI. Подробности — [docs/DEPLOY.md](docs/DEPLOY.md), [docs/UI.md](docs/UI.md).

## Хост, клон, bootstrap и PDF

Нужны Ubuntu/Debian x86_64, 4 CPU, 16 ГБ RAM, 50 ГБ диска, Docker ≥ 24.0.0, Docker Compose ≥ v2.26.1, Git, Python 3.10+.

```bash
ssh user@your-linux-host
docker --version && docker compose version && python3 --version && git --version
nproc && free -h && df -h / /var/lib/docker
sysctl vm.max_map_count                 # должно быть >= 262144
sudo sysctl -w vm.max_map_count=262144  # если меньше; затем закрепить:
echo 'vm.max_map_count=262144' | sudo tee /etc/sysctl.d/99-ragflow.conf && sudo sysctl --system
git clone <REPOSITORY_URL> ragflow-practice && cd ragflow-practice
python3 deploy/bootstrap.py prepare    # официальный архив v1.1.0, SHA-256, только docker/ и локальные секреты в .deploy/
# если официальный PDF недоступен (код 2) — проверенная ручная копия:
python3 deploy/bootstrap.py fetch-pdf --manual-file /path/to/Standart_provedeniya_kontrolnogo_meropriyatiya.pdf
python3 deploy/bootstrap.py check-config
python3 deploy/bootstrap.py up
curl -fsS http://127.0.0.1/api/v1/system/healthz
curl -fsS http://127.0.0.1:9381/healthz
```

## SSH, `/admin`, пользователь, модели и ключи

```bash
ssh -N -L 18080:127.0.0.1:80 -L 19380:127.0.0.1:9380 -L 19381:127.0.0.1:9381 user@your-linux-host
```

1. `http://127.0.0.1:18080/admin`: вход `admin@ragflow.io`, пароль `ADMIN_DEFAULT_PASSWORD` из `.deploy/ragflow/docker/.env` (не выводите в логи). Создайте пользователя `Normal` (**Users → New user**) и войдите им в `http://127.0.0.1:18080/`.
2. **User settings → Model providers**: Qwen3 Embedding — `OpenAI-API-Compatible`, `https://opencode.ai/inference/go/openai/v1`, модель `qwen3-embedding-8b` (Embedding); Jev — `SystemOne`, `https://opencode.ai/inference/go/systemone/v1`, модель `jev-1.16` (Decision, не LLM). В **Set default models** выберите их, LLM оставьте пустым.
3. Аватар → **API**: создайте локальный RAGFlow API key. В корне клона:

```bash
cp .env.example .env && chmod 600 .env
# RAGFLOW_BASE_URL=http://127.0.0.1:18080   (на самом сервере: http://127.0.0.1)
# RAGFLOW_API_KEY=<ключ RAGFlow>
# OPENCODE_API_KEY=<ключ OpenCode Go>
```

## Dataset, индексация, UI, повторный запуск и остановка

```bash
python3 scripts/check_models.py
python3 scripts/create_dataset.py
python3 scripts/upload_document.py
python3 scripts/parse_document.py --timeout 900 --poll-interval 5
python3 scripts/retrieval_test.py --top-k 10
python3 web/ksp_ui_server.py            # UI: http://127.0.0.1:8765/ (SSH: ssh -N -L 8765:127.0.0.1:8765 user@host)
# после перезагрузки сервера:
python3 deploy/bootstrap.py up && python3 web/ksp_ui_server.py
python3 deploy/bootstrap.py status
python3 deploy/bootstrap.py doctor
python3 deploy/bootstrap.py down        # без -v: тома и данные сохраняются
```

Режимы UI и ограничения — [docs/UI.md](docs/UI.md); диагностика и SSH-доступ — [docs/DEPLOY.md](docs/DEPLOY.md).

<details>
<summary>AGENTS: проверки</summary>

```bash
python3 -B -m unittest discover -s tests -v
python3 -B -m unittest tests.test_answer_engine -v
```

Пути: `deploy/`, `scripts/`, `mcp/`, `web/` — код; `tests/` — тесты; `docs/` — документация.
</details>
