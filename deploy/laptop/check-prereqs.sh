#!/usr/bin/env bash
# Read-only проверка окружения ноутбука перед регистрацией runner.
# Запускать в терминале Ubuntu (WSL2), из каталога репозитория: bash deploy/laptop/check-prereqs.sh
set -u
fail=0
check() {
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then
    echo "[ OK ] $name"
  else
    echo "[FAIL] $name -> $*"
    fail=$((fail + 1))
  fi
}

echo "== оболочка и хост"
echo "    uname: $(uname -sr)"
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) NATIVE_WINDOWS=1; echo "    режим: native Windows (MSYS2/Cygwin) - поддерживается" ;;
  *) NATIVE_WINDOWS=0
     if grep -qi microsoft /proc/version 2>/dev/null; then
       echo "    режим: WSL2 Ubuntu"
     else
       echo "    режим: native Linux"
     fi ;;
esac
if [ "$(id -u)" = "0" ]; then
  echo "[FAIL] вы root: runner нельзя регистрировать от root"; fail=$((fail + 1))
else
  echo "[ OK ] обычный пользователь: $(id -un)"
fi

echo "== ресурсы"
if [ "${NATIVE_WINDOWS:-0}" = "1" ]; then
  powershell.exe -NoProfile -Command '$m=(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory; $l=((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1KB); Write-Output ("    RAM: {0:N1} GiB (available {1:N1} GiB)" -f ($m/1GB), ($l/1GB)); Write-Output ("    CPU: {0} logical cores" -f [Environment]::ProcessorCount)' 2>/dev/null
else
  echo "    RAM: $(free -h | awk '/^Mem:/ {print $2}') (доступно $(free -h | awk '/^Mem:/ {print $7}'))"
  echo "    CPU: $(nproc) vCPU"
fi
echo "    диск в ~: $(df -h "$HOME" | awk 'NR==2 {print $2" всего, "$4" свободно"}')"

echo "== инструменты"
check "git" command -v git
check "curl" command -v curl
check "java (21+)" bash -c 'java -version 2>&1 | grep -qE "version \"(2[1-9]|[3-9][0-9])"'
check "mvn" command -v mvn
check "python3 (3.11+)" bash -c 'python3 -c "import sys; assert sys.version_info >= (3,11)"'
check "docker CLI" docker version --format '{{.Client.Version}}'
check "docker daemon" docker info
check "docker compose" docker compose version

echo "== каталоги"
for path in deploy/laptop deploy/compose scripts/certify.py; do
  if [ -e "$path" ]; then echo "[ OK ] $path"; else echo "[FAIL] $path отсутствует - запустите из каталога репозитория"; fail=$((fail + 1)); fi
done

echo ""
if [ "$fail" -eq 0 ]; then
  echo "Все проверки пройдены. Переходите к шагу 4 в deploy/laptop/START-HERE.md (получить registration token)."
  exit 0
fi
echo "Есть проблемы ($fail). Исправьте их по таблице в deploy/laptop/START-HERE.md и запустите проверку снова."
exit 2
