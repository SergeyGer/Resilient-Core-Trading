# START HERE - подключение ноутбука Windows 11 к тяжёлым прогонам

Эта страница - пошаговая инструкция для оператора ноутбука. Тяжёлые прогоны (полная
сертификация, failure matrix, ML-гейты, assistant-гейт) выполняются на ноутбуке; VPS остаётся
control plane (агент, git, документация, лёгкие задачи). Результаты возвращаются в GitHub как
artifacts workflow.

> Важно понимать две разные оболочки:
> * **PowerShell** - приглашение вида `PS C:\Users\Serg>`; здесь запускаются команды `wsl ...` и
>   файлы `.ps1`.
> * **Ubuntu (WSL2)** - приглашение вида `user@host:~$`; здесь запускаются `git`, `docker`,
>   `make` и файлы `.sh` (в том числе `runner-bootstrap.sh`).
> Ошибка `No such file or directory` чаще всего означает, что команда запущена не в той оболочке или
> не из каталога репозитория.

## Шаг 0. Определить, что уже установлено

В PowerShell:

```powershell
wsl --status
wsl -l -v
```

* Если в списке есть `Ubuntu-24.04` и `STATE = Running` (или Stopped) - **WSL уже установлен**,
  переходите к шагу 2.
* Если команда `wsl` не найдена - выполните шаг 1.

## Шаг 1. Установка WSL2 + Ubuntu (только если шаг 0 показал отсутствие)

PowerShell **от имени администратора** (правой кнопкой -> "Запуск от имени администратора"):

```powershell
wsl --install -d Ubuntu-24.04
wsl --update
```

После установки откройте `Ubuntu 24.04` из меню Пуск, задайте имя Linux-пользователя и пароль
(этот пользователь НЕ root). Проверьте в PowerShell: `wsl -l -v` - Ubuntu должна быть в списке.

Ограничить ресурсы WSL2 (рекомендуется 48 ГБ и 12 vCPU): из PowerShell:

```powershell
notepad $env:USERPROFILE\.wslconfig
```

вставьте:

```ini
[wsl2]
memory=48GB
processors=12
swap=8GB
pageReporting=true
sparseVhd=true
localhostForwarding=true
```

сохраните, затем в PowerShell: `wsl --shutdown` и снова откройте Ubuntu.

Есть готовый helper (запускать **в PowerShell**, файл из клона репозитория):

```powershell
.\deploy\laptop\install-wsl.ps1
```

Он делает то же самое: ставит Ubuntu 24.04, записывает `.wslconfig`, останавливает WSL.

## Шаг 2. Docker Desktop

1. Скачайте и установите **Docker Desktop for Windows**: https://www.docker.com/products/docker-desktop/
2. Запустите Docker Desktop, дождитесь статуса "Engine running".
3. `Settings -> Resources -> WSL integration`: включите интеграцию для `Ubuntu-24.04` и нажмите
   `Apply & restart`.
4. Откройте Ubuntu и проверьте:

```bash
docker version
docker compose version
```

Обе команды должны печатать версии без `permission denied`. Если `docker` не найден - интеграция
WSL не включена; повторите пункт 3.

## Шаг 3. Клонировать репозиторий внутри Ubuntu (не в /mnt/c, не на VPS)

В терминале **Ubuntu** (приглашение `user@host:`):

```bash
cd ~
git clone https://github.com/SergeyGer/Resilient-Core-Trading.git
cd Resilient-Core-Trading
ls deploy/laptop/
```

В списке должны быть: `runner-bootstrap.sh`, `START-HERE.md`, `memory-budget.json`,
`WINDOWS-QUICKSTART.md`, `.wslconfig.example`, `runner-bootstrap.sh`, `check-prereqs.sh`.
Файл `install-wsl.ps1` тоже там, но он **для PowerShell**, а не для Ubuntu.

Проверка окружения:

```bash
bash deploy/laptop/check-prereqs.sh
```

## Шаг 4. Получить registration token

1. Откройте в браузере: `https://github.com/SergeyGer/Resilient-Core-Trading/settings/actions/runners/new`
2. Оставьте платформу **Linux** и архитектуру **x64**.
3. В разделе "Configure" найдите строку вида:

```bash
./config.sh --url https://github.com/SergeyGer/Resilient-Core-Trading --token XXXXXXXXXXXXXXXXXXXXXX
```

4. Скопируйте **только значение после `--token`** (это регистрационный токен, живёт около часа; это
   **не** personal access token и не строка `<token>`).

