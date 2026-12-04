# START HERE: запись demo-видео в MSYS2 UCRT64 / Git Bash (Windows 11)

Прошлая попытка не сработала по трём причинам: путь `/c/path/to/...` — это placeholder, его нужно
заменить на реальный; в MSYS2 UCRT64 нет `make`; команды выполнялись из `~` (домашняя папка), а не
из папки репозитория. Ниже — готовые команды, которые не требуют `make` и `sudo`.

## 1. Найдите папку репозитория (одна команда)

В том же окне MSYS2 UCRT64:

```bash
find /c/Users/Serg -maxdepth 5 -type d -name "Resilient-Core-Trading" 2>/dev/null
```

Вы увидите один или несколько путей, например:
```
/c/Users/Serg/Documents/Resilient-Core-Trading
/c/actions-runner/_work/Resilient-Core-Trading/Resilient-Core-Trading
```

Если путей нет — клонируйте репозиторий (GitHub авторизуется через Git Credential Manager):

```bash
cd /c/Users/Serg
git clone https://github.com/SergeyGer/Resilient-Core-Trading.git
cd Resilient-Core-Trading
```

Если путь найден — перейдите в него (подставьте свой путь):

```bash
cd /c/Users/Serg/Documents/Resilient-Core-Trading
git pull
```

Проверка, что вы в правильной папке:

```bash
ls Makefile README.md scripts/demo_recording.py
```

## 2. Настройте PATH (JDK, Maven, Docker)

В MSYS2 UCRT64 эти программы не в PATH по умолчанию. Один раз в этом окне:

```bash
export JAVA_HOME="/c/Program Files/Eclipse Adoptium/jdk-21.0.13.10002-hotspot"
export PATH="$JAVA_HOME/bin:/c/tools/apache-maven-3.9.9/bin:/c/Program Files/Docker/Docker/resources/bin:$PATH"
java -version
mvn -version
docker --version
```

Ожидаемо: Java 21, Maven 3.9.9, Docker 29.x. Если какая-то версия не найдена — запустите
`python scripts/record_preflight.py` (шаг 3), он сам найдёт установленные пути и напишет готовые
строки `export ...` для копирования.

## 3. Соберите и поднимите стек (без make)

```bash
mvn -B -q -DskipTests package
python scripts/v1_admin.py up
python scripts/record_preflight.py
```

`v1_admin.py up` запускает контейнеры и host-процессы, затем **дождитесь** `status`/`healthy`.
`record_preflight.py` должен напечатать `READY`. Если он напечатал блок `Run these exports...` —
выполните эти строки и повторите `python scripts/record_preflight.py`.

## 4. Запустите запись

1. Откройте OBS, настройте сцену по `RECORD-DEMO-WINDOWS.md` (Display Capture, **Desktop Audio
   включён**, микрофон выключен, 1920×1080, 30 fps, MP4). Озвучку драйвер проигрывает сам.
2. Нажмите **Start Recording** в панели OBS (или F9, если назначен в Settings → Hotkeys).
   Убедитесь, что появился красный индикатор записи и таймер.
3. В MSYS2:

```bash
python scripts/demo_recording.py --tag v1.4.0 --open-console
```

4. Идите по актам (терминал → консоль `http://127.0.0.1:18080/` → терминал), текст озвучки — в
   `RECORD-DEMO-WINDOWS.md`, раздел «Текст озвучки».
5. В конце драйвер напишет путь для сохранения; **F9** — остановить запись.

## 5. Куда положить видео

Файл: `artifacts/resilient-core-trading-v1.4.0-demo.mp4` (1080p, MP4, английская озвучка).
Загрузите его в комментарий к https://github.com/SergeyGer/Resilient-Core-Trading/issues/27
(drag & drop) и напишите `video ready`. Если GitHub не принимает размер — напишите, пришлю ссылку
на Edit release для загрузки в assets.

## Если хочется использовать `make`

Необязательно: `pacman -S --needed make python` установит make в MSYS2. Тогда работают команды из
`RECORD-DEMO-WINDOWS.md`, но путь `PYTHON=python` может потребоваться явно:
`make PYTHON=python up-v1`.
