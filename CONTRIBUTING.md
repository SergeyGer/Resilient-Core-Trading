# Contributing

This repository is the reference implementation of the Resilient Core Trading demonstrator.
Work is tracked as GitHub issues; each issue names the affected contract, the test IDs it
satisfies and the evidence expected at completion.

## Workflow

1. Pick or open an issue. Every work item starts with a failing test (a verification fixture,
   a unit test or an acceptance check) committed before the production path.
2. Keep changes scoped to the components the issue names. Update the shared contracts
   (`contracts/`, `fixtures/`, `docs/wiki/`) in the same change as the code that depends on them.
3. Run the local gate before pushing:

   ```bash
   make test
   make verify
   ```

4. Reference the issue in the commit body. A release is tagged only after its gate in
   `docs/releases/` passes.

## Commit messages

Use imperative mood with a scoped prefix, for example `core: add snapshot checksum replay`.
Keep the subject under 72 characters and explain the evidence in the body when behaviour
changes.

## Documentation rules

- All repository documentation, issues, wiki pages and release notes are written in English.
- Documentation describes behaviour and commands, not "today" or "recently". Do not put
  current dates into wiki pages, issues or commit messages; run evidence carries its own
  observed timestamps.
- The editable source of the Wiki is `docs/wiki/`. Publish it to the repository Wiki with
  the documented sync script; do not edit the Wiki directly.

## Code style

- Java 21, Maven, JUnit 5. Persist integer price ticks and quantity lots; never use
  floating-point for money or quantities.
- Python tools and the verifier use the standard library only so reviewers can run them
  without extra installation.
- CI enforces formatting, static analysis, unit/property tests, schema compatibility and a
  deliberately failing verification fixture.

## Security

Never commit `.git-token`, `.env` files, private keys or real credentials. Report suspected
vulnerabilities through the process in `SECURITY.md`.
