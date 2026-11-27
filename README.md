# CS2 Coach

Локальное Windows-приложение для анализа демок Counter-Strike 2: берёт ваши матчи (Faceit или файлы `.dem`), считает дуэли, находит сильные и слабые стороны игрока с доказательствами (демо / раунд / тик), показывает 2D-реплей раундов и, при желании, объясняет результаты локальной языковой моделью (llama.cpp). Всё работает на вашем компьютере.

Интерфейс и отчёты — на русском. Подробности архитектуры: `docs/CONTRACT.md`.

## Возможности

- Приём демок: `.dem`, `.zst`, `.gz`, `.bz2`, `.zip`, `.rar`, `.7z`.
- Режим наблюдения за папкой (Faceit-клиент, Steam и т.д.) — новые демки анализируются автоматически.
- Faceit Data API (поиск игрока, последние матчи) и Faceit Downloads API (скачивание демок, нужен токен).
- Отчёт: что развивать / что сохранить / что игнорировать, со сглаженным win-rate и приоритетами.
- 2D-реплей, голосовой чат (если записан в демо; через `csgove.exe`).
- Локальная LLM: подбирается по GPU (CUDA / Vulkan / CPU), модель скачивается приложением при первом запуске. Без модели используется шаблонный отчёт.

## Как собрать

Нужны Windows 10/11, Python 3.11, [Inno Setup 6](https://jrsoftware.org/isinfo.php), GitHub CLI (`gh`).

```powershell
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt pyinstaller pillow
pip install -e . --no-deps

python scripts/make_assets.py          # иконка и баннеры мастера -> installer/assets
gh auth login                          # один раз, для скачивания релизов
pwsh scripts/fetch_bins.ps1            # llama.cpp (CUDA, Vulkan) и csgove.exe -> src/cs2coach/resources/bin
pyinstaller installer/cs2coach.spec --noconfirm    # -> dist/CS2Coach/
iscc /DAppVersion=1.0.0 installer\cs2coach.iss     # -> installer/Output/CS2Coach-Setup-1.0.0.exe
```

Версии внешних бинарников зафиксированы переменными `LLAMA_CPP_TAG`, `LLAMA_CUDA_VER`, `CSGOVE_TAG` в начале `.github/workflows/build.yml` (и параметрами `scripts/fetch_bins.ps1`). Проверьте, что указанные теги существуют в релизах `ggml-org/llama.cpp` и `akiver/csgo-voice-extractor`.

Сборка в CI: GitHub Actions (`.github/workflows/build.yml`) запускается по тегу `v*` или вручную (workflow_dispatch), результат — артефакт `CS2Coach-Setup` (и файл в релизе для тегов).

Тесты: `python -m pytest`.

## Установка и использование

1. Запустите `CS2Coach-Setup-*.exe`. Мастер предложит папку (по умолчанию `Program Files\CS2 Coach`), компоненты (ярлык на рабочем столе, автозапуск наблюдения) и режим установки (для всех пользователей или только для себя).
2. Запустите CS2 Coach. При первом запуске приложение определит видеокарту и предложит скачать подходящую модель (необязательно).
3. Выберите источник демок:
   - **Папка** — см. ниже;
   - **Faceit** — вставьте ссылку на профиль или ник, выберите число матчей (по умолчанию 30);
   - **Файл** — перетащите `.dem` или архив в окно.
4. Дождитесь статуса `done` и откройте отчёт; из пунктов отчёта можно перейти к нужному раунду в 2D-реплее.

Данные приложения: `%LOCALAPPDATA%\CS2Coach\` (`demos/`, `cache/`, `reports/`, `models/`, `logs/`, `config.json`).

## Faceit Downloads API

Скачивание файлов демок с Faceit возможно только через официальный Downloads API. Без токена приложение работает в режиме папки.

1. Зарегистрируйтесь на [Faceit Developer Portal](https://developers.faceit.com/) и создайте приложение — получите ключ Data API (`faceit_api_key`).
2. Для Downloads API подайте заявку на доступ в Developer Portal. Рассмотрение может занять до ~30 дней.
3. После одобрения вставьте токен в приложении: **Настройки -> Faceit -> Downloads token** (то же поле `downloads_token` в `%LOCALAPPDATA%\CS2Coach\config.json`). Ключ Data API — поле **Faceit API key** там же.

Обходы защиты Faceit не используются, только официальные API.

## Режим папки (без токена)

1. Скачайте демки вручную со страницы матча Faceit (кнопка «Watch demo»/«Скачать демо») или возьмите свои записи CS2.
2. В **Настройки -> Папки наблюдения** добавьте папку (например, `Загрузки` или `...\steamapps\common\Counter-Strike Global Offensive\game\csgo\replays`).
3. Новые файлы подхватываются, когда запись закончилась (размер файла перестал меняться), автоматически распаковываются и анализируются. Опция установки «Автозапуск наблюдения» запускает приложение с Windows (`--watch`).

## Как удалить

«Параметры -> Приложения -> Установленные приложения» (или «Панель управления -> Программы и компоненты») -> CS2 Coach -> Удалить, либо `unins000.exe` в папке установки. Деинсталлятор закроет запущенное приложение, удалит файлы, ярлыки и автозапуск, а затем спросит, удалять ли данные (отчёты, кэш, скачанные модели) в `%LOCALAPPDATA%\CS2Coach`. По умолчанию — «Нет». При тихом удалении (`/SILENT`) данные сохраняются.

## Лицензии сторонних компонентов

llama.cpp (MIT), csgo-voice-extractor от akiver (MIT), demoparser2 (MIT), Polars, FastAPI, и другие — см. лицензии соответствующих проектов.
