#!/usr/bin/env python3
"""Inspect changes and manage one installation through a single writer.
检查资料变更，并通过唯一的写入入口维护本地安装。
"""

import argparse
import json
from pathlib import Path
import sys


from data_maintenance import activation, changes, contract, preparation
from data_maintenance.release_records import POLICY, baseline, read, report_path, require, write
from routing.runtime_control import client_for_running_service
from scripts.snapshot_reader import load_active_artifact_manifest


def plan_change(args, config):
    store = changes.FileStore(args.root)
    current = baseline(load_active_artifact_manifest(args.root))
    batch = contract.validate_batch(read(args.batch))
    policy = args.root / POLICY
    summary = changes.compute_plan(batch, store=store, config=config,
                                   impact_rules=read(policy) if policy.is_file() else None)
    result = {
        "schema": f"data-change-{args.command}@1",
        "batchId": batch["batchId"], "batchDigest": summary.get("batchDigest"),
        "conflicts": summary.get("conflicts") or [], "generated": False,
        "counts": summary.get("counts"), "operations": len(batch["operations"]),
    }
    result["ok"] = not result["conflicts"]
    if args.command == "plan":
        require(current == baseline(load_active_artifact_manifest(args.root)), "Baseline changed during planning")
        intake = changes.receive_batch(batch, store=store)
        write(report_path(args.root, args.out), {**summary, "batch": batch, "baseline": current})
        result.update(out=str(args.out), recordState=intake["state"], idempotent=intake["idempotent"])
    return result


def inspect_batch(args):
    store = changes.FileStore(args.root)
    record = store.load_batch_record(args.batch_id)
    release = activation.batch_status(root=args.root, batch_id=args.batch_id)
    require(record or release, f"Unknown batch: {args.batch_id}")
    record = record or {}
    return {
        "schema": "data-change-inspect@1", "batchId": args.batch_id, "state": record.get("state"),
        "batchDigest": record.get("batchDigest"), "operations": record.get("operations") or [],
        "attempts": record.get("attempts") or [], "revokedObjects": store.load_revoked_objects(),
        "realActivePointer": store.load_active_snapshot_id(), "active": False, **release,
    }


def run(args, config):
    if args.command in {"validate", "plan"}:
        return plan_change(args, config)
    if args.command == "plan-install":
        plan = preparation.plan_install(args.root, read(args.candidate), args.batch_id)
        write(report_path(args.root, args.out), plan)
        return plan
    if args.command == "inspect":
        return inspect_batch(args)
    if args.command == "prepare":
        receipt = preparation.prepare_batch(
            root=args.root, config=config, plan=read(args.plan), staging_dir=args.staging,
            acceptance=read(args.acceptance) if args.acceptance else None,
        )
        return {
            "schema": "data-change-prepare-result@2", "state": receipt["state"],
            "prepared": str(args.staging / "prepared-receipt.json"),
            "verificationOk": receipt["verification"]["ok"], "checks": receipt["verification"]["checks"],
            "acceptanceDigest": receipt["acceptanceDigest"], "candidateDigest": receipt["candidateDigest"],
        }

    if args.command in {"activate", "rollback"}:
        require(args.expected_active.resolve() != (args.root / activation.POINTER).resolve(),
                "Use a saved baseline, not the mutable active pointer")
        saved = read(args.expected_active)
        expected = baseline(saved.get("baseline", saved))
        require(expected is not None, "A complete saved baseline is required")
    else:
        expected = None

    manager = client_for_running_service(args.root, config)
    inputs = {"root": args.root, "config": config, "runtime_manager": manager}
    if args.command == "rollback":
        result = activation.rollback(**inputs, expected_active=expected, target_snapshot=args.target_snapshot)
    elif args.command == "recover":
        result = activation.recover_after_crash(**inputs)
    else:
        result = activation.activate_prepared(**inputs, expected_active=expected, receipt=read(args.prepared),
                                              initialize=args.command == "initialize")
    changed = not result.get("idempotent", False) and result.get("outcome", "switched") in {"switched", "restored"}
    return {**result, "affectedTheLiveVersion": changed,
            "onlineRuntimeSynchronized": manager is not None and not result.get("idempotent", False)
            and result.get("ready", True)}


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    def command(name, description, *paths):
        sub = commands.add_parser(name, help=description)
        for key in ("root", "config", *paths):
            sub.add_argument("--" + key, type=Path, required=True)
        return sub

    command("validate", "检查批次内容和冲突", "batch")
    command("plan", "固定批次内容和当前版本", "batch", "out")
    command("plan-install", "为已制作的版本固定试装基线", "candidate", "out").add_argument("--batch-id", required=True)
    command("inspect", "查看批次与切换记录").add_argument("--batch-id", required=True)
    command("prepare", "将独立验收记录绑定到候选和批次", "plan", "staging").add_argument("--acceptance", type=Path)
    command("initialize", "在空目录首次启用已验收候选", "prepared")
    command("activate", "核对已保存的基线后切换版本", "prepared", "expected-active")
    command("rollback", "切回已通过重新核验的历史版本", "expected-active").add_argument("--target-snapshot", required=True)
    command("recover", "核对未完成的切换并恢复可用版本")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.root = args.root.resolve(strict=True)
        config = read(args.config)
        require(config, "Empty maintenance config")
        result = {"ok": True, "affectedTheLiveVersion": False, **run(args, config)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    except Exception as error:
        failure = {
            "ok": False, "error": str(error), "errorType": type(error).__name__,
            "errorCode": getattr(error, "error_code", None), "statusCode": getattr(error, "status_code", None),
            "field": getattr(error, "field", None), "exitCode": 1,
        }
        print(json.dumps(failure, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
