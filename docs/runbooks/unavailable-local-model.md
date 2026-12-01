# Runbook: Unavailable local model

**Applies to:** v2.0 and later (the offline incident assistant).

The assistant cannot answer, or answers only with the deterministic fallback. Trading,
post-trade notifications and verification are unaffected.

## Signal(s)

- The assistant returns `INSUFFICIENT_EVIDENCE` with missing signals, or a summary explicitly
  labelled as a deterministic fallback.
- The model service is not running, is crash-looping, or has been killed for memory pressure.
- A report request times out, so no initial or final report is issued within the expected window.
- Peak model service memory approaches the 12 GB gate limit, or the offline profile reports an
  outbound probe that unexpectedly succeeded.
- The v2 evidence directory is incomplete for an incident that has a closed evidence window.

## Read-only diagnostics

```bash
# 1. Is the model service present and healthy?
docker ps -a --format '{{.Names}} {{.Status}}' | grep -i model
curl -s http://127.0.0.1:11434/api/tags

# 2. Why did it stop, and how much memory does it use?
docker logs <model-container> --tail 200
docker stats --no-stream <model-container>

# 3. Which bundle and model digest are staged?
ls -l <bundle-dir>/models
sha256sum <bundle-dir>/models/*

# 4. What did the report actually claim, and which fields are missing?
cat <incident-dir>/report-initial.json
cat <incident-dir>/report-final.json

# 5. Is the runtime still isolated?
grep -R "network_mode\|internal" deploy/compose
docker exec <assistant-container> getent hosts example.com || echo "outbound denied"
```

## Supported recovery action

1. Keep trading and post-trade alerts running. The assistant is an optional extension; it has no
   trading responsibility and must not be on the execution path.
2. Publish the labelled deterministic summary if inference is unavailable, and keep the incident
   open. A labelled fallback is a valid outcome; an unlabelled guess is not.
3. Restart the model service from the staged bundle. Confirm the model digest matches the
   recorded digest before accepting reports from it.
4. If memory pressure caused the failure, reduce context length within the recorded token budget
   and free memory on the host. Do not reduce it below the configuration used to produce the
   release evidence without regenerating that evidence.
5. Do not enable outbound access, and do not substitute a hosted model. The local-only runtime is
   a project privacy decision and an acceptance condition.

## Proof that recovery succeeded

- The model health endpoint returns the staged model, and its digest matches the recorded digest.
- A warm incident produces a validated JSON report whose every evidence item resolves to a
  timestamped metric, log or trace, and the rendered Markdown adds no claim that is absent from
  the JSON.
- On the reference host, the initial report meets the AI02 percentile over warm cases, and the
  final report is issued within the documented window after the evidence window closes.
- Peak model service RSS stays at or below 12 GB, and the outbound probe remains denied while a
  complete incident still succeeds.
- Trading verdicts and the v1 acceptance checks are unchanged.

## Escalation and rollback

- If the model cannot start from the staged bundle, keep the labelled fallback summary, preserve
  the incident directory and escalate. Do not hand-edit a report to add a hypothesis or a
  citation.
- If the outbound probe succeeds, stop the assistant and treat the run as a failed AI03
  condition. Isolation is not adjustable at runtime.
- A new model, quantization or bundle requires regenerated AI01–AI03 evidence; it is not a
  rollback of the previous release's evidence.