## Шаг 5. Зарегистрировать runner

В терминале **Ubuntu**, из каталога репозитория (`~/Resilient-Core-Trading`):

```bash
./deploy/laptop/runner-bootstrap.sh SergeyGer/Resilient-Core-Trading ВСТАВЬТЕ_СЮДА_ТОКЕН
```

Запускать **от обычного пользователя** (не root и не через `sudo`); скрипт сам вызовет `sudo` для
установки пакетов и сервиса. Если система отвечает `Permission denied`:

```bash
bash deploy/laptop/runner-bootstrap.sh SergeyGer/Resilient-Core-Trading ВСТАВЬТЕ_СЮДА_ТОКЕН
```

Скрипт:
1. ставит `curl`, `libicu`, при необходимости JDK 21 / Maven / Python;
2. скачивает GitHub Actions runner в `~/actions-runner`;
3. регистрирует его с метками `rct-perf` (имя `<hostname>-rct-perf`);
4. запускает через systemd либо в фоне (`~/actions-runner/runner.log`).

Ожидаемый успешный вывод заканчивается строками:

```
runner registered for SergeyGer/Resilient-Core-Trading: rct-performance-runner (labels: rct-perf)
== runner service started
```

## Шаг 6. Проверить, что runner виден GitHub

Откройте `https://github.com/SergeyGer/Resilient-Core-Trading/settings/actions/runners`:
должен быть runner `rct-performance-runner` со статусом **Idle** и метками
`self-hosted`, `linux`, `x64`, `rct-perf`.

После этого напишите агенту: "runner готов" - он запустит тяжёлые кампании через GitHub API и
заберёт артефакты.

## Траблшутинг типичных ошибок

| Ошибка | Причина | Решение |
| --- | --- | --- |
| `bash: deploy/laptop/install-wsl.ps1: No such file or directory` | `.ps1` запущен в Ubuntu/bash или команда выполнена не из каталога репозитория | `.ps1` запускать только в **PowerShell** (`.\deploy\laptop\install-wsl.ps1`), а если вы уже в Ubuntu - шаг 1 вообще не нужен, переходите к шагу 2 |
| `bash: ./deploy/laptop/runner-bootstrap.sh: No such file or directory` | вы не в каталоге репозитория (например, `~` или `/mnt/c/Users/Serg`) | `cd ~/Resilient-Core-Trading` и повторить, либо указать полный путь |
| `Must not run with sudo` | скрипт запущен от root | запускать от обычного пользователя Ubuntu, без `sudo` перед скриптом |
| `Permission denied` при запуске `.sh` | потерян execution bit (например, после копирования через Windows-файловую систему) | `bash deploy/laptop/runner-bootstrap.sh ...` |
| `docker: command not found` | не включена WSL-интеграция Docker Desktop | Docker Desktop -> Settings -> Resources -> WSL integration -> Ubuntu -> Apply & restart |
| `Cannot connect to the Docker daemon` | Docker Desktop не запущен | запустить Docker Desktop и дождаться "Engine running" |
| `sudo: command not found` | вы в минимальном образе/не Ubuntu | установить Ubuntu 24.04 через шаг 1 |
| токен отклонён (`Invalid token`, 401) | токен старше часа или скопирован с `< >` / вместе с текстом | сгенерировать новый registration token на шаге 4 |
| `git clone` в WSL: `Failed to connect to github.com port 443 ... Couldn't connect to server` | у WSL2 нет сети/маршрута/VPN не проброшен | [`WSL-NETWORK-TROUBLESHOOTING.md`](WSL-NETWORK-TROUBLESHOOTING.md): mirrored networking, прокси Windows, DNS или локальный клон с Windows-диска |

## Если вместо WSL хочется запускать всё нативно в Windows

Это возможно, но тяжёлые job написаны под Linux (bash, make, docker compose). Понадобится
`runs-on: [self-hosted, windows, x64, ...]`, установленные JDK/Maven/Python/Docker и вызовы WSL из
шагов workflow. Поддерживаемый и рекомендуемый путь - WSL2 Ubuntu выше.

## Безопасность

* Не включайте self-hosted runner для pull request из форков: workflow
  `heavy-certification.yml` намеренно запускается только вручную (`workflow_dispatch`).
* После кампании на ноутбуке можно удалить runner: `Settings -> Actions -> Runners -> ... -> Remove`.
* Никогда не коммитьте и не присылайте registration token или PAT в чат/репозиторий.
