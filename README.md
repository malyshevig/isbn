# ISBN Book Lookup Service

Сервис поиска информации о книге по ISBN.

## Как это работает

1. Запрос приходит на `GET /api/v1/books/{isbn}` (ISBN-10 или ISBN-13, с дефисами или без).
2. ISBN валидируется и нормализуется до ISBN-13 (`isbnlib`).
3. Поиск выполняется через **isbnlib**: сначала OpenLibrary, затем Google Books
   (Google Books часто лимитит запросы, поэтому OpenLibrary идёт первым).
4. Если isbnlib ничего не нашёл — запускается **LLM-агент** (любой OpenAI-совместимый API)
   с инструментом **web search** на базе DuckDuckGo: модель ищет книгу в интернете
   и возвращает структурированные метаданные в JSON.
5. Результат кэшируется в памяти (TTL, по умолчанию 24 часа).

```
GET /api/v1/books/{isbn}
        │
        ▼
  isbnlib.meta(isbn) ──found──► ответ (source: "isbnlib")
        │ not found
        ▼
  LLM-агент + DuckDuckGo search ──found──► ответ (source: "llm")
        │ not found / error
        ▼
     404 / 502
```

## Устойчивость (retry / backoff / circuit breaker)

Вызовы isbnlib и LLM оборачиваны в две защиты (`app/resilience.py`):

- **Retry с экспоненциальным backoff и jitter** — транзиентные сбои (таймауты,
  лимиты, обрывы соединения) повторяются до `RETRY_MAX_ATTEMPTS` раз с растущими
  задержками (`RETRY_BASE_DELAY * multiplier^n`, не более `RETRY_MAX_DELAY`).
- **Circuit breaker** (отдельный на isbnlib и на LLM) — после
  `CB_FAILURE_THRESHOLD` подряд неудач вызовы к сервису прекращаются и быстро
  отклоняются (`CircuitOpenError`), чтобы не добивать падающий апстрим. Через
  `CB_RECOVERY_TIMEOUT` цепь переходит в HALF_OPEN и пробует несколько запросов;
  при `CB_SUCCESS_THRESHOLD` успехах снова замыкается, при неудаче — размыкается.

Поведение при разомкнутой цепи:

- **isbnlib** — возвращает `None`, и запрос уходит на LLM-фолбэк.
- **LLM** — отдаёт `503 Service Unavailable` (это последний резерв).

Состояние breaker'ов живёт всё время работы процесса, поэтому повторные запросы
не платят полную стоимость ретраев, пока сервис недоступен.

## Быстрый старт

```bash
cp .env.example .env   # укажите LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
uv sync                # или: pip install -e .
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Swagger UI: http://localhost:8000/docs

## API

### `GET /api/v1/books/{isbn}`

Пример ответа:

```json
{
  "isbn": "9780201616224",
  "title": "The Pragmatic Programmer",
  "authors": ["Andrew Hunt", "David Thomas"],
  "publisher": "Addison-Wesley",
  "year": 1999,
  "description": null,
  "cover_url": null,
  "language": "en",
  "source": "isbnlib"
}
```

Коды ошибок:

| Код | Когда |
|-----|-------|
| 400 | ISBN невалиден |
| 404 | Книга не найдена ни isbnlib, ни LLM |
| 502 | isbnlib и LLM недоступны (сеть/провайдер) |

### `GET /health`

Проверка живости: `{"status": "ok"}`.

## Конфигурация (переменные окружения / `.env`)

| Переменная | По умолчанию | Описание |
|------------|--------------|----------|
| `LLM_BASE_URL` | `https://api.openai.com/v1` | Любой OpenAI-совместимый API (OpenRouter, vLLM, LM Studio…). В некоторых регионах `api.openai.com` недоступен — укажите другой endpoint |
| `LLM_API_KEY` | — | Ключ API |
| `LLM_MODEL` | `gpt-4o-mini` | Модель |
| `LLM_TIMEOUT` | `90` | Таймаут запроса к LLM, сек |
| `LLM_MAX_ITERATIONS` | `5` | Максимум шагов агента (поиск → ответ) |
| `SEARCH_MAX_RESULTS` | `5` | Результатов на один запрос к DuckDuckGo |
| `ISBNLIB_TIMEOUT` | `10` | Таймаут isbnlib, сек |
| `RETRY_MAX_ATTEMPTS` | `3` | Всего попыток на вызов isbnlib/LLM (1 + ретраи) |
| `RETRY_BASE_DELAY` | `0.5` | Задержка перед первым ретраем, сек |
| `RETRY_MAX_DELAY` | `8.0` | Максимум задержки одного бэкоффа, сек |
| `CB_FAILURE_THRESHOLD` | `5` | Подряд неудач до размыкания circuit breaker |
| `CB_RECOVERY_TIMEOUT` | `30.0` | Секунд до probing разомкнутой цепи |
| `CB_SUCCESS_THRESHOLD` | `2` | Успешных probe-запросов чтобы снова замкнуть цепь |
| `CACHE_TTL_SECONDS` | `86400` | Время жизни кэша |
| `CACHE_MAX_SIZE` | `1024` | Максимум записей в кэше |
| `LANGFUSE_HOST` | `http://chuk:3000` | Хост Langfuse (LLM-observability) |
| `LANGFUSE_PUBLIC_KEY` | — | Публичный ключ проекта Langfuse |
| `LANGFUSE_SECRET_KEY` | — | Секретный ключ проекта Langfuse |

## Observability (Langfuse)

Трассировка LLM-вызовов подключена через Langfuse (drop-in интеграция OpenAI +
`@observe()` на `find_book` и LLM-fallback). Трассировка **best-effort**: включается
только если заданы обе пары ключей `LANGFUSE_PUBLIC_KEY` + `LANGFUSE_SECRET_KEY`
(Langfuse UI → Settings → API Keys). Без ключей сервис работает как обычно,
трассировка выключена.

## Тесты

```bash
uv sync --extra dev
uv run pytest
```

## Docker

### Docker Compose

```bash
cp .env.example .env   # укажите LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
docker compose up --build -d
```

Сервис будет доступен на http://localhost:8025 (Swagger: http://localhost:8025/docs).

Полезные команды:

```bash
docker compose logs -f isbn-service   # логи
docker compose ps                     # статус и healthcheck
docker compose down                   # остановить
```

Порт можно переопределить переменной `ISBN_PORT` (по умолчанию 8025):

```bash
ISBN_PORT=9090 docker compose up -d
```

Все переменные из таблицы «Конфигурация» читаются из `.env` автоматически.

### Без Docker Compose

```bash
docker build -t isbn-service .
docker run -p 8025:8000 --env-file .env isbn-service
```