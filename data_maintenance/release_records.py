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
REFERENCES = "data/v1/entities/route-map-anchor-bindings.json"
POLICY = "data/maintenance/impact-rules.json"
BASELINE_FIELDS = ("snapshotId", "rulesVersion", "activationSequence")
VERSION_FIELDS = ("programVersion", "toolVersion", "rulesVersion", "formatVersion", "minReaderVersion")

# Pin independent expectations by rule revision. A report cannot choose its own test set.
# 按规则版本核准独立预期，报告不能自行指定应测场景。
CASE_DIGESTS = {
    ("fixture-ruins-v1", "fixture"): "1e3ef804443646737d137a74fc63102569d66e987e7a2df5615fdc5dce6217a9",
    ("impact-rules-20260921-1", "trial"): "c1088d8b6603db75202c9f8cbd3fab48c6d994259d9450105a31f3dcf620ed70",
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


def matches_case(case, observed):
    expected = {k: case[k] for k in ("edges", "blockedEdges", "keysUsed") if k in case}
    expected["state"] = "reachable" if case["edges"] else "unreachable"
    # Compare encoded values so that true and 1.0 cannot stand in for one key.
    # 按编码值比对，避免把布尔值或浮点数当成一把钥匙。
    return digest(observed) == digest(expected)


def inspect_candidate(root, config, candidate):
    """Derive the acceptance counts from the sealed files on each read.
    每次核对时从封存的文件重算验收统计。
    """
    directory = checked_candidate(root, candidate)
    require(REFERENCES in candidate["files"], "Missing route anchor index")
    payload = read(within(directory, GRAPH))
    profiles = read(within(directory, PROFILES))
    anchors = read(within(directory, REFERENCES))
    require(anchors["schema"] == "elden-ring-route-map-anchor-bindings@1", "Unknown route anchor index")
    nodes = {node["id"] for node in payload["nodes"]}
    edges = {edge["id"]: edge for edge in payload["edges"]}
    names = [item["id"] for item in profiles["profiles"]]
    references = {entry["routeNodeId"] for entry in anchors["records"]}
    limit = config["maxCandidateEdges"]
    require(nodes and len(nodes) == len(payload["nodes"]) and 0 < len(edges) == len(payload["edges"]) <= limit,
            "Invalid graph or edge limit exceeded")
    require(len(set(names)) == len(names) and profiles["defaultProfile"] in names, "Invalid profile list")
    require(len(anchors["records"]) == len(references) and references and references <= nodes,
            "Empty, duplicate or missing anchor references")
    return payload, profiles, edges, {
        "graph": {"nodes": len(nodes), "edges": len(edges)},
        "profiles": {"profiles": names, "default": profiles["defaultProfile"]},
        "resources": {"edges": len(edges), "limit": limit, "files": len(candidate["files"])},
        "references": {"anchors": len(references), "missing": []},
    }


def verify_report(root, config, candidate, report):
    """Only local fixture and installation checks are accepted at this stage.
    这一阶段的验收记录仅能用于本地样例与试装。
    """
    require(report["schema"] == "candidate-acceptance@1", "Unknown acceptance record")
    require(report["scope"] in {"fixture", "trial"} and report["releaseAllowed"] is False,
            "A local trial cannot authorize public distribution")
    require(report["identity"] == identity(root, config, candidate), "Candidate, config or rules changed")
    repositories = report["repositories"]
    require(report["repositoryLayout"] == "local-content-digests" and repositories["data"] == candidate["snapshotId"],
            "Expected local content revisions bound to the candidate")
    require(all(isinstance(repositories.get(k), str) and DIGEST.fullmatch(repositories[k])
                for k in ("program", "tools", "tests", "data")), "Missing repository revisions")
    require({k: repositories[k] for k in ("program", "tools", "tests")} == config.get("acceptanceRevisions"),
            "Installed revisions differ from the approved configuration")
    env = report["environment"]
    require(isinstance(env, dict) and all(isinstance(env.get(k), str) and env[k].strip()
            for k in ("python", "system", "machine")), "Incomplete acceptance environment")
    require(report["toolArguments"] and report["cases"], "Incomplete acceptance record")
    require(report["toolArguments"] == {
        "scope": report["scope"], "candidate": candidate["generationPath"] + "/candidate.json",
        "configDigest": digest(config), "planDigest": report["planDigest"],
    }, "Acceptance tool inputs differ from the candidate")
    verify_cases(candidate, report["scope"], report["cases"])
    checks = report["checks"]
    _, _, edges, inventory = inspect_candidate(root, config, candidate)
    expected_names = set(inventory) | {case["name"] for case in report["cases"]}
    require(len(checks) == len(expected_names) == len(inventory) + len(report["cases"])
            and {x["name"] for x in checks} == expected_names
            and all(set(x) == {"name", "passed", "detail"} and x["passed"] is True and x["detail"] for x in checks),
            "Failed or missing acceptance checks")
    require(report["candidateManifest"] == candidate, "Report names another candidate")
    details = {item["name"]: item["detail"] for item in checks}
    for name, expected in inventory.items():
        require(digest(details[name]) == digest(expected), f"Acceptance counters disagree: {name}")
    for case in report["cases"]:
        path = case["edges"]
        require(all(edge in edges for edge in path + case["blockedEdges"]), "Unknown acceptance edge")
        if "keysUsed" in case:
            require(case["keysUsed"] == sum(edges[key]["keyCost"] for key in path), "Wrong key cost")
        require(matches_case(case, details[case["name"]]), f"Failed acceptance case {case['name']}")
    return digest(report)
