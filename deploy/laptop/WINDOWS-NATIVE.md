# Native Windows 11 + MSYS2 UCRT64 (без WSL) - тяжёлые прогоны на ноутбуке

Если в WSL2 нет сети к GitHub (а из Windows всё работает), тяжёлые прогоны можно выполнять
нативно в Windows через **Git for Windows** (или MSYS2 UCRT64): git, Python, Docker Desktop и bash
уже есть; не хватает только JDK 21 и Maven. Workflow сам находит bash: Git for Windows
(`C:\Program Files\Git\bin\bash.exe`), MSYS2 или путь из input `msys_root`; Windows Store
WSL-relay (`WindowsApps\bash.exe`) намеренно не используется. Этот режим подтверждён на designated performance host (16 vCPU, 64 GiB, NVMe)
свободно, Docker Desktop 29.8.1).

## 1. Установить JDK 21 и Maven (один раз)

PowerShell (можно обычный, без администратора, winget поставит в пользовательский профиль):

JDK 21 ставится из winget (проверенный id):

```powershell
winget install --id EclipseAdoptium.Temurin.21.JDK -e --accept-source-agreements
```

У Apache Maven **нет надёжного id в winget**, поэтому используйте официальный zip (рекомендуется):

```powershell
New-Item -ItemType Directory -Force -Path C:\tools | Out-Null
Invoke-WebRequest -Uri https://archive.apache.org/dist/maven/maven-3/3.9.9/binaries/apache-maven-3.9.9-bin.zip -OutFile $env:TEMP\maven.zip
Expand-Archive $env:TEMP\maven.zip -DestinationPath C:\tools -Force
```

Для тяжёлого workflow путь по умолчанию - `C:\tools\apache-maven-3.9.9\bin`; если распаковали
в другое место, укажите его в input `maven_bin` при запуске workflow. Альтернатива для UCRT64:
`pacman -S --needed mingw-w64-ucrt-x86_64-maven` (если пакет доступен).

JAVA_HOME обычно выставляет установщик Temurin. Проверьте в PowerShell:

```powershell
$env:JAVA_HOME
Get-ChildItem "C:\Program Files\Eclipse Adoptium"
```

Если пусто - задайте machine-level переменные (PowerShell от администратора), чтобы их видел и
служба runner'а:

```powershell
[Environment]::SetEnvironmentVariable("JAVA_HOME", "C:\Program Files\Eclipse Adoptium\jdk-21.0.13.102-hotspot", "Machine")
[Environment]::SetEnvironmentVariable("MAVEN_HOME", "C:\tools\apache-maven-3.9.9", "Machine")
[Environment]::SetEnvironmentVariable("PATH", $env:PATH + ";C:\tools\apache-maven-3.9.9\bin", "Machine")
```

Затем перезапустите службу runner'а:
`Get-Service | Where-Object Name -like "*actions*" | Restart-Service`.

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
self-hosted-раннере с метками `self-hosted, Windows, X64` (это designated performance host). Шаги:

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
