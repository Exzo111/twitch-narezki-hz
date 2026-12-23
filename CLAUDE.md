# StreamClipper — заметки для Claude Code

Windows-приложение: нарезает Twitch-стримы (IRL / just chatting, стример whyousolonely) в вертикальные TikTok-ролики 9:16.
Сверху — стример (трекинг лица), снизу — фон из папки `фоны` (или размытая копия стримера), субтитры по одному слову,
сообщения чата на экране (со смайликами Twitch/7TV/BTTV/FFZ), отправка в Telegram альбомами по 5.
Владелец — Exzo111 (общается по-русски; весь текст для пользователя — на русском, простыми словами).

## Устройство
- `app/gui.py` + `app/ui/index.html` — интерфейс на pywebview 6 (HTML, JS опрашивает Api; поля Api приватные).
- `app/main.py` — конвейер: звук → чат → моменты (`moments.py`) → расшифровка (`transcribe.py`) → границы (`pick.py`) → рендер (`render.py`).
- `app/source.py` — Twitch VOD (yt-dlp, звук только audio_only, `aresample=async` чтобы не съезжал) и локальные файлы; чат — TwitchDownloaderCLI с `-E` (картинки смайликов).
- `app/transcribe.py` — faster-whisper (BatchedInferencePipeline на GPU; «Максимум» — последовательный режим), подсказки из чата, очистка звука, второй проход при малом числе слов.
- `app/align.py` — сверяет звук вырезанного куска с `audio.wav` (по нему сделаны субтитры); не совпал — `main.get_piece` вырезает заново, в крайнем случае по сегментам (`source.cut_segments`).
- `app/render.py` — ffmpeg + libass; чат картинками через `emotes.py` (PIL); кодировщик NVENC → AMF → QSV → x264 (`util.encoder()`).
- `app/scene.py` — ищет вебку, когда стример играет (маленькое неподвижное лицо + неподвижная рамка у края + вокруг что-то меняется). Порог подобран на живых стримах: игры находит, IRL и «вебка на весь экран» — нет; меняешь пороги — проверь и те, и другие. Без найденной рамки игру сами не включаем (`weak`): второй человек с краю кадра выглядит так же, как вебка без фона.
- Разделы стримеров: `config.json` → `profiles[ник]` = `{own, cfg, own_bg, balls, game_frame}`. Настройки раздела поверх общих накладывает `util.for_streamer(cfg, ник)` — брать настройки для нарезки и пересборки только через неё. Свои фоны — `фоны/стримеры/<ник>`. Что может быть своим: `gui.OWN_KEYS` + `render.MONTAGE`. В окне открытый раздел — `SEC`, в Api — `_who`.
- Главная страница — «Стримеры»; «Нарезка» (`p-cut`) есть только внутри раздела стримера. Карточка хода нарезки `#liveW` одна, `liveShow()` переставляет её на страницу «Стримеры» или к тому, кого режем (`JOB.who`; для ссылок уточняет `gui._job_who`). Слежка у каждого своя: `watch_who`, `gui._watched()`.
- Очередь: `gui.start()` при занятой программе ставит стрим в `_queue`, `_work()` режет по одному; «занято» — это `_running`, а не жив ли поток.
- `app/ai.py` — нейросети (`PROVIDERS`), всё через HTTP без библиотек сервисов. Имена моделей не зашиваем: берём самую новую из списка сервиса. Ключи — `ai_keys` в config.json, в окно и лог не отдаём.
- Границы роликов (`pick.py`: `start_at`, `lead_in`, `natural_end`) не должны резать слово; слова куска склеивает `transcribe.glue`, стыки кусков — `transcribe.merge`.
- `app/link.py` — плашка со ссылкой (PIL, рисуется втрое крупнее и уменьшается, иначе размер меняется рывками); готовые значки `app/ui/icons` (simple-icons, CC0), свои — папка `значки`. Место считает `link.place`, в окне то же делает `lkPlace`; субтитры и чат от плашки отодвигаются (`subtitle_y`/`subPos`).
- Раскладка ролика: `render.plan()` → режимы face (камера за лицом), hand (рамка вручную, ключи `[t, центр x, центр y]`), game (вебка сверху, игра снизу). В `project.json`: `frame` — выбор из редактора, `cfg` — свои настройки монтажа ролика (`render.MONTAGE`; новую настройку монтажа добавь туда и в `EF` в `index.html`).
  Предпросмотр в редакторе (`pvLoop`, `rectOf` в `index.html`) повторяет расчёты `render.py` — меняешь одно, меняй и другое.
- `app/balls.py` — фоны с шариками (8 идей, у каждой 2–6 вариаций в `SCENES`; после взрыва в том же видео идёт другая случайная вариация; OpenCV); галочки в cfg `balls`, запас видео в `temp/balls` (переделал сцену — подними `REV`), превью в `app/ui/balls`.
  Запас на 60 сек рисует кнопка «Подготовить заранее» (`balls_prepare`, `gui._prep_loop` → отдельный процесс `balls.py <сцена> <вариант>`, на время нарезки пауза).
- Индикатор скорости в настройках — `spdCost()` в `index.html`; калибруется по `temp/speed.json` последней нарезки. Новая функция, влияющая на скорость, — добавь её туда.
- `app/notify.py`, `app/tgbot.py` — Telegram: свой бот или общий через Cloudflare Worker (`relay/worker.js`, адрес в `app/relay.txt`).
- `app/report.py` — «Сообщить о проблеме»: текст, скриншоты, очищенный лог → `/report` воркера → второй бот (`REPORT_BOT_TOKEN`) → Telegram владельца (`ADMIN_ID`); он отвечает реплаем, воркер передаёт ответ человеку от бота (`supportMessage`).
- `app/updater.py` — обновление из этого GitHub-репозитория (поэтому репозиторий должен быть публичным, иначе обновления и установщик сломаются).
- `app/setup.cs` — тихий установщик (`StreamClipperSetup.exe` в корне): портативный Python в `python\`, pip, FFmpeg, TwitchDownloaderCLI, скрытие служебных файлов.
- `app/launcher.cs` — `StreamClipper.exe`, ярлык с AppUserModelID `StreamClipper.App`.
- `app/util.py` — конфиг (атомарная запись + `.bak`), скрытые файлы, пути, кодировщики.

## Выпуск новой версии
1. Поднять номер в `app/version.txt` — по нему у всех появляется «Обновить». Добавить запись наверх `app/news.json` (колокольчик «Что нового»): только то, что заметит человек, простыми словами.
2. Не коммитить изменённый тестами `config.json` (в репозитории — чистый шаблон) и `config.json.bak`.
3. Если менялся `app/setup.cs` — пересобрать `StreamClipperSetup.exe`
   (Windows: csc из .NET Framework; Linux: `mcs -target:winexe -codepage:utf8 -optimize+ -win32icon:app/icon.ico -resource:logo128.png,logo.png -r:System.Windows.Forms.dll -r:System.Drawing.dll -r:System.IO.Compression.dll -r:System.IO.Compression.FileSystem.dll -sdk:4.5 -out:StreamClipperSetup.exe app/setup.cs`, logo128.png — logo.png 128×128).
4. Commit и push в `main`.

## Правила
- Токены (Telegram, Twitch, Cloudflare) никогда не писать в лог, код или коммиты.
- Сообщения об ошибках в логе просят прислать их «создателю программы».
- Удаление файлов пользователя — только в Корзину и с подтверждением.
