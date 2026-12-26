"""Inspect one immutable candidate and bind it to an accepted batch.
核验固定的候选版本，并把它与受检批次绑定。
"""

from pathlib import Path

from data_maintenance.contract import canonical_batch_digest
from data_maintenance.release_records import (
    POLICY, baseline, checked_candidate, digest, read, report_path, require, verify_report, write,
)
from scripts.snapshot_reader import load_active_artifact_manifest, sha256_file, within


def build_source_revision(*, root, tracked_inputs, batch=None):
    """Record declared files independently of the workstation path.
    只记录声明的输入，换工作目录后也可以核对同一份资料。
    """
    root = Path(root).resolve(strict=True)
    files = {}
    for item in tracked_inputs:
        path = within(root, item)
        files[Path(item).as_posix()] = sha256_file(path)
    require(files, "No source inputs were declared")
    manifest = {"trackedInputs": files}
    for name, relative in (("rulesDigest", POLICY), ("configDigest", "data/maintenance/maintenance-config.json")):
        path = within(root, relative)
        if path.is_file():
            manifest[name] = sha256_file(path)
    if batch is not None:
        manifest["batchDigest"] = canonical_batch_digest(batch)
    return {"schema": "source-revision@1", "sourceRevision": digest(manifest), **manifest}


def validate_artifacts(manifest):
    """List missing raw inputs before a candidate can be produced.
    列出制作候选版本前缺少的原始文件。
    """
    root = Path(manifest["root"]).resolve(strict=True)
    required = manifest["requiredArtifacts"]
    missing = []
    for name in required:
        path = within(root, name)
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(name)
    verdict = "missing_artifacts" if missing else ("ok" if required else "no_declared_artifacts")
    return {"schema": "artifact-validation@1", "ok": verdict == "ok",
            "verdict": verdict, "required": required, "missing": missing}


def plan_install(root, candidate, batch_id):
    """Bind an unchanged candidate to its actual installation baseline.
    按目录内的真实基线登记试装计划。
    """
    require(isinstance(batch_id, str) and batch_id.strip(), "Missing batch identity")
    checked_candidate(root, candidate)
    plan = {
        "batchId": batch_id, "candidateDigest": candidate["candidateDigest"],
        "candidateSnapshotId": candidate["snapshotId"], "conflicts": [],
        "baseline": baseline(load_active_artifact_manifest(Path(root))),
    }
    return {**plan, "batchDigest": digest(plan)}


def _check_plan(plan, report):
    candidate = report["candidateManifest"]
    require(not plan.get("conflicts"), "Batch has unresolved conflicts")
    require(plan.get("batchId") and plan.get("batchDigest"), "Batch identity required")
    require(report["planDigest"] == digest(plan), "Acceptance was issued for another batch")
    if "candidateDigest" in plan:
        require(plan["candidateDigest"] == candidate["candidateDigest"]
                and plan["candidateSnapshotId"] == candidate["snapshotId"], "Unexpected candidate")
        require(plan["batchDigest"] == digest({k: v for k, v in plan.items() if k != "batchDigest"}),
                "Installation plan has changed")
    elif "batch" in plan:
        require(plan["batch"]["batchId"] == plan["batchId"]
                and canonical_batch_digest(plan["batch"]) == plan["batchDigest"], "Batch has changed")
        require(plan["baseline"] and plan["batch"]["expectedActiveSnapshotId"] == plan["baseline"]["snapshotId"],
                "Batch targets a different baseline")
        require(all(plan[name] == report["identity"][name] for name in ("rulesDigest", "configDigest")),
                "Batch rules or configuration changed")
    else:
        raise ValueError("Use a maintenance batch or installation plan")


def prepare_batch(*, root, config, plan, staging_dir, acceptance=None):
    """Reference the checked generation directly, without a second copy.
    凭据直接引用受检版本，避免再次复制整套资料。
    """
    root = Path(root).resolve(strict=True)
    stage = Path(staging_dir).resolve()
    require(stage != root, "An isolated staging directory is required")
    output = report_path(root, stage / "prepared-receipt.json")
    report = read(stage / "acceptance.json") if acceptance is None else acceptance
    candidate = report["candidateManifest"]
    approval = verify_report(root, config, candidate, report)
    current = baseline(load_active_artifact_manifest(root))
    require("baseline" in plan and plan["baseline"] == current, "Stale or missing baseline")
    _check_plan(plan, report)
    receipt = {
        "schema": "prepared-receipt@2", "state": "prepared",
        "plan": plan, "acceptance": report, "acceptanceDigest": approval,
        "candidateSnapshotId": candidate["snapshotId"], "candidateDigest": candidate["candidateDigest"],
        "batchId": plan["batchId"], "batchDigest": plan["batchDigest"],
        "verification": {"ok": True, "checks": report["checks"]},
    }
    write(output, receipt)
    return receipt


def verify_prepared(receipt, *, root, config):
    require(receipt["schema"] == "prepared-receipt@2" and receipt["state"] == "prepared",
            "A verified receipt is required")
    report = receipt["acceptance"]
    candidate = report["candidateManifest"]
    plan = receipt["plan"]
    _check_plan(plan, report)
    require(all(receipt[k] == plan[k] for k in ("batchId", "batchDigest"))
            and receipt["candidateSnapshotId"] == candidate["snapshotId"]
            and receipt["candidateDigest"] == candidate["candidateDigest"]
            and receipt["verification"] == {"ok": True, "checks": report["checks"]},
            "Prepared receipt failed its binding check")
    require(verify_report(root, config, candidate, report) == receipt["acceptanceDigest"],
            "Acceptance digest does not match the checked candidate")
    return candidate
