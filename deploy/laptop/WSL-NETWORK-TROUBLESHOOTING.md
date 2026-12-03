# WSL2 не подключается к GitHub (`Failed to connect to github.com port 443`)

Симптомы: в терминале Ubuntu (WSL2) команда `git clone https://github.com/...` висит минуты и
завершается ошибкой `Failed to connect to github.com port 443 after N ms: Couldn't connect to
server`; при этом в браузере Windows GitHub открывается, а Docker Desktop работает (он использует
сеть Windows, а не сеть WSL). Это проблема сети WSL2, обычно из-за VPN/прокси, DNS или режима
NAT. Ниже - диагностика и четыре способа исправления по возрастанию сложности.

## Шаг 1. Диагностика (выполнять в Ubuntu/WSL)

```bash
# есть ли вообще интернет из WSL?
curl -4 -I --connect-timeout 10 https://www.google.com
curl -4 -I --connect-timeout 10 https://github.com
# что с DNS?
getent hosts github.com
# какой шлюз у WSL (IP Windows-хоста)?
ip route show | awk '/^default/ {print $3}'
# не заданы ли уже прокси-переменные?
env | grep -i proxy || true
```

Возможные результаты:

* `google.com` открывается, `github.com` нет → блокировка/маршрут до GitHub;
* обе команды падают → у WSL нет выхода в интернет (VPN/файрвол/сеть);
* `getent hosts github.com` пусто → проблема DNS;
* переменные `*_proxy` уже заданы, но указывают на неверный адрес/порт.

## Шаг 2. Способ A - mirrored networking (лучший при VPN)

Windows 11 (22H2+) и WSL не старше 2.0 поддерживают зеркалирование сети: WSL получает те же сетевые
настройки, что и Windows. В **PowerShell**:

```powershell
wsl --version        # должна быть версия WSL 2.0+
notepad $env:USERPROFILE\.wslconfig
```

Добавьте в секцию `[wsl2]` (не удаляя memory/processors/swap):

```ini
[wsl2]
memory=48GB
processors=12
swap=8GB
pageReporting=true
sparseVhd=true
localhostForwarding=true
networkingMode=mirrored
```

Сохраните, затем:

```powershell
wsl --shutdown
```

Откройте Ubuntu заново и повторите диагностику из шага 1. Если VPN теперь работает и в Windows, и в
WSL - переходите к клонированию репозитория.

## Шаг 3. Способ B - явно указать прокси Windows

Если на Windows работает VPN/Clash/V2Ray/корпоративный прокси, у него есть локальный порт (например,
`7890`, `1080`, `8080`). Узнать порт можно в настройках приложения или в
`Settings -> Network & Internet -> Proxy` (поле "Port").

В Ubuntu:

```bash
# обычно шлюз WSL и есть IP Windows-хоста
WIN_IP=$(ip route show | awk '/^default/ {print $3}')
echo "Windows host: $WIN_IP"

# проверьте оба типичных порта (замените 7890 на ваш)
curl -x http://$WIN_IP:7890 -I --connect-timeout 10 https://github.com
```

Если `curl` через прокси получил `HTTP/2 200` (или `HTTP/1.1 200`), закрепите настройки:

```bash
cat >> ~/.bashrc <<BASH
export http_proxy=http://$WIN_IP:7890
export https_proxy=http://$WIN_IP:7890
export no_proxy=localhost,127.0.0.1
BASH
source ~/.bashrc
git config --global http.proxy http://$WIN_IP:7890
git config --global https.proxy http://$WIN_IP:7890
```

Важно: в настройках VPN/прокси на Windows должно быть разрешено подключение с локальной сети (Allow
LAN connections / TUN), иначе WSL не достучится до порта на хосте.

Проверка:

```bash
curl -I --connect-timeout 10 https://github.com
git ls-remote https://github.com/SergeyGer/Resilient-Core-Trading.git HEAD
```

## Шаг 4. Способ C - исправить DNS

Если `getent hosts github.com` пусто, но интернет есть:

```bash
sudo cp /etc/resolv.conf /etc/resolv.conf.backup
sudo sh -c 'echo "nameserver 1.1.1.1" > /etc/resolv.conf'
getent hosts github.com
```

Чтобы настройка не сбрасывалась после перезапуска WSL, создайте `/etc/wsl.conf`:

```ini
[network]
generateResolvConf = false
```

и выполните в PowerShell `wsl --shutdown`, затем снова откройте Ubuntu и проверьте
`cat /etc/resolv.conf`.

## Шаг 5. Способ D - без интернета в WSL (самый надёжный обход)

Сеть WSL не нужна: склонируйте репозиторий **на стороне Windows**, а в WSL сделайте локальный клон
с диска Windows. Локальный git-клон работает без сети и сохраняет права на исполняемые файлы.

1. В **PowerShell** (Git for Windows установлен; если нет - https://git-scm.com/download/win ):

```powershell
cd C:\Users\Serg
git -c core.autocrlf=false clone https://github.com/SergeyGer/Resilient-Core-Trading.git
```

(флаг `core.autocrlf=false` важен: иначе скрипты получат CRLF и ne будут запускаться в Linux)

2. В **Ubuntu/WSL**:

```bash
cd ~
git clone /mnt/c/Users/Serg/Resilient-Core-Trading
cd Resilient-Core-Trading
git status && ls deploy/laptop/
bash deploy/laptop/check-prereqs.sh
```

Локальный клон из `/mnt/c/...` не требует сети и создаёт нормальный репозиторий в ext4-каталоге
`~/Resilient-Core-Trading` (быстрее, чем работа напрямую из /mnt/c). Docker после этого
продолжает работать через Docker Desktop.

3. Дальше по инструкции `START-HERE.md`, шаги E-G (registration token и
   `./deploy/laptop/runner-bootstrap.sh ...`).

### Если нет даже Git на Windows

Скачайте в браузере архив
`https://github.com/SergeyGer/Resilient-Core-Trading/archive/refs/heads/main.zip`,
распакуйте в `C:\Users\Serg\Resilient-Core-Trading`, затем в WSL:

```bash
cd ~
cp -r /mnt/c/Users/Serg/Resilient-Core-Trading .
cd Resilient-Core-Trading
git init -q && git add -A && git -c user.name=local -c user.email=local@local commit -qm "local snapshot"
bash deploy/laptop/check-prereqs.sh
```

Это последний вариант: в evidence не будет настоящего `git_sha` кандидата, поэтому для
сертификационных прогонов он не годится, но для проверки окружения и регистрации runner - да.

## После исправления сети

```bash
cd ~/Resilient-Core-Trading
git pull --ff-only          # только для варианта A/B/C
bash deploy/laptop/check-prereqs.sh
```

Затем шаги E-G из `START-HERE.md` (registration token и регистрация runner).

## Почему Docker работал, а git нет

Docker Desktop выполняет движок и скачивание образов на стороне Windows-хоста; терминал WSL только
отдаёт команды по локальному сокету. Поэтому `docker version` может работать при полностью
сломанном интернете внутри WSL. Сеть WSL проверяется именно `curl`/`getent` из шага 1.
