# Запись demo-видео и social preview (Windows 11 + OBS Studio)

Документ для владельца designated performance host. Видео записывается с реального прогона:
терминал + операторская консоль, английская озвучка. Все данные на экране — только классы хостов,
без имён машин.

> Если вы в **MSYS2 UCRT64** (приглашение вида `Serg@NUC-MINI UCRT64`) — сначала откройте
> `deploy/demo/START-RECORDING-HERE.md`: там готовые команды без `make` и настройка PATH.

## 0. Что понадобится

- Windows 11, Docker Desktop запущен, Git for Windows (Git Bash), JDK 21, Maven 3.9.9, Python 3.12+;
- локальный клон репозитория (после `git pull` последнего `main`);
- OBS Studio (уже установлен). **Микрофон не нужен**: английская озвучка сгенерирована и
  проигрывается драйвером автоматически; OBS должен захватывать звук рабочего стола.
- браузер Chrome/Edge с одним окном, без лишних вкладок.

Проверка в **Git Bash** (не PowerShell):

```bash
cd /c/path/to/Resilient-Core-Trading
git pull
docker version --format '{{.Server.Version}}'
java -version
mvn -version
python --version
```

## 1. Подготовка стека (один раз перед записью)

```bash
make build
make up-v1
```

Убедитесь, что открывается консоль: `http://127.0.0.1:18080/` (значение может быть в выводе
`make up-v1`). Если страница не открывается — дождитесь `healthy` у контейнеров
(`docker compose -f deploy/compose/docker-compose.v1.yml ps`).

## 2. Настройка OBS

1. **Источник:** `Display Capture` (весь экран) или `Window Capture` терминала + отдельный
   `Window Capture` браузера; для простоты — Display Capture.
2. **Canvas:** 1920×1080, **FPS:** 30.
3. **Аудио:** микрофон (`Mic/Aux`) **выключите/замьютьте**; включите **Desktop Audio**
   («Звук рабочего стола») — именно через него в видео попадёт сгенерированная озвучка.
   Проверка: при запуске драйвера индикатор Desktop Audio должен двигаться.
4. **Output:** Recording → MP4, путь `.../artifacts`, имя
   `resilient-core-trading-v1.4.0-demo.mp4`, битрейт 6000–8000 Kbps.
5. **Hotkeys:** в OBS по умолчанию горячие клавиши записи **могут быть не назначены**. Откройте
   Settings → Hotkeys, нажмите поле `Start Recording`, нажмите F9, то же для `Stop Recording`, Apply.
   Или не пользуйтесь горячими клавишами и нажимайте кнопки **Start Recording / Stop Recording**
   в панели Controls. Признак записи: красный индикатор и таймер в строке состояния OBS.
6. Отключите уведомления Windows (Focus Assist), скройте лишние окна и иконки; терминал — тёмная
   тема, шрифт 16–18, окно максимально; браузер — zoom 110–125%.
7. Панель OBS не должна попадать в кадр: используйте второй экран или начните запись, свернув OBS.

## 3. Сценарий записи

Запустите драйвер в **Git Bash** (он сам поднимает чистый namespace, проводит сделки и паузит
между актами):

```bash
python scripts/demo_recording.py --tag v1.4.0 --open-console
```

1. Нажмите **F9** в OBS, дождитесь начала записи.
2. В терминале следуйте подсказкам `>>> ... (Enter to continue)`.
3. Переключайтесь на браузер с консолью, показывайте нужные блоки по подсказкам.
4. В конце — **F9**, проверьте файл в `artifacts/`.

### Текст озвучки (English, ~2:00; драйвер воспроизводит его автоматически)

Файлы: `deploy/demo/voiceover/intro.mp3`, `act-1.mp3` … `act-5`/`closing.mp3`; драйвер сам
запускает нужный сегмент в начале акта через системный вывод, OBS захватывает его как Desktop Audio.
Ниже — текст для справки (если понадобится записать вручную):

**[0:00–0:25] Intro**
> This is a resilient core trading system. Every claim you are about to see comes from one
> reproducible run: a durable journal, a fenced single writer, and independent verifiers.
> The console on the right shows the live state of the book.

**[0:25–1:05] Act 1 — durability and the acceptance trade**
> Two sellers offer at one price level; a buyer sweeps both with sixty thousand euro.
> The receipt, the fills, the journal events and the outbox are written in one PostgreSQL
> transaction. Nothing is acknowledged before the commit; a client can always retry with the
> same command identity and receive the original business result.

**[1:05–1:50] Act 2 — operator console**
> This is the operator view: the active leader and epoch, the two fills with sellers and stable
> execution IDs, the resting remainder, buyer turnover, the eighty-thousand-dollar limit,
> utilization at eighty-two point five percent, one eighty-percent warning and no breach.

**[1:50–2:40] Act 3 — repeated delivery and verification**
> Here the second fill is republished at a new Kafka offset. The projection now contains three
> raw deliveries but still two unique fills, the same sixty-six thousand turnover and the same
> warning. The independent verifiers check the journal export and the analytical projection:
> replay is OK and the trade reconciliation is exact.

**[2:40–3:25] Act 4 — fenced failover and an idempotent retry**
> Now the active writer is stopped while the system is live. The standby acquires the fence and
> becomes the leader. I retry the same command: the system returns a duplicate of the original
> receipt with the original order id and delivery metadata. One command, one effect — a failure
> does not become new money.

**[3:25–3:45] Closing**
> Durable journal, fenced leadership, idempotent commands, exact analytics and measurable
> recovery, all in the public repository. Tests, run manifests and evidence are attached to every
> release. This is not a demo mode — the same path runs the certification campaign.

## 4. После записи

1. Видео: `artifacts/resilient-core-trading-v1.4.0-demo.mp4` (1080p, MP4, английская озвучка).
2. Social preview выбрать из трёх вариантов, которые опубликованы в issue #27; после выбора
   зафиксировать его командой:

```bash
python scripts/social_preview.py --finalize a|b|c
# результат: artifacts/social-preview-1280x640.png
```

3. Загрузить оба файла в комментарий к issue #27 (drag & drop в GitHub) или в draft release
   `v1.4.0`; после загрузки я скачаю их, приложу к релизу `v1.4.0` вместе с evidence-архивом и
   обновлю README/wiki.

## 5. Что нельзя показывать

- имена машин, серверов, runner’ов, IP-адреса инфраструктуры;
- другие вкладки/окна с личными или корпоративными данными;
- `.git-token` и любые секреты (не открывайте скрытые файлы).
