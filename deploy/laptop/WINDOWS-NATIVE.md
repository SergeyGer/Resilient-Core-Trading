# Native Windows 11 + MSYS2 UCRT64 (без WSL) - тяжёлые прогоны на ноутбуке

Если в WSL2 нет сети к GitHub (а из Windows всё работает), тяжёлые прогоны можно выполнять
нативно в Windows через **MSYS2 UCRT64**: git, Python, Docker Desktop и bash уже есть; не хватает
только JDK 21 и Maven. Этот режим подтверждён на ноутбуке `NUC-MINI` (16 vCPU, 64 GiB, 3.5 TiB
свободно, Docker Desktop 29.8.1).

## 1. Установить JDK 21 и Maven (один раз)

PowerShell (можно обычный, без администратора, winget поставит в пользовательский профиль):

```powershell
winget install --id EclipseAdoptium.Temurin.21.JDK -e --accept-source-agreements
winget install --id Apache.Maven -e --accept-source-agreements
```

Если `winget` недоступен - установите вручную:
* Temurin JDK 21: https://adoptium.net/temurin/releases/?version=21 (msi, "Add to PATH")
* Maven: https://maven.apache.org/download.cgi (zip, распаковать, добавить `bin` в PATH и задать
  `JAVA_HOME` на каталог JDK).

Закройте и заново откройте терминал **UCRT64** (MSYS2), затем проверьте:

```bash
java -version
mvn -version
python3 --version
docker version
```

`java -version` должен показывать 21.x; `mvn -version` - Apache Maven 3.9+ с корректным `Java version: 21`.

## 2. Разрешить выполнение шагов runner'а (PowerShell от администратора)

```powershell
Set-ExecutionPolicy -Scope LocalMachine -ExecutionPolicy RemoteSigned -Force
Get-ExecutionPolicy -List
```

Иначе Windows-раннер не сможет выполнять PowerShell-шаги job'ов:
`running scripts is disabled on this system`.

## 3. Проверить репозиторий в UCRT64

```bash
cd ~/Resilient-Core-Trading
git pull --ff-only
bash deploy/laptop/check-prereqs.sh
```

Ожидается `Все проверки пройдены`. Скрипт определяет native Windows автоматически (RAM читает
через PowerShell/CIM, диск через `df` MSYS2).

## 4. Как выполняется сертификация на Windows-раннере

Workflow `.github/workflows/heavy-certification-windows.yml` запускается вручную на
self-hosted-раннере с метками `self-hosted, Windows, X64` (это ваш `NUC-MINI`). Шаги:

1. checkout репозитория (Windows workspace);
2. `python3 scripts/host_budget.py --json --out host-report.json` - запись CPU/RAM/диска и
   fsync-хвоста;
3. `mvn -B -q -DskipTests package` - сборка reactor (JDK 21);
4. `docker compose -f deploy/compose/docker-compose.core.yml up -d --wait` - PostgreSQL, Kafka,
   Schema Registry, Connect, ClickHouse, Keeper (Docker Desktop, Linux-контейнеры);
5. `python3 scripts/certify.py --profile performance` - полная сертификация (3 x 600 s,
   normal, burst, 3 failover, replay, независимая сверка сделок);
6. artifacts: `runs/certify-*`, `host-report.json`, логи стека при падении.

Скрипты `v1_admin.py`, `certify.py`, `host_budget.py` адаптированы под Windows: завершение
процессов через `taskkill`, очистка портов через `netstat`, отсутствие симлинков заменено
pointer-файлом, RAM читается через CIM/ctypes.

Запуск (PowerShell на VPS или ноутбуке, через `gh`):

```powershell
gh workflow run heavy-certification-windows.yml -f profile=performance
gh run watch
gh run download <run-id> -D C:\Users\Serg\certify-evidence
```

Агент на VPS делает то же через GitHub API и читает артефакты сам.

## 5. Ограничения native Windows

* Файловая система NTFS и fsync ведут себя иначе, чем ext4: числа `host-report.json` фиксируют это,
  а метрики сравниваются с целями designated performance host (5 000/s, p99 10 ms).
* Docker Desktop использует WSL2-backend для Linux-контейнеров - это нормально, сеть Docker идёт
  через Windows.
* Питание: ноутбук на зарядке, профиль "Best performance", один тяжёлый прогон за раз
  (`concurrency: rct-heavy`).
* Windows-раннер не должен принимать PR из форков; workflow запускается только вручную.

## 6. Если позже захочется Linux-раннер в WSL

Он остаётся альтернативой: исправьте сеть WSL (`deploy/laptop/WSL-NETWORK-TROUBLESHOOTING.md`),
склонируйте репозиторий в Ubuntu и выполните `deploy/laptop/runner-bootstrap.sh`. Наличие двух
раннеров (Windows и Linux) допустимо; тяжёлый workflow выберет Linux-раннер с меткой `rct-perf`.
