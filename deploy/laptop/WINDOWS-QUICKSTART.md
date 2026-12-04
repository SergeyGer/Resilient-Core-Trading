# Windows 11 quick start (64 GiB laptop)

The certification jobs are Linux jobs: they use bash, `make`, Maven and the Linux containers of the
core profile. On Windows 11 the supported execution environment is **WSL2 with Ubuntu 24.04**, and the
GitHub Actions runner runs inside that Ubuntu distribution. A native Windows shell (UCRT64/MSYS2/Git
Bash) cannot run the bootstrap script - it needs `apt` and `systemd`.

## Step 1 - install WSL2 Ubuntu (PowerShell as administrator, once)

```powershell
wsl --install -d Ubuntu-24.04
# after the first launch creates your Linux user:
wsl --update
```

Allow the Ubuntu distribution to use 48 GiB and 12 vCPUs: copy
[`.wslconfig.example`](.wslconfig.example) to `%UserProfile%\.wslconfig`, then:

```powershell
wsl --shutdown
```

Optional but recommended for a persistent runner service: inside Ubuntu add `/etc/wsl.conf`:

```ini
[boot]
systemd=true
```

then `wsl --shutdown` and reopen Ubuntu.

## Step 2 - Docker Desktop

Install Docker Desktop for Windows and enable **Settings -> Resources -> WSL integration -> Ubuntu
24.04**. Verify inside Ubuntu:

```bash
docker version
docker compose version
```

## Step 3 - clone the repository and register the runner

Get a **registration token** (not a personal access token) from
GitHub: `Settings -> Actions -> Runners -> New self-hosted runner`; the token is shown in the
"Configure" section and expires after about an hour. Then inside the Ubuntu shell:

```bash
sudo apt-get update
sudo apt-get install -y git
git clone https://github.com/SergeyGer/Resilient-Core-Trading.git
cd Resilient-Core-Trading
./deploy/laptop/runner-bootstrap.sh SergeyGer/Resilient-Core-Trading <REGISTRATION_TOKEN>
```

Replace `<REGISTRATION_TOKEN>` with the value from GitHub. The script installs JDK 21, Maven and
Python if missing, registers the runner with labels `rct-perf`, and starts it as a service when
systemd is available (otherwise in the background with a log file).

## Step 4 - verify the runner

GitHub: `Settings -> Actions -> Runners` must show an idle runner named `rct-performance-runner` with the
label `rct-perf`. Then either dispatch the campaign from the laptop:

```bash
gh workflow run heavy-certification.yml -f profile=performance
gh run watch
gh run download <run-id> -D ~/certify-evidence
```

or let the agent dispatch it: the agent posts the workflow dispatch through the GitHub API and reads
the uploaded artifacts.

## Troubleshooting the reported error

```
user@host UCRT64 ~
$ ./deploy/laptop/runner-bootstrap.sh ...
bash: ./deploy/laptop/runner-bootstrap.sh: No such file or directory
```

Two causes:

1. The current directory is `~` (the home directory), not the repository clone. Even after installing
   WSL2 you must `git clone` first and run the script from the clone (as in Step 3).
2. The UCRT64/MSYS2 shell is a Windows shell, not Ubuntu. Run the commands in the Ubuntu terminal, not
   in UCRT64. The script now detects this and prints the WSL installation instructions instead of a
   confusing path error.

The script resolves its own location, so running it from the repository root, its own directory or an
absolute path all work once you are inside Ubuntu:

```bash
/path/to/Resilient-Core-Trading/deploy/laptop/runner-bootstrap.sh SergeyGer/Resilient-Core-Trading <TOKEN>
```

## Power and hygiene

- Laptop on AC power, Windows power profile "Best performance" during a campaign.
- One heavy campaign at a time (the workflow has `concurrency: rct-heavy`).
- Do not run the assistant/ollama profile during a certification campaign.
- Rotate/remove the runner in GitHub Settings after a campaign if the laptop leaves the network.

## Начните здесь

Пошаговая инструкция с двумя оболочками (PowerShell и Ubuntu/WSL), проверкой окружения и траблшутингом: [`START-HERE.md`](START-HERE.md).
