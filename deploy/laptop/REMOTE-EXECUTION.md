# Remote heavy-execution architecture for the 64 GiB Windows 11 laptop

The VPS stays the **control plane** (agent, Git, light builds, documentation, issue updates). The
laptop becomes the **heavy-compute plane**: certification, fault matrix, ML gates, assistant gate,
long acceptance runs and model work. The two planes communicate through GitHub, so no inbound port
has to be opened on the laptop.

## Recommended path: self-hosted GitHub Actions runner on the laptop (WSL2)

```
laptop (Windows 11)
└─ WSL2 Ubuntu 24.04, 48 GiB, 12 vCPU          GitHub
   ├─ /home/rct/actions-runner  ──outbound──▶  Actions service (long poll)
   ├─ clone of the repository                    │
   ├─ Docker Desktop (WSL2 backend)              │
   └─ runs/certify-*, runs/ml-v1-*, ...  ──artifact upload──▶  workflow run artifacts
```

- Jobs are dispatched from GitHub (`workflow_dispatch` or an authenticated API call made by the
  agent on the VPS) with labels `self-hosted, linux, x64, rct-perf`.
- The runner polls GitHub outbound; the laptop needs no public IP, no port forwarding and no VPN.
- Results come back as workflow artifacts (`certify-evidence`, `host-report`, ML/AI archives) and as
  the workflow log; the agent reads them through the GitHub API, exactly like the hosted CI jobs.
- The repository should keep heavy workflows restricted to `workflow_dispatch` and trusted branches:
  a self-hosted runner must never execute untrusted fork pull-request code.

## Laptop disk and memory layout (4 TB, 64 GiB)

| Budget | Size | Notes |
| --- | --- | --- |
| WSL2 VHDX (Linux) | 300-500 GiB | ext4, NVMe-backed, Docker images and workspace inside |
| Certification archives | up to 200 GiB | `runs/certify-*`, `runs/ml-v1-*`, `runs/v2-gate-*`; prune to the latest 20 |
| Docker images and build cache | up to 150 GiB | pruned by `docker system prune` after each heavy campaign |
| Local models | up to 100 GiB | Ollama `qwen2.5:7b-instruct` + `nomic-embed-text`; stored outside the repo |
| Remaining disk | ~3 TB | media, backups, unrelated work |

Memory follows `deploy/laptop/memory-budget.json` and `.wslconfig.example` (48 GiB to WSL2, 8 GiB
swap). The assistant profile and a v1 certification run are mutually exclusive.

## Bootstrap

1. Windows: install the latest WSL2 kernel and Ubuntu 24.04, copy `.wslconfig.example` to
   `%UserProfile%\.wslconfig`, `wsl --shutdown`, then restart. Install Docker Desktop with the WSL2
   backend and enable integration for the Ubuntu distribution.
2. WSL2: install JDK 21, Maven 3.9+, Python 3.12+, Git and `gh`; clone the repository.
3. Register the runner once (needs a repository registration token from
   Settings → Actions → Runners → New self-hosted runner):

   ```bash
   ./deploy/laptop/runner-bootstrap.sh <owner/repo> <registration-token>
   ```

   The script installs a dedicated `rct` user, downloads the pinned runner, registers it with the
   labels `rct-perf`, and installs/restarts the systemd service.
4. Verify from the VPS by dispatching the heavy workflow (the agent does this) or manually:

   ```bash
   gh workflow run heavy-certification.yml -f profile=performance
   gh run watch
   gh run download <run-id> -D /tmp/certify-evidence
   ```

## Optional interactive path: SSH

If interactive work is preferred, install Windows OpenSSH Server (or `sshd` inside WSL2), put both
machines on Tailscale/WireGuard, and use `ssh rct@laptop` from the VPS. This is optional: the
self-hosted runner already gives the agent everything it needs, with less attack surface than an
exposed SSH port. Never expose SSH directly to the public internet.

## Scheduling and safety

- Run heavy jobs only on AC power with the Windows power profile set to Best Performance; record the
  profile in the run notes.
- Do not start a certification while the assistant/ollama profile is loaded; the certification
  driver's memory guard refuses runs with less than 3.5 GiB available.
- Keep at most one heavy campaign at a time (workflow `concurrency: rct-heavy`).
- After each campaign, upload artifacts and prune old run directories/images on the laptop.
- Keep the runner and runner token rotation on the operator's checklist; an idle self-hosted runner
  can execute whatever the repository dispatches, so protect the default branch as configured
  (required review, linear history, no force push).

## Windows 11 quick start

See [`WINDOWS-QUICKSTART.md`](WINDOWS-QUICKSTART.md) for the exact PowerShell/WSL2 steps, including the
reported `No such file or directory` error when the script is started from a Windows shell or from
outside the repository clone.

## Начните здесь

Пошаговая инструкция с двумя оболочками (PowerShell и Ubuntu/WSL), проверкой окружения и траблшутингом: [`START-HERE.md`](START-HERE.md).
