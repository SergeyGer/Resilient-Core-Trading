# Security policy

## Supported versions

Security fixes are shipped for the latest tagged release line. Older tags are kept for
reproduction of historical evidence but are not maintained.

| Version | Supported |
| --- | --- |
| v0.1.x | Yes, while it is the latest release |
| Earlier tags | Repro only |

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability. Use GitHub private vulnerability
reporting on this repository (Security tab → Report a vulnerability) or contact the owner
directly. Include the affected component, a reproduction, and the impact you expect.

The project is a demonstrator that uses synthetic market data, synthetic identities and
locally issued test credentials. Never attach real credentials, personal data or production
market data to a report.

## Repository security controls

| Control | Configuration |
| --- | --- |
| Dependabot alerts | Enabled |
| Dependabot security updates | Enabled |
| Dependabot version updates | `.github/dependabot.yml` |
| Secret scanning | Enabled |
| Secret scanning push protection | Enabled |
| Main branch protection | Required status checks, review and no force pushes |
| Workflow permissions | Least privilege, pinned third-party actions |

Security changes are documented as issues and, where a decision is architectural, as an ADR
in `docs/adr/`.
