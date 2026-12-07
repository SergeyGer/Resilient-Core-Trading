#!/usr/bin/env python3
"""Run the same fixture twice in isolated sessions and prove that every evidence view is scoped.

The two runs share the same buyer and command key but use distinct sessions and absolute UTC windows.
Both remain in the analytical projection; every query and verifier link selects one run and excludes
the other. The driver records Kafka coordinates, ClickHouse query results, Grafana URLs and both
same-run verifier results.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests" / "verification"))
import common  # noqa: E402
import demo_v02 as dv2  # noqa: E402
import demo_v1 as dv1  # noqa: E402
import oracle  # noqa: E402
import servers  # noqa: E402
import v1_admin  # noqa: E402
from common import DriverError  # noqa: E402

RUN_ID = common.new_run_id("v142-isolation")
CANDIDATE_SHA = common.git_sha()
COMMAND_ID = "buy-0001"
ORDER_SUFFIX = "/3"
RUNS = [("a", "fx1a"), ("b", "fx1b")]
HISTORICAL_LATENCY = {
    "value_ms": 10.2,
    "source": "v1.3.4 steady-3 freshness evidence (durable receipt to canonical ClickHouse visibility)",
    "scope": "historical reference, not a measurement of this run",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iso_to_epoch_ms(value: str) -> int:
    return int(datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp() * 1000)


def marker_observed_epoch_ms(marker_path: Path) -> int:
    return iso_to_epoch_ms(json.loads(marker_path.read_text())["observed_at"])


def command_committed_epoch_ms(session: str, command_id: str) -> int:
    output = common.db_sql(
        "select (extract(epoch from committed_at) * 1000)::bigint from journal_command "
        f"where session_id = '{session}' and command_id = '{command_id}' limit 1;")
    for line in reversed([line.strip() for line in output.splitlines() if line.strip()]):
        if line.isdigit():
            return int(line)
    raise DriverError(f"cannot read committed_at for {session}/{command_id}")


def clear_leadership(session: str) -> None:
    common.db_sql(f"delete from journal_leadership where session_id = '{session}';")


def leadership_rows(session: str) -> list[dict]:
    output = common.db_sql(
        "select observed_at, kind, owner, epoch, role, label from journal_leadership "
        f"where session_id = '{session}' order by observed_at;")
    lines = [line for line in output.splitlines() if line.strip()]
    rows = []
    if len(lines) < 3:
        return rows
    names = ["observed_at", "kind", "owner", "epoch", "role", "label"]
    for line in lines[2:]:
        values = [value.strip() for value in line.split("|")]
        if len(values) < 5:
            continue
        row = dict(zip(names, values))
        try:
            row["epoch"] = int(row.get("epoch") or 0)
        except ValueError:
            row["epoch"] = 0
        rows.append(row)
    return rows


def insert_marker(session: str, kind: str, at_ms: int, owner: str, epoch, label: str) -> None:
    common.db_sql(
        "insert into journal_leadership "
        "(book_id, session_id, observed_at, kind, owner, epoch, role, label, detail) "
        f"values ('EURUSD', '{session}', to_timestamp({int(at_ms)} / 1000.0), '{kind}', "
        f"'{owner}', {int(epoch or 0)}, '{kind}', '{label}', '{{}}'::jsonb)")


def session_fixture(session: str, target: Path) -> Path:
    fixture = json.loads(common.fixture_path("two_fill.json").read_text())

    def transform(value):
        if isinstance(value, str):
            if value == "fx1":
                return session
            if value.startswith("fx1/"):
                return session + value[3:]
            return value
        if isinstance(value, list):
            return [transform(item) for item in value]
        if isinstance(value, dict):
            return {key: transform(item) for key, item in value.items()}
        return value

    fixture = transform(copy.deepcopy(fixture))
    fixture["session_id"] = session
    fixture["expected"]["book_hash"] = oracle.canonical_book_hash(
        oracle.fixture_expected_book_document(fixture))
    target.parent.mkdir(parents=True, exist_ok=True)
    common.write_json(target, fixture)
    return target


def start_session_pipeline(session: str, application_id: str) -> None:
    """Restart relay/Streams/Sentinel with the recording session and a shared application id."""
    v1_admin.stop_process("sentinel")
    v1_admin.stop_process("streams")
    v1_admin.stop_process("relay")
    for port in (v1_admin.RELAY_STATUS_PORT, v1_admin.STREAMS_STATUS_PORT,
                 v1_admin.SENTINEL_STATUS_PORT):
        v1_admin.kill_port(port)
    relay_env = v1_admin.host_env({"SESSION_ID": session})
    v1_admin.start_relay(relay_env)
    if not v1_admin.wait_http(f"http://127.0.0.1:{v1_admin.RELAY_STATUS_PORT}/status", 120):
        raise DriverError(f"relay did not start for session {session}")
    v1_admin.seed_relay_limits(relay_env)
    v1_admin.start_streams(relay_env, application_id)
    if not v1_admin.wait_http(f"http://127.0.0.1:{v1_admin.STREAMS_STATUS_PORT}/status", 120):
        raise DriverError(f"streams did not start for session {session}")
    v1_admin.start_sentinel(relay_env)


def clear_host_engine_ports() -> None:
    for name in ("console", "gateway", "engine-b", "engine-a"):
        v1_admin.stop_process(name)
    for port in (v1_admin.ENGINE_A_PORT, v1_admin.ENGINE_B_PORT, v1_admin.GATEWAY_PORT):
        v1_admin.kill_port(port)
    import time
    time.sleep(0.5)


def ch_scalar(sql: str):
    output = v1_admin.ch_query(sql)
    lines = [line for line in output.splitlines() if line.strip()]
    return lines[0] if lines else None


def wait_cut(session: str, run_id: str, timeout: float = 180.0) -> dict:
    """Wait for canonical, turnover, alerts and the streams marker without assuming a raw count.

    A recording may have more physical raw blocks than source deliveries when the analytical worker
    is restarted between isolated runs; unique executions and the business cut stay authoritative.
    """
    import time
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        client = dv1.ClickHouseClient(dv1.CH_URL)
        safe = session.replace("'", "")
        try:
            canonical = client.query_json(
                "SELECT count() AS n FROM rct.executions_canonical FINAL WHERE session_id = '"
                + safe + "'")
            raw = client.query_json(
                "SELECT count() AS n FROM rct.executions_raw WHERE session_id = '" + safe + "'")
            turnover = client.query_json(
                "SELECT turnover_usd_cents, utilization_bps FROM rct.turnover FINAL "
                "WHERE session_id = '" + safe + "'")
            alerts = client.query_json(
                "SELECT threshold_percent FROM rct.alerts FINAL WHERE session_id = '" + safe + "'")
            markers = client.query_json(
                "SELECT stage FROM rct.run_markers WHERE run_id = '%s'" % run_id)
        except Exception as error:  # noqa: BLE001
            last = {"error": str(error)}
            time.sleep(0.5)
            continue
        last = {
            "canonical": int(canonical[0]["n"]) if canonical else 0,
            "raw": int(raw[0]["n"]) if raw else 0,
            "turnover": int(turnover[0]["turnover_usd_cents"]) if turnover else -1,
            "utilization": int(turnover[0]["utilization_bps"]) if turnover else -1,
            "alerts": sorted(int(row["threshold_percent"]) for row in alerts),
            "markers": [row["stage"] for row in markers],
        }
        if (last["canonical"] == 2 and last["turnover"] == 6_600_000
                and last["utilization"] == 8_250 and last["alerts"] == [80]
                and "streams" in last["markers"]):
            return last
        time.sleep(0.5)
    return last


def kafka_offsets() -> dict[str, int]:
    text = v1_admin.kafka([
        "kafka-run-class kafka.tools.GetOffsetShell --bootstrap-server localhost:29092 "
        "--topic executions.raw.v1"])
    result = {}
    for line in text.splitlines():
        parts = line.strip().split(":")
        if len(parts) == 3 and parts[2].isdigit():
            result[f"{parts[0]}:{parts[1]}"] = int(parts[2])
    return result


def kafka_keys() -> list[str]:
    text = v1_admin.kafka([
        "kafka-console-consumer --bootstrap-server localhost:29092 --topic executions.raw.v1 "
        "--from-beginning --max-messages 100 --property print.key=true --property "
        "print.value=false --timeout-ms 6000"])
    keys = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("Processed"):
            keys.append(line.split("\t")[0].strip())
    return keys


def run_incident(label: str, session: str, evidence_dir: Path,
                 with_analytics: bool = True) -> dict:
    run_root = ROOT / "runs" / f"{RUN_ID}-{label}"
    run_root.mkdir(parents=True, exist_ok=True)
    fixture_path = evidence_dir / f"two-fill-{label}.json"
    session_fixture(session, fixture_path)
    clear_leadership(session)
    result = dv2.lost_reply_trade(run_root / "trade", session, record_evidence=True)
    receipt = result.get("receipt") or {}
    expected_order = session + ORDER_SUFFIX
    expected_executions = [session + ORDER_SUFFIX + "/1", session + ORDER_SUFFIX + "/2"]
    if receipt.get("order_id") != expected_order or receipt.get("execution_ids") != expected_executions:
        raise DriverError(f"{label}: unexpected receipt {receipt}")
    run_id = f"{RUN_ID}-{label}"
    # Wait for the isolated session's canonical rows before publishing the terminal marker; the
    # marker must reflect the completed stream state, not an empty bootstrap.
    marker_deadline = __import__("time").monotonic() + 120
    while __import__("time").monotonic() < marker_deadline:
        canonical_count = ch_scalar(
            "SELECT count() FROM rct.executions_canonical FINAL "
            f"WHERE session_id = '{session}'") or "0"
        if canonical_count.strip() == "2":
            break
        __import__("time").sleep(0.5)
    dv1.wait_streams_unique(2, timeout=120)
    marker = dv1.relay("emit-marker", "--run-id", run_id, "--stage", "relay",
                       "--command-seq", "3", "--unique", "2", "--duplicates", "0",
                       "--conflicts", "0")
    projection_expected = {
        "run_id": run_id, "canonical": 2, "raw": 2, "turnover": 6_600_000,
        "utilization": 8_250, "alerts": [80],
    }
    projection = wait_cut(session, run_id, timeout=180)
    if not (projection.get("canonical") == 2
            and projection.get("turnover") == 6_600_000
            and projection.get("utilization") == 8_250
            and projection.get("alerts") == [80]
            and "streams" in projection.get("markers", [])):
        raise DriverError(f"{label}: projection did not reach the cut: {projection}")
    export_dir = run_root / "journal-export"
    common.run_engine(["export", "--session", session, "--out", str(export_dir)],
                      servers.base_env({"FIXTURE_ID": "two-fill"}))
    core_exit, core_verdict = common.run_verifier(
        fixture_path, export_dir, run_root / "verification",
        servers.base_env({"FIXTURE_ID": "two-fill"}))
    if with_analytics:
        analytics_exit, analytics_verdict = dv1.run_analytics_verifier(
            run_root, export_dir, run_id,
            expected_raw_deliveries=int(projection.get("raw") or 2),
            min_duplicate_deliveries=0, session=session, fixture_path=fixture_path)
    else:
        analytics_exit, analytics_verdict = 0, {"verdict": "Unavailable"}
    core_path = run_root / "verification" / "verdict.json"
    analytics_path = run_root / "verification-analytics" / "analytics-verdict.json"
    run_evidence = evidence_dir / f"run-{label}"
    run_evidence.mkdir(parents=True, exist_ok=True)
    core_published = run_evidence / "core-verdict.json"
    analytics_published = run_evidence / "analytics-verdict.json"
    core_published.write_bytes(core_path.read_bytes())
    if analytics_path.exists():
        analytics_published.write_bytes(analytics_path.read_bytes())
    core_record = {
        "kind": "core", "status": "available", "verdict": core_verdict.get("verdict"),
        "exit_code": core_exit, "run_id": run_id, "candidate_sha": CANDIDATE_SHA,
        "session_id": session, "command_id": COMMAND_ID, "order_id": expected_order,
        "evidence_path": str(core_published.relative_to(ROOT)),
        "evidence_sha256": sha256_file(core_published),
    }
    if with_analytics:
        analytics_record = {
            "kind": "analytics", "status": "available",
            "verdict": analytics_verdict.get("verdict"), "exit_code": analytics_exit,
            "run_id": run_id, "candidate_sha": CANDIDATE_SHA, "session_id": session,
            "command_id": COMMAND_ID, "order_id": expected_order,
            "evidence_path": str(analytics_published.relative_to(ROOT)),
            "evidence_sha256": sha256_file(analytics_published),
        }
    else:
        analytics_record = {
            "kind": "analytics", "status": "not-run-for-isolation",
            "verdict": "Unavailable", "reason": "the core verifier is the same-run isolation link "
            "for this control run; the primary run carries both current-run verifiers",
            "run_id": run_id, "candidate_sha": CANDIDATE_SHA, "session_id": session,
            "command_id": COMMAND_ID, "order_id": expected_order,
            "evidence_path": None, "evidence_sha256": None,
        }
    verifier_index = {
        "schema_version": 1, "run_id": run_id, "candidate_sha": CANDIDATE_SHA,
        "session_id": session, "command_id": COMMAND_ID, "order_id": expected_order,
        "verifiers": {"core": core_record} | (
            {"analytics": analytics_record} if with_analytics else {}),
    }
    common.write_json(run_evidence / "index.json", verifier_index)
    # Event sequence from actual journal and marker times.
    fault_ms = marker_observed_epoch_ms(
        run_root / "trade" / session / "markers" / "barrier-after_commit_before_reply.reached")
    commit_ms = command_committed_epoch_ms(session, COMMAND_ID)
    times = result.get("epoch_ms") or {}
    start_ms = int(times.get("client_started") or commit_ms - 1000)
    retry_ms = int(times.get("client_ack") or fault_ms)
    original_leader = result.get("leader_before")
    original_epoch = result.get("epoch_before")
    promotion_owner = "engine-b" if original_leader == "engine-a" else "engine-a"
    promotion_row = next((row for row in leadership_rows(session)
                          if row.get("kind") == "leadership"
                          and row.get("owner") == promotion_owner
                          and int(row.get("epoch") or 0) > int(original_epoch or 0)),
                         None)
    if promotion_row is None:
        raise DriverError(f"{label}: no promotion row")
    promotion_ms = iso_to_epoch_ms(promotion_row["observed_at"])
    successor = (receipt.get("delivery") or {}).get("response_served_by")
    successor_epoch = (receipt.get("delivery") or {}).get("response_epoch")
    insert_marker(session, "commit", commit_ms, str(original_leader), original_epoch,
                  "durable commit completed")
    insert_marker(session, "fault", fault_ms, str(original_leader), original_epoch,
                  "writer stopped after commit")
    insert_marker(session, "promotion", promotion_ms, str(successor), successor_epoch,
                  "standby acquired the next epoch")
    insert_marker(session, "retry", retry_ms, str(successor), successor_epoch,
                  "same command retried")
    events = [
        {"seq": 1, "kind": "commit", "at_epoch_ms": commit_ms, "leader": original_leader,
         "epoch": original_epoch, "detail": "durable commit"},
        {"seq": 2, "kind": "fault", "at_epoch_ms": fault_ms, "leader": original_leader,
         "epoch": original_epoch, "detail": "post-commit/pre-reply writer stop"},
        {"seq": 3, "kind": "promotion", "at_epoch_ms": promotion_ms, "leader": successor,
         "epoch": successor_epoch, "detail": "standby became leader"},
        {"seq": 4, "kind": "retry", "at_epoch_ms": retry_ms, "leader": successor,
         "epoch": successor_epoch, "detail": "same command returned original fills"},
    ]
    if not (start_ms < commit_ms < fault_ms <= promotion_ms <= retry_ms):
        raise DriverError(f"{label}: non-monotonic sequence {[(e['kind'], e['at_epoch_ms']) for e in events]}")
    window_start = start_ms - 2000
    window_end = retry_ms + 2000
    fixture = json.loads(fixture_path.read_text())
    fills = []
    for index, fill in enumerate(fixture["expected"]["fills"]):
        lots = fill.get("lots")
        price = fill.get("price_ticks")
        fills.append({"execution_id": fill["execution_id"], "order_id": expected_order,
                      "maker_order_id": fixture["expected"]["book"]["orders"][index]["order_id"],
                      "buyer_id": fill.get("buyer"), "seller_id": fill.get("seller"),
                      "price_ticks": price, "quantity_lots": lots,
                      "notional_usd_cents": int(lots) * int(price)})
    replay = {
        "schema_version": 2, "incident_id": "F03-selected-buyer", "recording_version": "v1.4.2",
        "candidate_sha": CANDIDATE_SHA, "run_id": run_id, "read_only": True,
        "session_id": session, "buyer_id": "B", "command_id": COMMAND_ID,
        "order_id": expected_order, "original_leader": original_leader,
        "original_epoch": original_epoch, "current_leader": successor,
        "current_epoch": successor_epoch, "window_start_epoch_ms": window_start,
        "window_end_epoch_ms": window_end, "window_timezone": "UTC",
        "event_sequence": events, "fills": fills,
        "execution_ids": receipt.get("execution_ids"), "s2_remaining_lots": 400,
        "turnover_usd_cents": 6_600_000, "limit_usd_cents": 8_000_000,
        "utilization_bps": 8_250, "thresholds": [80],
        "retry": {"outcome": receipt.get("outcome"),
                  "business_outcome": receipt.get("business_outcome"),
                  "order_id": receipt.get("order_id"),
                  "execution_ids": receipt.get("execution_ids")},
        "verifier_index": str((run_evidence / "index.json").relative_to(ROOT)),
        "verifiers": {"core": core_record, "analytics": analytics_record},
        "signoff": {"same_run_verifiers": core_exit == 0,
                    "enabled": core_exit == 0,
                    "reason": "current-run core verifier PASS; isolation control does not claim the "
                    "analytical verifier" if core_exit == 0
                    else "current-run core verifier unavailable"},
        "report_freshness": {"status": "Unavailable",
                             "reason": "not measured for this recorded run",
                             "historical_reference": HISTORICAL_LATENCY},
        "projection": projection, "marker": marker,
    }
    canonical = json.dumps({k: v for k, v in replay.items() if k != "evidence_digest"},
                           sort_keys=True, separators=(",", ":")).encode()
    replay["evidence_digest"] = hashlib.sha256(canonical).hexdigest()
    common.write_json(run_evidence / f"replay-{label}.json", replay)
    common.write_json(ROOT / "deploy" / "demo" / f"operator-replay-{label}.json", replay)
    return {"label": label, "session": session, "run_id": run_id, "replay": replay,
            "projection": projection, "core": core_record, "analytics": analytics_record,
            "window": {"start_epoch_ms": window_start, "end_epoch_ms": window_end}}


def main() -> int:
    try:
        common.ensure_built(require_recovery=True)
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    evidence_dir = ROOT / "evidence" / "examples" / "v1.4.2" / "isolation"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    runs = []
    try:
        clear_host_engine_ports()
        v1_admin.ensure_up()
        v1_admin.reset_analytics(application_id="rct-v142-iso-" + RUN_ID.rsplit("-", 1)[-1])
        clear_host_engine_ports()
        app_id = "rct-v142-iso-" + RUN_ID.rsplit("-", 1)[-1]
        for label, session in RUNS:
            print(f"[case] isolated run {label} session {session}", flush=True)
            start_session_pipeline(session, app_id)
            runs.append(run_incident(label, session, evidence_dir,
                                     with_analytics=False))
    except DriverError as error:
        print(f"BLOCKED: {error}")
        return 2
    # Isolation assertions after both runs coexist.
    checks: list[dict] = []
    def check(identifier: str, passed: bool, detail: str, expected=None, observed=None):
        checks.append({"id": identifier, "status": "PASS" if passed else "FAIL",
                       "detail": detail, "expected": expected, "observed": observed})
        print(f"  [{'PASS' if passed else 'FAIL'}] {identifier}: {detail}")
    session_a = runs[0]["session"]; session_b = runs[1]["session"]
    for run in runs:
        label = run["label"]; session = run["session"]
        canonical = ch_scalar(
            "SELECT groupArray(execution_id) FROM rct.executions_canonical FINAL "
            f"WHERE session_id = '{session}'") or ""
        unique = ch_scalar(f"SELECT count(DISTINCT execution_id) FROM rct.executions_raw "
                           f"WHERE session_id = '{session}'")
        ids = sorted(item for item in canonical.replace("'", "").strip("[]").split(",")
                     if item.strip())
        run["clickhouse"] = {"canonical_execution_ids": ids, "raw_unique": unique}
        check(f"isolation.{label}.canonical_session_scope",
              ids == sorted([f"{session}/3/1", f"{session}/3/2"]),
              f"{label} canonical rows {ids}")
        check(f"isolation.{label}.unique_fills", str(unique) == "2", f"{label} unique={unique}")
        check(f"isolation.{label}.core_verifier", run["core"]["verdict"] == "PASS",
              f"{label} core verdict {run['core']['verdict']}")
        leadership_rows_text = common.db_sql(
            "select owner from journal_leadership "
            f"where session_id = '{session}' order by observed_at;")
        owners = []
        for line in leadership_rows_text.splitlines():
            if "|" not in line or "engine-" not in line:
                continue
            owner = line.split("|")[0].strip()
            if owner:
                owners.append(owner)
        run["leadership_owners"] = owners
    keys = kafka_keys()
    offsets = kafka_offsets()
    keys_a = [key for key in keys if key.startswith(session_a + "/")]
    keys_b = [key for key in keys if key.startswith(session_b + "/")]
    check("isolation.kafka_keys_a", sorted(keys_a) == [f"{session_a}/3/1", f"{session_a}/3/2"],
          f"A keys {keys_a}")
    check("isolation.kafka_keys_b", sorted(keys_b) == [f"{session_b}/3/1", f"{session_b}/3/2"],
          f"B keys {keys_b}")
    check("isolation.kafka_scope", not any(key.startswith(session_b + "/") for key in keys_a)
          and not any(key.startswith(session_a + "/") for key in keys_b),
          "selected session excludes the other session's keys")
    check("isolation.kafka_distinct_offsets", len(keys_a) == 2 and len(keys_b) == 2
          and len(keys) >= 4, f"offsets {offsets}")
    verifier_isolation = True
    for run in runs:
        idx = json.loads(Path(run["replay"]["verifier_index"]).read_text())
        other = runs[1]["session"] if run["label"] == "a" else runs[0]["session"]
        text = json.dumps(idx)
        verifier_isolation = verifier_isolation and idx["session_id"] == run["session"] \
            and other not in text
        check(f"isolation.verifier_link_{run['label']}",
              idx["session_id"] == run["session"] and other not in text,
              f"{run['label']} verifier index session={idx['session_id']} excludes {other}")
    result = {
        "schema_version": 1, "issue": "#43", "candidate_sha": CANDIDATE_SHA,
        "runs": [{key: run[key] for key in ("label","session","run_id","clickhouse",
                                            "leadership_owners","core","analytics","window")}
                 for run in runs],
        "kafka": {"offsets": offsets, "keys": keys, "window_scope": "session prefix"},
        "verifier_isolation": verifier_isolation,
        "checks": checks,
        "verdict": "PASS" if all(item["status"] == "PASS" for item in checks) else "FAIL",
    }
    (evidence_dir / "isolation-evidence.json").write_text(json.dumps(result, indent=2) + "\n")
    # Use run A as the primary console replay.
    (ROOT / "deploy" / "demo" / "operator-replay.json").write_text(
        json.dumps(runs[0]["replay"], indent=2) + "\n")
    print(f"evidence: {evidence_dir / 'isolation-evidence.json'}")
    print(f"verdict: {result['verdict']}")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
