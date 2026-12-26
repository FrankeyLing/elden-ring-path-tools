"""Bind an independent acceptance report to the exact files it checked.
把独立验收记录绑定到实际核验过的候选文件。
"""

import json
import os
import tempfile
from pathlib import Path

from scripts.snapshot_reader import (
    DIGEST, content_digest as digest, read_manifest as read, validate_manifest, within,
)

GRAPH = "data/v1/graph-v1.json"
PROFILES = "data/v1/route-profiles.json"
POLICY = "data/maintenance/impact-rules.json"
BASELINE_FIELDS = ("snapshotId", "rulesVersion", "activationSequence")
VERSION_FIELDS = ("programVersion", "toolVersion", "rulesVersion", "formatVersion", "minReaderVersion")

# Pin independent expectations by rule revision. A report cannot choose its own test set.
# 按规则版本核准独立预期，报告不能自行指定应测场景。
CASE_DIGESTS = {
    ("fixture-ruins-v1", "fixture"): "ae76f80948d8dd7a03b872e32378695fb8d2b1dd2336a21e179a93e857479548",
    ("impact-rules-20260921-1", "trial"): "2287f5ddddcaa785538f9430746a98825957993f36d2951558b00346b2ff8b2f",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def report_path(root, path):
    """Keep command output separate from durable state. 命令输出不得覆盖活动版本或维护记录。"""
    root = Path(root).resolve(strict=True)
    target = Path(path).resolve()
    relative = target.relative_to(root)
    parts = tuple(name.casefold() for name in relative.parts)
    require(parts and (parts[0] not in {"data", ".local-work"}
            or parts[:3] == (".local-work", "data-maintenance", "staging")),
            "Write plans and reports outside versioned files and transaction history")
    return within(root, relative)


def write(path, data):
    """Flush the new file before replacing the previous one.
    新文件写入持久存储后才替换旧文件。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
            json.dump(data, output, ensure_ascii=False, sort_keys=True, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, path)
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temp.unlink(missing_ok=True)


def baseline(pointer):
    if pointer is None:
        return None
    result = {key: pointer[key] for key in BASELINE_FIELDS}
    require(all(isinstance(result[key], str) and result[key].strip() for key in ("snapshotId", "rulesVersion"))
            and type(result["activationSequence"]) is int
            and result["activationSequence"] > 0, "Invalid activation baseline")
    return result


def checked_candidate(root, candidate):
    validate_manifest(Path(root), candidate)
    require("activationSequence" not in candidate, "Candidates cannot allocate activation numbers")
    require({GRAPH, PROFILES} <= candidate["files"].keys(), "Graph and route profiles must be in the candidate")
    directory = Path(root) / candidate["generationPath"]
    require(read(directory / "candidate.json") == candidate, "Candidate record has changed")
    return directory


def identity(root, config, candidate):
    policy = read(within(Path(root).resolve(), POLICY))
    require((policy.get("ruleVersion") or policy.get("rulesVersion")) == candidate["rulesVersion"],
            "Candidate and maintenance rules differ")
    require(config and type(config.get("maxCandidateEdges")) is int and config["maxCandidateEdges"] > 0,
            "Missing maxCandidateEdges limit")
    return {
        "candidateDigest": candidate["candidateDigest"],
        "snapshotId": candidate["snapshotId"],
        "versions": {k: candidate[k] for k in VERSION_FIELDS},
        "rulesDigest": digest(policy),
        "configDigest": digest(config),
    }


def verify_cases(candidate, scope, cases):
    expected = CASE_DIGESTS.get((candidate["rulesVersion"], scope))
    require(expected and digest(cases) == expected, "Unexpected acceptance cases for these rules")


def verify_report(root, config, candidate, report):
    """Only local fixture and installation checks are accepted at this stage.
    这一阶段的验收记录仅能用于本地样例与试装。
    """
    checked_candidate(root, candidate)
    require(report["schema"] == "candidate-acceptance@1", "Unknown acceptance record")
    require(report["scope"] in {"fixture", "trial"} and report["releaseAllowed"] is False,
            "A local trial cannot authorize public distribution")
    require(report["identity"] == identity(root, config, candidate), "Candidate, config or rules changed")
    repositories = report["repositories"]
    require(report["repositoryLayout"] == "local-content-digests" and repositories["data"] == candidate["snapshotId"],
            "Expected local content revisions bound to the candidate")
    require(all(isinstance(repositories.get(k), str) and DIGEST.fullmatch(repositories[k])
                for k in ("program", "tools", "tests", "data")), "Missing repository revisions")
    require(report["environment"] and report["toolArguments"] and report["cases"], "Incomplete acceptance record")
    require(report["toolArguments"] == {
        "scope": report["scope"], "candidate": candidate["generationPath"] + "/candidate.json",
        "configDigest": digest(config), "planDigest": report["planDigest"],
    }, "Acceptance tool inputs differ from the candidate")
    verify_cases(candidate, report["scope"], report["cases"])
    checks = report["checks"]
    expected_names = {"graph", "profiles", "resources", "references", *[c["name"] for c in report["cases"]]}
    require(len(checks) == len(expected_names) == 4 + len(report["cases"])
            and {x["name"] for x in checks} == expected_names
            and all(x["passed"] is True and x["detail"] for x in checks), "Failed or missing acceptance checks")
    require(report["candidateManifest"] == candidate, "Report names another candidate")
    details = {item["name"]: item["detail"] for item in checks}
    require(details["resources"]["files"] == len(candidate["files"])
            and details["resources"]["limit"] == config["maxCandidateEdges"]
            and 0 < details["resources"]["edges"] == details["graph"]["edges"] <= config["maxCandidateEdges"]
            and details["references"]["anchors"] > 0 and not details["references"]["missing"],
            "Acceptance counters disagree")
    for case in report["cases"]:
        observed = details[case["name"]]
        require(observed["edges"] == case["edges"]
                and observed["state"] == ("reachable" if case["edges"] else "unreachable")
                and ("blocked" not in case or case["blocked"] in observed["blockedEdges"])
                and ("keysUsed" not in case or case["keysUsed"] == observed["keysUsed"]),
                f"Failed acceptance case {case['name']}")
    return digest(report)
