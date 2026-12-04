# Demo-запись: оперативный playbook (Windows 11 + OBS)

Это пошаговый сценарий на ~15 минут. Ассистент подготовил всё в репозитории; нажатие F9 и саму
запись выполняет OBS на вашей машине. После записи — загрузка файла, дальше ассистент соберёт
финальный релиз `v1.4.0`.

## Что уже готово

| Готово | Где |
| --- | --- |
| сценарий записи, настройки OBS, английская озвучка | `deploy/demo/RECORD-DEMO-WINDOWS.md` |
| интерактивный драйвер (торговля, консоль, verifiers, live failover) | `scripts/demo_recording.py` |
| pre-flight проверка машины | `scripts/record_preflight.py`, `make record-preflight` |
| social preview 1280×640 (согласован) | `artifacts/social-preview-1280x640.png` |
| evidence, тесты, релизы | v1.3.0–v1.3.4 |

> MSYS2 UCRT64 вместо Git Bash: сначала `deploy/demo/START-RECORDING-HERE.md` (поиск репозитория,
> PATH для JDK/Maven/Docker, команды без `make`).

## Шаг 0. Подготовка окна (2 минуты)

1. Закройте лишние приложения; включите Focus Assist (уведомления выключены).
2. OBS запущен, сцена с Display Capture; **микрофон выключен**, включён **Desktop Audio**
   («Звук рабочего стола») — сгенерированная озвучка воспроизводится драйвером и захватывается OBS.
3. Откройте два окна: **Git Bash** в папке репозитория и **браузер** (Chrome/Edge).
4. В браузере закройте все вкладки, кроме будущей консоли `http://127.0.0.1:18080/`.
5. Терминал: тёмная тема, шрифт 16–18, окно максимально; путь к репозиторию не должен содержать
   секретов. Скройте `.git-token` и скрытые файлы.

## Шаг 1. Pre-flight (2–3 минуты)

```bash
cd /c/path/to/Resilient-Core-Trading
git pull
make build
make up-v1
python scripts/record_preflight.py
```

Ожидаемо: контейнеры `healthy`, порты listening, console PASS, OBS PASS, диск/память PASS.
Если что-то `BLOCKED` — исправьте по подсказке в выводе и повторите. `WARN` не блокирует запись.

Если `engine-a` или `gateway` не слушают — просто выполните ещё раз `make up-v1` (стек
идемпотентен), затем повторите pre-flight.

## Шаг 2. Запуск записи (10 минут)

1. Переключитесь в OBS и запустите запись кнопкой **Start Recording** в панели Controls (или F9,
   если он назначен в Settings → Hotkeys). Признак: красный индикатор и таймер в статус-строке.
2. В Git Bash:

```bash
python scripts/demo_recording.py --tag v1.4.0 --open-console
```

3. Драйвер печатает акты и ждёт Enter. Действуйте по run-of-show:

| Акт | Экран | Что делать | Озвучка (первые слова) |
| --- | --- | --- | --- |
| Intro | терминал | скажите 1–2 вступительные фразы | “This is a resilient core trading system…” |
| 1 | терминал | подсказка «Show the terminal» | “…two sellers, buyer sweeps both…” |
| 2 | браузер, консоль | показать лидер/epoch, два филла, resting 400, turnover/limit/utilization/alerts | “This is the operator view…” |
| 3 | терминал | подсказка после повтора доставки: verifiers PASS | “Here the second fill is republished…” |
| 4 | терминал | когда скрипт пишет про остановку writer’а — смотрите на retry | “Now the active writer is stopped…” |
| 5 | терминал | финальные фразы | “Durable journal, fenced leadership…” |

Полный текст озвучки с таймингами — в `deploy/demo/RECORD-DEMO-WINDOWS.md`, раздел «Текст
озвучки». Не спешите; если оговорились — можно не останавливать запись, перезаписать голос
поверх при монтаже или перезаписать акт целиком.

4. В конце в терминале появится подсказка сохранить файл:
   `artifacts/resilient-core-trading-v1.4.0-demo.mp4`.
5. **F9** — запись остановлена. Проверьте файл: 1920×1080, MP4, звук слышен, нет пауз > 10 с.

## Шаг 3. Загрузка (5 минут)

1. Откройте https://github.com/SergeyGer/Resilient-Core-Trading/issues/27
2. Прикрепите `resilient-core-trading-v1.4.0-demo.mp4` к комментарию (drag & drop).
   GitHub принимает видео до ~100 MB; при большем размере — см. fallback ниже.
3. Напишите в комментарии: `video ready` и имя файла.
4. Fallback для больших файлов: ассистент создаст релиз `v1.4.0` без видео и пришлёт прямую ссылку
   «Edit release» — прикрепите mp4 там (release assets до 2 GB), затем нажмите Update release.

## Troubleshooting

| Симптом | Причина | Решение |
| --- | --- | --- |
| Pre-flight: docker engine BLOCKED | Docker Desktop не запущен | запустить Docker Desktop, дождаться “Engine running”, повторить |
| контейнеры не healthy | не хватает памяти/порт занят | `docker compose -f deploy/compose/docker-compose.v1.yml down` затем `make up-v1` |
| `BLOCKED: trade failed` | стек не доготовился | `make up-v1`, pre-flight, повторить запись |
| консоль пустая | страница открыта до сделки | обновить страницу после Акта 1 |
| OBS чёрный экран | выбран не тот монитор | Source Properties → Display → выбрать монитор; метод захвата Windows 10 (1903+) |
| нет звука в записи | Desktop Audio выключен/замьючен | Audio Mixer → «Звук рабочего стола» → выбрать устройство, снять mute; при запуске драйвера индикатор должен двигаться |
| рассинхрон звука | разные sample rate | OBS Settings → Audio → 48 kHz для Desktop и Mic |
| видео > 100 MB | высокий битрейт | перекодировать: `ffmpeg -i in.mp4 -c:v libx264 -crf 23 -preset medium out.mp4` (или OBS CQP 24) |

## Чего не показывать

- имена машин/серверов/runner’ов, IP-адреса, `.git-token` и любые секреты;
- личные вкладки и уведомления;
- панель OBS в кадре (сверните OBS или используйте второй монитор).

## После загрузки

Ассистент: скачает видео, проверит разрешение/длительность/аудио, приложит к релизу `v1.4.0`
вместе с `social-preview-1280x640.png` и evidence-архивом, обновит README/wiki и закроет WP06/#27.
