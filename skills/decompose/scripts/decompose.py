#!/usr/bin/env python3
"""Deterministic validator, DAG analyzer, renderer, readiness planner, and diff guard for task decompositions.

Stdlib-only Python 3.9+. Organized into four clean layers:
  1. Strict input normalization & typing
  2. Graph & filesystem-aware path identity analysis
  3. Obligation, scenario, and assembled-verification reconciliation
  4. Revision diff, readiness, brief handoff, and safe rendering
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import sys
from typing import Any


VALID_STATUSES = ("pending", "in_progress", "done", "provisional", "blocked")
VALID_REQ_KINDS = ("change", "preserve")
RESERVED_SLUGS = frozenset({"readme"})

BANNED_LENSES = frozenset(
    {
        "other",
        "misc",
        "miscellaneous",
        "chore",
        "chores",
        "general",
        "task",
        "tasks",
        "various",
        "impl",
        "implementation",
        "code",
        "stuff",
        "tbd",
        "none",
        "n/a",
    }
)

CANONICAL_LENSES: dict[str, str] = {
    "safety net": "Does this faithfully pin current behavior and catch real breaks without touching production logic?",
    "tidy": "Is observable behavior 100% equivalent, and does this make the next change simpler?",
    "behavior": "Is the new or changed rule right, edge-cased, and cleanly integrated?",
    "migration": "Is this safe across old and new versions, idempotent, and reversible?",
    "perf": "Is observable behavior identical, and is the complexity justified by the measured gain?",
    "ops": "What is the operational/security blast radius and clean rollback or disable path?",
    "spike": "Did this answer the open question with reproducible evidence without leaking throwaway code?",
    "cleanup": "Are all removed paths confirmed dead with zero remaining callers or behavioral drift?",
    "mechanical": "Is the automated transform or rule sound across the scoped files?",
}

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
BARE_ID_TITLE_RE = re.compile(
    r"^\s*(?:\[\s*)?(?:t|task|step|phase|item|pr|ticket|issue)[\s._#-]*\d+(?:\s*\])?(?:\s*$|\s*[:.\-–—]\s*|\s+)",
    re.IGNORECASE,
)
CONJUNCTION_RE = re.compile(r"\s+(?:and|&|\+)\s+", re.IGNORECASE)
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
DIGEST_COMMENT_RE = re.compile(r"\n?<!-- decompose-digest:([0-9a-f]{16})(?::progressed=([01]))? -->\n?\Z")

REQUIRED_TASK_TEXT_FIELDS = ("slug", "title", "lens", "purpose", "preserved", "proof", "stop_here")

ALLOWED_TOP_KEYS = frozenset({"goal", "context", "requirements", "tasks"})
ALLOWED_TASK_KEYS = frozenset(
    {
        "slug",
        "title",
        "lens",
        "lens_question",
        "secondary_constraints",
        "purpose",
        "preserved",
        "proof",
        "stop_here",
        "depends_on",
        "implements",
        "verifies",
        "scenarios",
        "touchpoints",
        "reading_order",
        "verifies_assembled",
        "status",
        "evidence",
        "notes",
    }
)

# All contract fields on a completed ('done') task that must remain immutable on revision.
IMMUTABLE_DONE_FIELDS = (
    "title",
    "lens",
    "lens_question",
    "secondary_constraints",
    "purpose",
    "preserved",
    "proof",
    "stop_here",
    "depends_on",
    "implements",
    "verifies",
    "scenarios",
    "touchpoints",
    "reading_order",
    "verifies_assembled",
    "status",
)


class DecomposeError(Exception):
    """Raised on malformed input files, missing paths, or unsafe overwrite/CLI arguments."""


# ---------------------------------------------------------------------------
# 1. Strict Input Normalization & Typing
# ---------------------------------------------------------------------------


def load_json_file(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DecomposeError(f"Cannot read spec file {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DecomposeError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise DecomposeError(f"Spec root in {path} must be a JSON object")
    return data


def normalize_lens_key(lens: str) -> str:
    return " ".join(lens.split()).casefold()


def expect_nonempty_str(value: Any) -> str | None:
    if isinstance(value, str) and "\x00" not in value and value.strip():
        return value.strip()
    return None


def validate_optional_str(
    raw: dict[str, Any], field: str, task_id: str, errors: list[dict[str, Any]]
) -> str:
    if field not in raw:
        return ""
    val = raw[field]
    if not isinstance(val, str) or "\x00" in val:
        errors.append(
            {
                "code": "invalid_field_type",
                "task": task_id,
                "field": field,
                "message": f"Task '{task_id}': '{field}' must be a string without NUL bytes",
            }
        )
        return ""
    return val.strip()


def validate_str_list(
    raw_container: dict[str, Any],
    field: str,
    owner: str | None,
    errors: list[dict[str, Any]],
    *,
    dedupe: bool = True,
) -> list[str]:
    if field not in raw_container:
        return []
    raw_val = raw_container[field]
    if not isinstance(raw_val, list):
        err: dict[str, Any] = {
            "code": "invalid_field_type",
            "field": field,
            "message": (
                f"Task '{owner}': '{field}' must be a list of non-empty strings (not {type(raw_val).__name__})"
                if owner
                else f"Top-level '{field}' must be a list of non-empty strings (not {type(raw_val).__name__})"
            ),
        }
        if owner:
            err["task"] = owner
        errors.append(err)
        return []
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_val):
        if not isinstance(item, str) or "\x00" in item or not item.strip():
            err = {
                "code": "invalid_list_item",
                "field": field,
                "message": (
                    f"Task '{owner}': {field}[{idx}] must be a non-empty string without NUL bytes"
                    if owner
                    else f"{field}[{idx}] must be a non-empty string without NUL bytes"
                ),
            }
            if owner:
                err["task"] = owner
            errors.append(err)
            continue
        cleaned = item.strip()
        if dedupe and cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


def canonicalize_rel_path(raw: str) -> tuple[str | None, str | None]:
    """Return (canonical_posix_path, error_reason). Rejects NUL bytes, absolute paths, and '..'."""
    if "\x00" in raw:
        return None, "embedded NUL byte is not allowed"
    text = raw.strip().replace("\\", "/")
    if not text:
        return None, "empty path"
    if text.startswith("/") or WINDOWS_DRIVE_RE.match(text):
        return None, "absolute path is not allowed"
    raw_parts = [p for p in text.split("/") if p]
    if ".." in raw_parts:
        return None, "path traversal ('..') is not allowed"
    norm = posixpath.normpath(text)
    if norm in (".", "..") or norm.startswith("../") or norm.startswith("/"):
        return None, "path resolves outside repository root"
    return norm, None


def normalize_requirements(raw: Any) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    reqs: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, list) or not raw:
        errors.append(
            {
                "code": "missing_requirements",
                "message": "Top-level 'requirements' must be a non-empty list of accepted outcomes/requirements",
            }
        )
        return reqs, errors

    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(
                {
                    "code": "invalid_requirement_entry",
                    "message": (
                        f"requirements[{idx}] must be an object with 'id', 'summary', "
                        "and optional 'kind' ('change' or 'preserve')"
                    ),
                }
            )
            continue
        rid = expect_nonempty_str(item.get("id"))
        summary = expect_nonempty_str(item.get("summary"))
        if not rid:
            errors.append(
                {
                    "code": "empty_requirement_id",
                    "message": f"requirements[{idx}] is missing a non-empty string 'id'",
                }
            )
            continue
        if not summary:
            errors.append(
                {
                    "code": "empty_requirement_summary",
                    "requirement": rid,
                    "message": f"Requirement '{rid}' is missing a non-empty string 'summary'",
                }
            )
            continue
        kind_raw = item.get("kind", "change")
        if not isinstance(kind_raw, str) or kind_raw.strip() not in VALID_REQ_KINDS:
            errors.append(
                {
                    "code": "invalid_requirement_kind",
                    "requirement": rid,
                    "message": f"Requirement '{rid}' has invalid kind {kind_raw!r}; expected 'change' or 'preserve'",
                }
            )
            continue
        kind = kind_raw.strip()
        scenarios = validate_str_list(item, "scenarios", None, errors) if "scenarios" in item else []
        if rid in reqs:
            errors.append(
                {
                    "code": "duplicate_requirement_id",
                    "requirement": rid,
                    "message": f"Duplicate requirement ID '{rid}'",
                }
            )
            continue
        reqs[rid] = {"id": rid, "summary": summary, "kind": kind, "scenarios": sorted(scenarios)}
    return reqs, errors


def normalize_depends_on(raw_task: dict[str, Any], task_id: str) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    deps: list[dict[str, str]] = []
    if "depends_on" not in raw_task:
        return deps, errors
    raw = raw_task["depends_on"]
    if not isinstance(raw, list):
        errors.append(
            {
                "code": "invalid_field_type",
                "task": task_id,
                "field": "depends_on",
                "message": f"Task '{task_id}': 'depends_on' must be a list (not {type(raw).__name__})",
            }
        )
        return deps, errors
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            dep_slug = item.strip()
            needs = ""
        elif isinstance(item, dict):
            raw_slug = item.get("task")
            raw_needs = item.get("needs", "")
            if not isinstance(raw_slug, str) or "\x00" in raw_slug or not raw_slug.strip():
                errors.append(
                    {
                        "code": "empty_dependency",
                        "task": task_id,
                        "message": f"Task '{task_id}': depends_on[{idx}].task must be a non-empty string",
                    }
                )
                continue
            if not isinstance(raw_needs, str) or "\x00" in raw_needs:
                errors.append(
                    {
                        "code": "invalid_field_type",
                        "task": task_id,
                        "field": f"depends_on[{idx}].needs",
                        "message": f"Task '{task_id}': depends_on[{idx}].needs must be a string",
                    }
                )
                continue
            dep_slug = raw_slug.strip()
            needs = raw_needs.strip()
        else:
            errors.append(
                {
                    "code": "invalid_dependency_entry",
                    "task": task_id,
                    "message": f"Task '{task_id}': depends_on[{idx}] must be a slug string or {{task, needs}}",
                }
            )
            continue
        if not dep_slug or "\x00" in dep_slug:
            errors.append(
                {
                    "code": "empty_dependency",
                    "task": task_id,
                    "message": f"Task '{task_id}': depends_on[{idx}] has an invalid task slug",
                }
            )
            continue
        if dep_slug in seen:
            errors.append(
                {
                    "code": "duplicate_dependency",
                    "task": task_id,
                    "dependency": dep_slug,
                    "message": f"Task '{task_id}' declares duplicate dependency on '{dep_slug}'",
                }
            )
            continue
        seen.add(dep_slug)
        deps.append({"task": dep_slug, "needs": needs})
    deps.sort(key=lambda d: d["task"])
    return deps, errors


def normalize_touchpoints(
    raw_task: dict[str, Any], task_id: str
) -> tuple[dict[str, list[str]] | None, list[str], bool, list[dict[str, Any]]]:
    """Return (touchpoints_dict_or_None, all_unique_paths, touchpoints_declared, errors)."""
    errors: list[dict[str, Any]] = []
    if "touchpoints" not in raw_task:
        return None, [], False, errors
    raw = raw_task["touchpoints"]
    if not isinstance(raw, dict):
        errors.append(
            {
                "code": "invalid_touchpoints",
                "task": task_id,
                "message": (
                    f"Task '{task_id}': 'touchpoints' must be an object with 'existing', 'new', "
                    f"and/or 'deleted' path lists (not {type(raw).__name__})"
                ),
            }
        )
        return None, [], False, errors

    allowed_buckets = {"existing", "new", "deleted"}
    unknown_keys = sorted(set(raw.keys()) - allowed_buckets)
    if unknown_keys:
        errors.append(
            {
                "code": "unknown_touchpoint_keys",
                "task": task_id,
                "message": f"Task '{task_id}': unknown touchpoints keys: {', '.join(unknown_keys)}",
            }
        )

    buckets: dict[str, list[str]] = {}
    for bucket in ("existing", "new", "deleted"):
        if bucket not in raw:
            buckets[bucket] = []
            continue
        values = raw[bucket]
        if not isinstance(values, list):
            errors.append(
                {
                    "code": "invalid_touchpoints",
                    "task": task_id,
                    "message": f"Task '{task_id}': touchpoints.{bucket} must be a list of relative paths",
                }
            )
            buckets[bucket] = []
            continue
        out: list[str] = []
        seen: set[str] = set()
        for idx, item in enumerate(values):
            if not isinstance(item, str) or not item.strip():
                errors.append(
                    {
                        "code": "empty_touchpoint",
                        "task": task_id,
                        "message": f"Task '{task_id}': touchpoints.{bucket}[{idx}] must be a non-empty string",
                    }
                )
                continue
            canon, err_reason = canonicalize_rel_path(item)
            if err_reason or canon is None:
                errors.append(
                    {
                        "code": "invalid_repo_path",
                        "task": task_id,
                        "path": item,
                        "message": f"Task '{task_id}': touchpoints.{bucket} path '{item}' is invalid ({err_reason})",
                    }
                )
                continue
            if canon not in seen:
                seen.add(canon)
                out.append(canon)
        buckets[bucket] = sorted(out)

    all_paths = sorted(set(buckets["existing"]) | set(buckets["new"]) | set(buckets["deleted"]))
    return buckets, all_paths, True, errors


def normalize_tasks(
    raw_tasks: list[Any], errors: list[dict[str, Any]], warnings: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    normalized_tasks: list[dict[str, Any]] = []
    tasks_by_slug: dict[str, dict[str, Any]] = {}
    seen_slug_fold: dict[str, str] = {}
    seen_titles: dict[str, str] = {}

    for idx, raw in enumerate(raw_tasks):
        if not isinstance(raw, dict):
            errors.append({"code": "invalid_task", "message": f"tasks[{idx}] must be a JSON object"})
            continue

        raw_slug = raw.get("slug")
        slug = raw_slug.strip() if isinstance(raw_slug, str) and "\x00" not in raw_slug else ""
        fallback_id = slug or f"tasks[{idx}]"

        unknown_fields = sorted(set(raw.keys()) - ALLOWED_TASK_KEYS)
        if unknown_fields:
            warnings.append(
                {
                    "code": "unknown_task_fields",
                    "task": fallback_id,
                    "fields": unknown_fields,
                    "message": f"Task '{fallback_id}' has unknown field(s): {', '.join(unknown_fields)}",
                }
            )

        for field in REQUIRED_TASK_TEXT_FIELDS:
            val = raw.get(field)
            if not isinstance(val, str) or "\x00" in val or not val.strip():
                errors.append(
                    {
                        "code": "missing_required_field",
                        "task": fallback_id,
                        "field": field,
                        "message": f"Task '{fallback_id}' is missing required non-empty string field '{field}'",
                    }
                )

        if slug:
            if not SLUG_RE.match(slug):
                errors.append(
                    {
                        "code": "invalid_slug",
                        "task": slug,
                        "message": f"Task slug '{slug}' must match ^[a-z0-9][a-z0-9._-]*$",
                    }
                )
            elif slug.casefold() in RESERVED_SLUGS:
                errors.append(
                    {
                        "code": "reserved_slug",
                        "task": slug,
                        "message": f"Task slug '{slug}' is reserved (collides with index filename README.md)",
                    }
                )
            elif slug in tasks_by_slug or slug.casefold() in seen_slug_fold:
                errors.append(
                    {
                        "code": "duplicate_slug",
                        "task": slug,
                        "message": f"Duplicate task slug '{slug}'",
                    }
                )
            else:
                seen_slug_fold[slug.casefold()] = slug

        title = expect_nonempty_str(raw.get("title")) or ""
        if title:
            if BARE_ID_TITLE_RE.match(title):
                errors.append(
                    {
                        "code": "artificial_id_title",
                        "task": fallback_id,
                        "title": title,
                        "message": (
                            f"Task '{fallback_id}' title '{title}' uses an artificial ID prefix/label; "
                            "use a plain human-readable PR title (keep slugs in 'slug')"
                        ),
                    }
                )
            title_key = title.casefold()
            if title_key in seen_titles:
                errors.append(
                    {
                        "code": "duplicate_title",
                        "task": fallback_id,
                        "title": title,
                        "message": f"Duplicate task title '{title}' (already used by '{seen_titles[title_key]}')",
                    }
                )
            else:
                seen_titles[title_key] = fallback_id

            if CONJUNCTION_RE.search(title):
                warnings.append(
                    {
                        "code": "title_has_conjunction",
                        "task": fallback_id,
                        "title": title,
                        "message": (
                            f"Title '{title}' contains 'and'/'&'/'+' — check Single Responsibility "
                            "(split if joining two distinct decisions; ignore if listing sibling items of one decision)"
                        ),
                    }
                )

        lens = expect_nonempty_str(raw.get("lens")) or ""
        lens_key = normalize_lens_key(lens)
        lens_question = validate_optional_str(raw, "lens_question", fallback_id, errors)
        if lens:
            if lens_key in BANNED_LENSES:
                errors.append(
                    {
                        "code": "vague_review_lens",
                        "task": fallback_id,
                        "lens": lens,
                        "message": (
                            f"Task '{fallback_id}' uses banned vague lens '{lens}'; "
                            "name a specific review lens (e.g. Tidy, Behavior, Migration, Safety Net, Cleanup, Security)"
                        ),
                    }
                )
            elif lens_key not in CANONICAL_LENSES and not lens_question:
                errors.append(
                    {
                        "code": "custom_lens_missing_question",
                        "task": fallback_id,
                        "lens": lens,
                        "message": (
                            f"Task '{fallback_id}' uses custom lens '{lens}' without required string 'lens_question' "
                            "stating what the human reviewer should verify"
                        ),
                    }
                )

        secondary_constraints = validate_str_list(raw, "secondary_constraints", fallback_id, errors)

        if "status" in raw:
            if not isinstance(raw["status"], str) or raw["status"].strip() not in VALID_STATUSES:
                errors.append(
                    {
                        "code": "invalid_status",
                        "task": fallback_id,
                        "status": raw["status"],
                        "message": (
                            f"Task '{fallback_id}' has invalid status {raw['status']!r}; "
                            f"expected one of {', '.join(VALID_STATUSES)}"
                        ),
                    }
                )
                status = "pending"
            else:
                status = raw["status"].strip()
        else:
            status = "pending"

        verifies_assembled = False
        if "verifies_assembled" in raw:
            if not isinstance(raw["verifies_assembled"], bool):
                errors.append(
                    {
                        "code": "invalid_field_type",
                        "task": fallback_id,
                        "field": "verifies_assembled",
                        "message": f"Task '{fallback_id}': 'verifies_assembled' must be a JSON boolean",
                    }
                )
            else:
                verifies_assembled = raw["verifies_assembled"]

        deps, dep_errors = normalize_depends_on(raw, fallback_id)
        errors.extend(dep_errors)

        implements = sorted(validate_str_list(raw, "implements", fallback_id, errors))
        verifies = sorted(validate_str_list(raw, "verifies", fallback_id, errors))
        scenarios = sorted(validate_str_list(raw, "scenarios", fallback_id, errors))
        evidence = validate_str_list(raw, "evidence", fallback_id, errors, dedupe=False)

        tp_dict, all_tp, tp_declared, tp_errors = normalize_touchpoints(raw, fallback_id)
        errors.extend(tp_errors)

        reading_order = validate_optional_str(raw, "reading_order", fallback_id, errors)
        notes = validate_optional_str(raw, "notes", fallback_id, errors)

        if len(all_tp) >= 3 and not reading_order:
            warnings.append(
                {
                    "code": "missing_reading_order",
                    "task": fallback_id,
                    "touchpoint_count": len(all_tp),
                    "message": (
                        f"Task '{fallback_id}' touches {len(all_tp)} paths without 'reading_order' "
                        "telling the reviewer where to start"
                    ),
                }
            )
        if len(all_tp) > 6:
            warnings.append(
                {
                    "code": "high_touchpoint_spread",
                    "task": fallback_id,
                    "touchpoint_count": len(all_tp),
                    "lens": lens,
                    "message": (
                        f"Task '{fallback_id}' touches {len(all_tp)} paths (>6) — "
                        "confirm cognitive load fits one sitting"
                    ),
                }
            )

        norm = {
            "slug": slug or fallback_id,
            "title": title,
            "lens": lens,
            "_lens_key": lens_key,
            "lens_question": lens_question or CANONICAL_LENSES.get(lens_key, ""),
            "secondary_constraints": secondary_constraints,
            "purpose": expect_nonempty_str(raw.get("purpose")) or "",
            "preserved": expect_nonempty_str(raw.get("preserved")) or "",
            "proof": expect_nonempty_str(raw.get("proof")) or "",
            "stop_here": expect_nonempty_str(raw.get("stop_here")) or "",
            "depends_on": deps,
            "implements": implements,
            "verifies": verifies,
            "scenarios": scenarios,
            "touchpoints": tp_dict,
            "_touchpoints_declared": tp_declared,
            "_all_touchpoints": all_tp,
            "reading_order": reading_order,
            "verifies_assembled": verifies_assembled,
            "status": status,
            "evidence": evidence,
            "notes": notes,
        }
        normalized_tasks.append(norm)
        if slug and slug not in tasks_by_slug and slug.casefold() not in RESERVED_SLUGS:
            tasks_by_slug[slug] = norm

    return normalized_tasks, tasks_by_slug


# ---------------------------------------------------------------------------
# 2. Graph & Filesystem-Aware Path Identity Analysis
# ---------------------------------------------------------------------------


def is_fs_case_insensitive(repo: Path) -> bool:
    """Detect whether the filesystem hosting repo is case-insensitive."""
    resolved = repo.resolve()
    name = resolved.name
    alt_name = name.swapcase()
    if alt_name != name:
        alt_path = resolved.parent / alt_name
        try:
            if alt_path.exists() and os.path.samefile(resolved, alt_path):
                return True
        except OSError:
            pass
    try:
        for entry in resolved.iterdir():
            ename = entry.name
            swapped = ename.swapcase()
            if swapped != ename:
                sibling = resolved / swapped
                if sibling.exists() and os.path.samefile(entry, sibling):
                    return True
                return False
    except OSError:
        pass
    return sys.platform in ("darwin", "win32")


def canonical_path_identity(rel: str, repo: Path | None, case_insensitive: bool) -> str:
    """Resolve real filesystem identity (symlinks + FS case sensitivity) when --repo is supplied."""
    if repo is not None:
        resolved_repo = repo.resolve()
        candidate = resolved_repo / rel
        try:
            real_cand = candidate.resolve()
            rel_real = real_cand.relative_to(resolved_repo).as_posix()
            return rel_real.casefold() if case_insensitive else rel_real
        except (OSError, ValueError):
            pass
    return rel.casefold() if case_insensitive else rel


def check_path_in_repo(repo: Path, rel: str, task_id: str, bucket: str) -> tuple[Path | None, dict[str, Any] | None]:
    resolved_repo = repo.resolve()
    try:
        candidate = (resolved_repo / rel).resolve()
        candidate.relative_to(resolved_repo)
    except (OSError, ValueError):
        return None, {
            "code": "invalid_repo_path",
            "task": task_id,
            "path": rel,
            "message": f"Task '{task_id}': touchpoints.{bucket} path '{rel}' is invalid or escapes --repo",
        }
    return candidate, None


def find_cycle(slugs: list[str], deps_map: dict[str, list[str]]) -> list[str] | None:
    state: dict[str, int] = {s: 0 for s in slugs}
    parent: dict[str, str] = {}

    def dfs(node: str) -> list[str] | None:
        state[node] = 1
        for dep in deps_map.get(node, ()):
            if dep not in state:
                continue
            if state[dep] == 1:
                cycle = [dep, node]
                cur = node
                while cur != dep and cur in parent:
                    cur = parent[cur]
                    cycle.append(cur)
                cycle.reverse()
                return cycle
            if state[dep] == 0:
                parent[dep] = node
                found = dfs(dep)
                if found:
                    return found
        state[node] = 2
        return None

    for s in slugs:
        if state[s] == 0:
            found = dfs(s)
            if found:
                return found
    return None


def compute_waves(slugs: list[str], deps_map: dict[str, list[str]]) -> list[list[str]]:
    order_index = {s: idx for idx, s in enumerate(slugs)}
    in_degree: dict[str, int] = {s: 0 for s in slugs}
    dependents: dict[str, list[str]] = defaultdict(list)

    for s in slugs:
        for dep in deps_map.get(s, ()):
            if dep in in_degree:
                in_degree[s] += 1
                dependents[dep].append(s)

    waves: list[list[str]] = []
    ready = sorted((s for s, deg in in_degree.items() if deg == 0), key=order_index.__getitem__)
    processed = 0
    while ready:
        waves.append(list(ready))
        processed += len(ready)
        next_ready: list[str] = []
        for s in ready:
            for nxt in dependents[s]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    next_ready.append(nxt)
        ready = sorted(next_ready, key=order_index.__getitem__)

    return waves if processed == len(slugs) else []


def compute_ancestors(slugs: list[str], deps_map: dict[str, list[str]]) -> dict[str, set[str]]:
    cache: dict[str, set[str]] = {}

    def walk(node: str, visiting: set[str]) -> set[str]:
        if node in cache:
            return cache[node]
        if node in visiting:
            return set()
        visiting.add(node)
        anc: set[str] = set()
        for dep in deps_map.get(node, ()):
            if dep in deps_map:
                anc.add(dep)
                anc.update(walk(dep, visiting))
        visiting.remove(node)
        cache[node] = anc
        return anc

    for s in slugs:
        walk(s, set())
    return cache


def find_declared_overlaps(
    slugs: list[str],
    tasks_by_slug: dict[str, dict[str, Any]],
    *,
    repo: Path | None,
    case_insensitive: bool,
    ancestors: dict[str, set[str]] | None = None,
) -> list[dict[str, Any]]:
    """Find overlapping declared touchpoints (including symlink & FS-case aliases) among incomparable pairs."""
    id_maps: dict[str, dict[str, str]] = {}
    for s in slugs:
        t = tasks_by_slug[s]
        if t["_touchpoints_declared"] and t["_all_touchpoints"]:
            id_maps[s] = {
                canonical_path_identity(p, repo, case_insensitive): p for p in t["_all_touchpoints"]
            }

    overlaps: list[dict[str, Any]] = []
    for i in range(len(slugs)):
        u = slugs[i]
        if u not in id_maps:
            continue
        u_map = id_maps[u]
        for j in range(i + 1, len(slugs)):
            v = slugs[j]
            if v not in id_maps:
                continue
            if ancestors is not None and (u in ancestors.get(v, ()) or v in ancestors.get(u, ())):
                continue
            v_map = id_maps[v]
            shared_ids = sorted(set(u_map) & set(v_map))
            if shared_ids:
                paths = sorted({u_map[cid] for cid in shared_ids} | {v_map[cid] for cid in shared_ids})
                overlaps.append(
                    {
                        "tasks": [u, v],
                        "titles": [tasks_by_slug[u]["title"], tasks_by_slug[v]["title"]],
                        "paths": paths,
                    }
                )
    return overlaps


# ---------------------------------------------------------------------------
# 3. Obligation, Scenario, Assembly, and Repo Path Reconciliation
# ---------------------------------------------------------------------------


def reconcile_repo_touchpoints(
    normalized_tasks: list[dict[str, Any]],
    tasks_by_slug: dict[str, dict[str, Any]],
    ancestors: dict[str, set[str]],
    repo: Path | None,
    case_insensitive: bool,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> None:
    def path_id(rel: str) -> str:
        return canonical_path_identity(rel, repo, case_insensitive)

    # Index creations and deletions per canonical path identity.
    created_by: dict[str, set[str]] = defaultdict(set)
    deleted_by: dict[str, set[str]] = defaultdict(set)
    creators_list: dict[str, list[tuple[str, str]]] = defaultdict(list)

    for task in normalized_tasks:
        if not task["_touchpoints_declared"] or task["touchpoints"] is None:
            continue
        s = task["slug"]
        for rel in task["touchpoints"]["new"]:
            cid = path_id(rel)
            created_by[cid].add(s)
            creators_list[cid].append((s, rel))
        for rel in task["touchpoints"]["deleted"]:
            cid = path_id(rel)
            deleted_by[cid].add(s)

    def maximal_tasks(candidates: set[str]) -> set[str]:
        return {
            a for a in candidates if not any(a in ancestors.get(b, ()) for b in candidates if b != a)
        }

    # 1. Duplicate touchpoints.new requires an explicit deletion strictly BETWEEN Creator1 -> D -> Creator2.
    for cid, owners in creators_list.items():
        if len(owners) <= 1:
            continue
        for i in range(len(owners)):
            s1, p1 = owners[i]
            for j in range(i + 1, len(owners)):
                s2, _ = owners[j]
                if s1 in ancestors.get(s2, ()):
                    deleted_between = any(
                        s1 in ancestors.get(d, ()) and d in ancestors.get(s2, ())
                        for d in deleted_by.get(cid, ())
                    )
                    if deleted_between:
                        continue
                elif s2 in ancestors.get(s1, ()):
                    deleted_between = any(
                        s2 in ancestors.get(d, ()) and d in ancestors.get(s1, ())
                        for d in deleted_by.get(cid, ())
                    )
                    if deleted_between:
                        continue
                errors.append(
                    {
                        "code": "duplicate_new_touchpoint",
                        "tasks": sorted([s1, s2]),
                        "path": p1,
                        "message": f"Multiple tasks ({s1}, {s2}) declare the same path '{p1}' under touchpoints.new",
                    }
                )

    # 2. Ordered lifecycle checks (Create -> Delete -> Edit / Delete -> Edit / Create -> Delete -> Delete).
    def latest_lifecycle_before(slug: str, cid: str) -> tuple[set[str], set[str]]:
        anc = ancestors.get(slug, set())
        ops = (created_by.get(cid, set()) | deleted_by.get(cid, set())) & anc
        latest = maximal_tasks(ops)
        latest_creates = latest & created_by.get(cid, set())
        latest_deletes = latest & deleted_by.get(cid, set())
        return latest_creates, latest_deletes

    for task in normalized_tasks:
        if not task["_touchpoints_declared"] or task["touchpoints"] is None:
            continue
        s = task["slug"]
        for rel in task["touchpoints"]["existing"]:
            cid = path_id(rel)
            latest_c, latest_d = latest_lifecycle_before(s, cid)
            if latest_d and not latest_c:
                errors.append(
                    {
                        "code": "edit_of_deleted_touchpoint",
                        "task": s,
                        "path": rel,
                        "deleted_by": sorted(latest_d),
                        "message": (
                            f"Task '{s}' edits '{rel}', which was deleted by upstream task(s) "
                            f"({', '.join(sorted(latest_d))}) and not recreated"
                        ),
                    }
                )
        for rel in task["touchpoints"]["deleted"]:
            cid = path_id(rel)
            latest_c, latest_d = latest_lifecycle_before(s, cid)
            if latest_d and not latest_c:
                errors.append(
                    {
                        "code": "delete_of_deleted_touchpoint",
                        "task": s,
                        "path": rel,
                        "deleted_by": sorted(latest_d),
                        "message": (
                            f"Task '{s}' deletes '{rel}', which was already deleted by upstream task(s) "
                            f"({', '.join(sorted(latest_d))}) and not recreated"
                        ),
                    }
                )

    if repo is None:
        return

    # 3. Repository-aware filesystem checks respecting ordered completed vs unfinished operations.
    done_slugs = {t["slug"] for t in normalized_tasks if t["status"] == "done"}

    # Check latest completed lifecycle state against current disk for every path touched by done tasks.
    done_paths = {cid for cid, ss in created_by.items() if ss & done_slugs} | {
        cid for cid, ss in deleted_by.items() if ss & done_slugs
    }
    done_latest_state: dict[str, str] = {}
    for cid in done_paths:
        done_ops = (created_by.get(cid, set()) | deleted_by.get(cid, set())) & done_slugs
        latest_done = maximal_tasks(done_ops)
        has_create = bool(latest_done & created_by.get(cid, set()))
        has_delete = bool(latest_done & deleted_by.get(cid, set()))
        if has_create and not has_delete:
            done_latest_state[cid] = "present"
        elif has_delete and not has_create:
            done_latest_state[cid] = "absent"

    for task in normalized_tasks:
        if not task["_touchpoints_declared"] or task["touchpoints"] is None:
            continue
        s = task["slug"]
        for bucket in ("existing", "new", "deleted"):
            for rel in task["touchpoints"][bucket]:
                resolved, path_err = check_path_in_repo(repo, rel, s, bucket)
                if path_err or resolved is None:
                    if path_err:
                        errors.append(path_err)
                    continue
                cid = path_id(rel)
                latest_c, latest_d = latest_lifecycle_before(s, cid)
                exists_now = resolved.exists()

                if bucket == "existing":
                    if latest_d and not latest_c:
                        continue  # already reported as edit_of_deleted_touchpoint
                    if task["status"] == "done":
                        if not exists_now and done_latest_state.get(cid) != "absent":
                            errors.append(
                                {
                                    "code": "missing_existing_touchpoint",
                                    "task": s,
                                    "path": rel,
                                    "message": (
                                        f"Completed task '{s}': touchpoints.existing path '{rel}' does not exist in --repo"
                                    ),
                                }
                            )
                    else:
                        created_by_unfinished = bool(latest_c) and all(
                            tasks_by_slug[c]["status"] != "done" for c in latest_c
                        )
                        if not exists_now and not created_by_unfinished:
                            errors.append(
                                {
                                    "code": "missing_existing_touchpoint",
                                    "task": s,
                                    "path": rel,
                                    "message": (
                                        f"Task '{s}': touchpoints.existing path '{rel}' does not exist in --repo "
                                        "(and is not created by an unfinished upstream task)"
                                    ),
                                }
                            )

                elif bucket == "new":
                    if task["status"] == "done":
                        # Only require on-disk presence if this completed creation is still the latest done op!
                        if done_latest_state.get(cid) == "present" and not exists_now:
                            done_creators = maximal_tasks(
                                (created_by.get(cid, set()) | deleted_by.get(cid, set())) & done_slugs
                            )
                            if s in done_creators:
                                errors.append(
                                    {
                                        "code": "missing_completed_new_touchpoint",
                                        "task": s,
                                        "path": rel,
                                        "message": (
                                            f"Completed task '{s}' created '{rel}' (latest completed state), "
                                            "but that path does not exist in --repo"
                                        ),
                                    }
                                )
                    else:
                        deleted_by_unfinished = bool(latest_d) and not latest_c and all(
                            tasks_by_slug[d]["status"] != "done" for d in latest_d
                        )
                        if exists_now and not deleted_by_unfinished:
                            warnings.append(
                                {
                                    "code": "new_touchpoint_already_exists",
                                    "task": s,
                                    "path": rel,
                                    "message": f"Task '{s}': touchpoints.new path '{rel}' already exists in --repo",
                                }
                            )

                elif bucket == "deleted":
                    if latest_d and not latest_c:
                        continue  # already reported as delete_of_deleted_touchpoint
                    if task["status"] == "done":
                        if done_latest_state.get(cid) == "absent" and exists_now:
                            done_deleters = maximal_tasks(
                                (created_by.get(cid, set()) | deleted_by.get(cid, set())) & done_slugs
                            )
                            if s in done_deleters:
                                warnings.append(
                                    {
                                        "code": "deleted_touchpoint_still_exists",
                                        "task": s,
                                        "path": rel,
                                        "message": (
                                            f"Completed task '{s}' deleted '{rel}' (latest completed state), "
                                            "but it still exists in --repo"
                                        ),
                                    }
                                )
                    else:
                        created_by_unfinished = bool(latest_c) and all(
                            tasks_by_slug[c]["status"] != "done" for c in latest_c
                        )
                        if not exists_now and not created_by_unfinished:
                            errors.append(
                                {
                                    "code": "missing_deleted_touchpoint",
                                    "task": s,
                                    "path": rel,
                                    "message": f"Task '{s}': touchpoints.deleted path '{rel}' does not exist in --repo",
                                }
                            )


def reconcile_obligations_and_assembly(
    normalized_tasks: list[dict[str, Any]],
    tasks_by_slug: dict[str, dict[str, Any]],
    requirements: dict[str, dict[str, Any]],
    ancestors: dict[str, set[str]],
    has_cycle: bool,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, list[str]]], dict[str, list[str]]]:
    """Reconcile requirement implementation/verification reachability, scenarios, and assembled verification."""
    coverage: dict[str, dict[str, list[str]]] = {
        rid: {"implements": [], "verifies": []} for rid in sorted(requirements)
    }
    for task in normalized_tasks:
        s = task["slug"]
        for rid in task["implements"]:
            if rid not in requirements:
                errors.append(
                    {
                        "code": "unknown_requirement",
                        "task": s,
                        "field": "implements",
                        "requirement": rid,
                        "message": f"Task '{s}' implements undeclared requirement '{rid}'",
                    }
                )
            else:
                coverage[rid]["implements"].append(s)
        for rid in task["verifies"]:
            if rid not in requirements:
                errors.append(
                    {
                        "code": "unknown_requirement",
                        "task": s,
                        "field": "verifies",
                        "requirement": rid,
                        "message": f"Task '{s}' verifies undeclared requirement '{rid}'",
                    }
                )
            else:
                coverage[rid]["verifies"].append(s)

    # Canonical slug ordering so reordering input tasks never produces spurious diffs.
    for rid in coverage:
        coverage[rid]["implements"].sort()
        coverage[rid]["verifies"].sort()

    # Check requirement implementation, verification, and DAG reachability (verification must observe implementation!).
    for rid, req in requirements.items():
        impl_owners = coverage[rid]["implements"]
        ver_owners = coverage[rid]["verifies"]

        if req["kind"] == "change":
            if not impl_owners:
                errors.append(
                    {
                        "code": "unimplemented_requirement",
                        "requirement": rid,
                        "message": f"Change requirement '{rid}' ({req['summary']}) has no task in 'implements'",
                    }
                )
            else:
                for s in impl_owners:
                    if s in tasks_by_slug and tasks_by_slug[s]["_lens_key"] in ("tidy", "safety net", "spike"):
                        warnings.append(
                            {
                                "code": "lens_implementation_mismatch",
                                "task": s,
                                "requirement": rid,
                                "lens": tasks_by_slug[s]["lens"],
                                "message": (
                                    f"Task '{s}' uses review lens '{tasks_by_slug[s]['lens']}' while claiming "
                                    f"to implement change requirement '{rid}' — verify the lens matches the work"
                                ),
                            }
                        )

        if not ver_owners:
            errors.append(
                {
                    "code": "unverified_requirement",
                    "requirement": rid,
                    "message": f"Requirement '{rid}' ({req['summary']}) has no task in 'verifies'",
                }
            )
        elif req["kind"] == "change" and impl_owners and not has_cycle:
            impl_set = set(impl_owners)
            observing_verifiers = [
                v for v in ver_owners if impl_set <= ({v} | ancestors.get(v, set()))
            ]
            if not observing_verifiers:
                errors.append(
                    {
                        "code": "verification_precedes_implementation",
                        "requirement": rid,
                        "implements": impl_owners,
                        "verifies": ver_owners,
                        "message": (
                            f"Change requirement '{rid}' has no verifier that runs at or after all implementing "
                            f"task(s) ({', '.join(impl_owners)}); current verifier(s): {', '.join(ver_owners)}"
                        ),
                    }
                )

    # Scenario reconciliation (strict even when requirements declare zero scenarios!).
    scenario_to_reqs: dict[str, list[str]] = defaultdict(list)
    for rid, req in requirements.items():
        for sid in req["scenarios"]:
            scenario_to_reqs[sid].append(rid)

    scenario_owners: dict[str, list[str]] = {sid: [] for sid in sorted(scenario_to_reqs)}
    for task in normalized_tasks:
        s = task["slug"]
        for sid in task["scenarios"]:
            if sid not in scenario_to_reqs:
                errors.append(
                    {
                        "code": "unknown_scenario",
                        "task": s,
                        "scenario": sid,
                        "message": f"Task '{s}' references undeclared scenario '{sid}'",
                    }
                )
            else:
                scenario_owners[sid].append(s)

    for sid in scenario_owners:
        scenario_owners[sid].sort()

    for sid, owners in scenario_owners.items():
        if not owners:
            errors.append(
                {
                    "code": "uncovered_scenario",
                    "scenario": sid,
                    "message": f"Declared verification scenario '{sid}' is not owned by any task",
                }
            )
            continue
        if has_cycle:
            continue
        # Every scenario attached to requirement R must be owned by at least one task that verifies R
        # (and for change requirements, runs at or after implements(R)).
        for rid in scenario_to_reqs[sid]:
            req = requirements[rid]
            ver_set = set(coverage[rid]["verifies"])
            impl_set = set(coverage[rid]["implements"])
            valid_owners = [
                o
                for o in owners
                if o in ver_set
                and (req["kind"] != "change" or impl_set <= ({o} | ancestors.get(o, set())))
            ]
            if not valid_owners:
                errors.append(
                    {
                        "code": "scenario_not_verified_against_requirement",
                        "scenario": sid,
                        "requirement": rid,
                        "owners": owners,
                        "message": (
                            f"Scenario '{sid}' (for requirement '{rid}') has no owner that verifies '{rid}' "
                            "at or after its implementation"
                        ),
                    }
                )

    # Flag tasks declaring no requirement/scenario obligations so DELIVERS inspects whether they contribute.
    for task in normalized_tasks:
        if not task["implements"] and not task["verifies"] and not task["scenarios"]:
            warnings.append(
                {
                    "code": "unassigned_task",
                    "task": task["slug"],
                    "message": (
                        f"Task '{task['title']}' ({task['slug']}) declares no implements, verifies, or scenarios — "
                        "confirm under DELIVERS whether it is justified preparatory/spike work or missing obligation links"
                    ),
                }
            )

    # Assembled verification reconciliation (purely obligation & DAG based — ZERO lens exemptions!).
    # On any multi-task plan (>=2 tasks), there must exist AT LEAST ONE task F with verifies_assembled=true
    # whose prerequisite closure ({F} U ancestors(F)) covers EVERY task contributing to the plan
    # (every task with non-empty implements, verifies, or scenarios — or every task if none declared).
    if len(normalized_tasks) >= 2 and not has_cycle:
        assembled_owners = [t["slug"] for t in normalized_tasks if t["verifies_assembled"]]
        if not assembled_owners:
            errors.append(
                {
                    "code": "missing_assembled_verification_owner",
                    "message": (
                        "Multi-task plan (>=2 tasks) must designate at least one task with "
                        "verifies_assembled=true whose prerequisite closure covers all contributing tasks"
                    ),
                }
            )
        else:
            contributing = {
                t["slug"]
                for t in normalized_tasks
                if t["implements"] or t["verifies"] or t["scenarios"]
            }
            if not contributing:
                contributing = {t["slug"] for t in normalized_tasks}

            complete_verifiers = [
                f for f in assembled_owners if contributing <= ({f} | ancestors.get(f, set()))
            ]
            if not complete_verifiers:
                missing_by_owner = {
                    f: sorted(contributing - ({f} | ancestors.get(f, set())))
                    for f in assembled_owners
                }
                errors.append(
                    {
                        "code": "no_complete_assembled_verifier",
                        "assembled_verifiers": assembled_owners,
                        "missing_by_verifier": missing_by_owner,
                        "message": (
                            "No verifies_assembled=true task has a prerequisite closure containing all "
                            f"contributing tasks ({missing_by_owner}); designate a final verifier that depends "
                            "on all contributing branches"
                        ),
                    }
                )

    return coverage, scenario_owners


def validate_spec(spec: dict[str, Any], repo: Path | None = None) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    unknown_top = sorted(set(spec.keys()) - ALLOWED_TOP_KEYS)
    if unknown_top:
        warnings.append(
            {
                "code": "unknown_top_level_fields",
                "fields": unknown_top,
                "message": f"Unknown top-level field(s): {', '.join(unknown_top)}",
            }
        )

    goal = expect_nonempty_str(spec.get("goal")) or ""
    if not goal:
        errors.append({"code": "missing_goal", "message": "Top-level 'goal' must be a non-empty string"})

    context = validate_str_list(spec, "context", None, errors)
    requirements, req_errors = normalize_requirements(spec.get("requirements"))
    errors.extend(req_errors)

    raw_tasks = spec.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        errors.append({"code": "missing_tasks", "message": "Top-level 'tasks' must be a non-empty list"})
        return {
            "ok": False,
            "goal": goal,
            "context": context,
            "errors": errors,
            "warnings": warnings,
            "waves": [],
            "concurrent_write_conflicts": [],
            "coverage": {},
            "scenario_owners": {},
            "summary": {
                "task_count": 0,
                "wave_count": 0,
                "error_count": len(errors),
                "warning_count": len(warnings),
                "max_touchpoints_per_task": 0,
                "max_touchpoints_task": None,
                "undeclared_touchpoints_count": 0,
                "declared_write_conflict_count": 0,
            },
            "_normalized_tasks": [],
            "_tasks_by_slug": {},
            "_requirements": requirements,
            "_ancestors": {},
        }

    normalized_tasks, tasks_by_slug = normalize_tasks(raw_tasks, errors, warnings)
    slugs = [t["slug"] for t in normalized_tasks if t["slug"] in tasks_by_slug]

    deps_map: dict[str, list[str]] = {}
    dependents_map: dict[str, list[str]] = defaultdict(list)
    for task in normalized_tasks:
        s = task["slug"]
        valid_deps: list[str] = []
        for dep in task["depends_on"]:
            dep_slug = dep["task"]
            if dep_slug == s:
                errors.append({"code": "self_dependency", "task": s, "message": f"Task '{s}' cannot depend on itself"})
            elif dep_slug not in tasks_by_slug:
                errors.append(
                    {
                        "code": "unknown_dependency",
                        "task": s,
                        "dependency": dep_slug,
                        "message": f"Task '{s}' depends on unknown task slug '{dep_slug}'",
                    }
                )
            else:
                valid_deps.append(dep_slug)
                dependents_map[dep_slug].append(s)
        deps_map[s] = valid_deps

    # Prerequisite closure for active/done tasks.
    for task in normalized_tasks:
        s = task["slug"]
        if task["status"] in ("done", "in_progress"):
            for dep_slug in deps_map.get(s, ()):
                dep_status = tasks_by_slug[dep_slug]["status"]
                if dep_status != "done":
                    errors.append(
                        {
                            "code": "incomplete_prerequisite_for_status",
                            "task": s,
                            "status": task["status"],
                            "dependency": dep_slug,
                            "dependency_status": dep_status,
                            "message": (
                                f"Task '{s}' is '{task['status']}' while prerequisite '{dep_slug}' is '{dep_status}'"
                            ),
                        }
                    )

    case_insensitive = is_fs_case_insensitive(repo) if repo is not None else (sys.platform in ("darwin", "win32"))
    cycle = find_cycle(slugs, deps_map)
    ancestors: dict[str, set[str]] = {}
    wave_details: list[dict[str, Any]] = []
    concurrent_conflicts: list[dict[str, Any]] = []

    if cycle:
        errors.append(
            {
                "code": "dependency_cycle",
                "cycle": cycle,
                "message": "Dependency cycle detected: " + " -> ".join(cycle),
            }
        )
    else:
        ancestors = compute_ancestors(slugs, deps_map)
        raw_waves = compute_waves(slugs, deps_map)
        concurrent_conflicts = find_declared_overlaps(
            slugs, tasks_by_slug, repo=repo, case_insensitive=case_insensitive, ancestors=ancestors
        )
        for ov in concurrent_conflicts:
            warnings.append(
                {
                    "code": "concurrent_touchpoint_overlap",
                    "tasks": ov["tasks"],
                    "paths": ov["paths"],
                    "message": (
                        f"Concurrently reachable tasks '{ov['titles'][0]}' and '{ov['titles'][1]}' "
                        f"overlap on declared touchpoints ({', '.join(ov['paths'])}) — "
                        "sequence them or separate ownership"
                    ),
                }
            )
        for wave_num, wave_slugs in enumerate(raw_waves, start=1):
            wave_overlaps = find_declared_overlaps(
                wave_slugs, tasks_by_slug, repo=repo, case_insensitive=case_insensitive
            )
            all_declared = all(tasks_by_slug[s]["_touchpoints_declared"] for s in wave_slugs)
            # Known conflict takes precedence over incomplete touchpoints!
            if wave_overlaps:
                no_conflict: bool | None = False
            elif not all_declared:
                no_conflict = None
            else:
                no_conflict = True
            wave_details.append(
                {
                    "wave": wave_num,
                    "tasks": [
                        {
                            "slug": s,
                            "title": tasks_by_slug[s]["title"],
                            "lens": tasks_by_slug[s]["lens"],
                            "status": tasks_by_slug[s]["status"],
                        }
                        for s in wave_slugs
                    ],
                    "no_declared_write_conflict": no_conflict,
                    "overlaps": wave_overlaps,
                }
            )

    if not cycle:
        reconcile_repo_touchpoints(
            normalized_tasks, tasks_by_slug, ancestors, repo, case_insensitive, errors, warnings
        )

    # Just-in-time Tidy advisory lead.
    if len(normalized_tasks) >= 2:
        for task in normalized_tasks:
            if task["_lens_key"] != "tidy":
                continue
            deps_on_me = dependents_map.get(task["slug"], [])
            if not deps_on_me:
                warnings.append(
                    {
                        "code": "orphan_tidy",
                        "task": task["slug"],
                        "message": (
                            f"Tidy task '{task['title']}' has no downstream task depending on it — "
                            "verify it is just-in-time rather than speculative upfront cleanup"
                        ),
                    }
                )
            elif task["_touchpoints_declared"] and task["_all_touchpoints"]:
                tidy_ids = {
                    canonical_path_identity(p, repo, case_insensitive) for p in task["_all_touchpoints"]
                }
                shares_with_dependent = any(
                    bool(
                        tidy_ids
                        & {
                            canonical_path_identity(p, repo, case_insensitive)
                            for p in tasks_by_slug[d]["_all_touchpoints"]
                        }
                    )
                    for d in deps_on_me
                    if d in tasks_by_slug and tasks_by_slug[d]["_touchpoints_declared"]
                )
                if not shares_with_dependent:
                    warnings.append(
                        {
                            "code": "disconnected_tidy",
                            "task": task["slug"],
                            "message": (
                                f"Tidy task '{task['title']}' shares no declared touchpoints with its direct dependents — "
                                "verify it directly simplifies the downstream change"
                            ),
                        }
                    )

    coverage, scenario_owners = reconcile_obligations_and_assembly(
        normalized_tasks, tasks_by_slug, requirements, ancestors, bool(cycle), errors, warnings
    )

    max_tp = 0
    max_tp_task: str | None = None
    undeclared_tp_count = 0
    for task in normalized_tasks:
        if not task["_touchpoints_declared"]:
            undeclared_tp_count += 1
        elif len(task["_all_touchpoints"]) > max_tp:
            max_tp = len(task["_all_touchpoints"])
            max_tp_task = task["slug"]

    return {
        "ok": len(errors) == 0,
        "goal": goal,
        "context": context,
        "errors": errors,
        "warnings": warnings,
        "waves": wave_details,
        "concurrent_write_conflicts": concurrent_conflicts,
        "coverage": coverage,
        "scenario_owners": scenario_owners,
        "summary": {
            "task_count": len(normalized_tasks),
            "wave_count": len(wave_details),
            "error_count": len(errors),
            "warning_count": len(warnings),
            "max_touchpoints_per_task": max_tp,
            "max_touchpoints_task": max_tp_task,
            "undeclared_touchpoints_count": undeclared_tp_count,
            "declared_write_conflict_count": len(concurrent_conflicts),
        },
        "_normalized_tasks": normalized_tasks,
        "_tasks_by_slug": tasks_by_slug,
        "_requirements": requirements,
        "_ancestors": ancestors,
    }


def strip_private(result: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in result.items() if not k.startswith("_")}


# ---------------------------------------------------------------------------
# 4. Rendering, Readiness, Brief Handoff, and Revision Diff
# ---------------------------------------------------------------------------


def mermaid_escape(text: str) -> str:
    return text.replace('"', "'").replace("\n", " ").strip()


def render_mermaid(validation: dict[str, Any]) -> str:
    tasks_by_slug = validation["_tasks_by_slug"]
    waves = validation["waves"]
    lines = ["```mermaid", "flowchart LR"]
    node_ids: dict[str, str] = {}
    counter = 1
    for wave in waves:
        lines.append(f'  subgraph W{wave["wave"]}["Wave {wave["wave"]}"]')
        for item in wave["tasks"]:
            slug = item["slug"]
            nid = f"N{counter}"
            counter += 1
            node_ids[slug] = nid
            label = mermaid_escape(f"[{item['lens']}] {item['title']}")
            lines.append(f'    {nid}["{label}"]')
        lines.append("  end")
    for wave in waves:
        for item in wave["tasks"]:
            slug = item["slug"]
            task = tasks_by_slug[slug]
            for dep in task["depends_on"]:
                if dep["task"] in node_ids and slug in node_ids:
                    lines.append(f"  {node_ids[dep['task']]} --> {node_ids[slug]}")
    lines.append("```")
    return "\n".join(lines)


def format_task_card(
    task: dict[str, Any],
    tasks_by_slug: dict[str, dict[str, Any]],
    requirements: dict[str, dict[str, Any]],
    *,
    context: list[str] | None = None,
    heading: str = "####",
) -> str:
    lines: list[str] = [f"{heading} [{task['lens']}] {task['title']}", ""]
    if context:
        lines.append("- **Context:** " + ", ".join(f"`{c}`" for c in context))
    lines.append(f"- **Single responsibility:** {task['purpose']}")
    lines.append(f"- **Does not change:** {task['preserved']}")
    if task["lens_question"]:
        lines.append(f"- **Primary reviewer question ({task['lens']}):** {task['lens_question']}")
    if task["secondary_constraints"]:
        lines.append("- **Secondary constraints:** " + ", ".join(task["secondary_constraints"]))
    if task["depends_on"]:
        dep_parts = []
        for dep in task["depends_on"]:
            dep_title = tasks_by_slug[dep["task"]]["title"]
            dep_parts.append(f"*{dep_title}* ({dep['needs']})" if dep["needs"] else f"*{dep_title}*")
        lines.append(f"- **Depends on:** {'; '.join(dep_parts)}")
    else:
        lines.append("- **Depends on:** None")
    if task["implements"]:
        impl_parts = [f"`{rid}` ({requirements[rid]['summary']})" for rid in task["implements"]]
        lines.append(f"- **Implements:** {', '.join(impl_parts)}")
    if task["verifies"]:
        ver_parts = [f"`{rid}` ({requirements[rid]['summary']})" for rid in task["verifies"]]
        lines.append(f"- **Verifies:** {', '.join(ver_parts)}")
    if task["scenarios"]:
        lines.append("- **Scenarios:** " + ", ".join(f"`{sc}`" for sc in task["scenarios"]))
    lines.append(f"- **Proof:** {task['proof']}")
    if task["touchpoints"] is not None:
        tp_parts = []
        if task["touchpoints"]["existing"]:
            tp_parts.append("edit " + ", ".join(f"`{p}`" for p in task["touchpoints"]["existing"]))
        if task["touchpoints"]["new"]:
            tp_parts.append("create " + ", ".join(f"`{p}`" for p in task["touchpoints"]["new"]))
        if task["touchpoints"]["deleted"]:
            tp_parts.append("delete " + ", ".join(f"`{p}`" for p in task["touchpoints"]["deleted"]))
        lines.append(f"- **Touchpoints:** {'; '.join(tp_parts) if tp_parts else 'none declared'}")
    review_bits = []
    if task["reading_order"]:
        review_bits.append(task["reading_order"])
    review_bits.append(f"Stop-here safety: {task['stop_here']}")
    lines.append(f"- **Review guide:** {' '.join(review_bits)}")
    if task["verifies_assembled"]:
        lines.append("- **Assembled verification:** Verifies the assembled behavior for its prerequisite scope.")
    if task["status"] != "pending":
        lines.append(f"- **Status:** `{task['status']}`")
    if task["evidence"]:
        lines.append("- **Evidence:** " + "; ".join(task["evidence"]))
    if task["notes"]:
        lines.append(f"- **Notes:** {task['notes']}")
    return "\n".join(lines)


def render_markdown(validation: dict[str, Any]) -> str:
    tasks_by_slug = validation["_tasks_by_slug"]
    requirements = validation["_requirements"]
    waves = validation["waves"]
    context = validation["context"]

    lines: list[str] = [f"# {validation['goal']}", ""]
    if context:
        lines.append("**Context:** " + ", ".join(f"`{c}`" for c in context))
        lines.append("")

    lines.append("## Accepted Requirements")
    lines.append("")
    for rid, req in requirements.items():
        scen = f" (scenarios: {', '.join(f'`{s}`' for s in req['scenarios'])})" if req["scenarios"] else ""
        lines.append(f"- **`{rid}`** (`{req['kind']}`): {req['summary']}{scen}")
    lines.append("")

    lines.append("## Plan Overview")
    lines.append("")
    lines.append("| Wave | Lens | Task | Depends on | Implements | Verifies | Status |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for wave in waves:
        for item in wave["tasks"]:
            t = tasks_by_slug[item["slug"]]
            dep_titles = ", ".join(tasks_by_slug[d["task"]]["title"] for d in t["depends_on"]) or "—"
            impl = ", ".join(f"`{c}`" for c in t["implements"]) or "—"
            ver = ", ".join(f"`{c}`" for c in t["verifies"]) or "—"
            lines.append(
                f"| {wave['wave']} | `{t['lens']}` | {t['title']} | {dep_titles} | {impl} | {ver} | `{t['status']}` |"
            )
    lines.append("")

    if len(validation["_normalized_tasks"]) >= 2:
        lines.append("## Dependency Graph")
        lines.append("")
        lines.append(render_mermaid(validation))
        lines.append("")

    lines.append("## Tasks")
    lines.append("")
    for wave in waves:
        note = ""
        if len(wave["tasks"]) >= 2:
            if wave["no_declared_write_conflict"] is True:
                note = " — no declared write conflict"
            elif wave["no_declared_write_conflict"] is False:
                note = " — declared write overlap (sequence or separate ownership)"
            else:
                note = " — touchpoints incomplete"
        lines.append(f"### Wave {wave['wave']}{note}")
        lines.append("")
        for item in wave["tasks"]:
            lines.append(format_task_card(tasks_by_slug[item["slug"]], tasks_by_slug, requirements))
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def stamp_generated(body: str, *, progressed: bool) -> str:
    clean = body.rstrip("\n") + "\n"
    digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:16]
    flag = "1" if progressed else "0"
    return f"{clean}\n<!-- decompose-digest:{digest}:progressed={flag} -->\n"


def inspect_generated_file(path: Path) -> tuple[bool, bool]:
    """Return (is_unmodified_generated, is_progressed)."""
    existing = path.read_text(encoding="utf-8")
    match = DIGEST_COMMENT_RE.search(existing)
    if not match:
        return False, True
    body = existing[: match.start()].rstrip("\n") + "\n"
    expected = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    if match.group(1) != expected:
        return False, True
    return True, (match.group(2) == "1")


def safe_write_generated(path: Path, body: str, *, progressed: bool, force: bool) -> str:
    stamped = stamp_generated(body, progressed=progressed)
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if existing == stamped:
            return "unchanged"
        unmodified, existing_progressed = inspect_generated_file(path)
        if not force:
            if not unmodified:
                raise DecomposeError(
                    f"Refusing to overwrite manually modified record {path} without --force "
                    "(reconcile recorded progress/evidence into the spec first)"
                )
            if existing_progressed:
                raise DecomposeError(
                    f"Refusing to overwrite generated record {path} carrying execution progress/evidence without --force "
                    "(verify baseline reconciliation with diff before forcing regeneration)"
                )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stamped, encoding="utf-8")
    return "written"


def task_has_progress(task: dict[str, Any]) -> bool:
    return task["status"] != "pending" or bool(task["evidence"])


def render_files(validation: dict[str, Any], out_dir: Path, *, force: bool) -> dict[str, Any]:
    tasks_by_slug = validation["_tasks_by_slug"]
    requirements = validation["_requirements"]
    waves = validation["waves"]
    context = validation["context"]

    planned: list[tuple[Path, str, bool]] = []
    seen_out_names: dict[str, str] = {}

    index_lines: list[str] = [f"# {validation['goal']}", ""]
    if context:
        index_lines.append("**Context:** " + ", ".join(f"`{c}`" for c in context))
        index_lines.append("")
    index_lines.append("| Wave | Lens | Task | Depends on | Implements | Verifies | Status |")
    index_lines.append("| --- | --- | --- | --- | --- | --- | --- |")

    index_name = "README.md"
    seen_out_names[index_name.casefold()] = index_name
    any_progressed = any(task_has_progress(t) for t in validation["_normalized_tasks"])

    for wave in waves:
        for item in wave["tasks"]:
            t = tasks_by_slug[item["slug"]]
            filename = f"{t['slug']}.md"
            if filename.casefold() in seen_out_names:
                raise DecomposeError(
                    f"Output filename collision: '{filename}' collides with '{seen_out_names[filename.casefold()]}'"
                )
            seen_out_names[filename.casefold()] = filename
            file_path = out_dir / filename
            card = format_task_card(t, tasks_by_slug, requirements, context=context, heading="#") + "\n"
            planned.append((file_path, card, task_has_progress(t)))
            dep_titles = ", ".join(tasks_by_slug[d["task"]]["title"] for d in t["depends_on"]) or "—"
            impl = ", ".join(f"`{c}`" for c in t["implements"]) or "—"
            ver = ", ".join(f"`{c}`" for c in t["verifies"]) or "—"
            index_lines.append(
                f"| {wave['wave']} | `{t['lens']}` | [{t['title']}]({filename}) | {dep_titles} | {impl} | {ver} | `{t['status']}` |"
            )

    if len(validation["_normalized_tasks"]) >= 2:
        index_lines.extend(["", "## Dependency Graph", "", render_mermaid(validation)])

    index_path = out_dir / index_name
    planned.insert(0, (index_path, "\n".join(index_lines).rstrip() + "\n", any_progressed))

    # Preflight all manually modified or progressed records before writing any file.
    if not force:
        conflicts: list[str] = []
        for p, body, prog in planned:
            if not p.exists():
                continue
            if p.read_text(encoding="utf-8") == stamp_generated(body, progressed=prog):
                continue
            unmodified, existing_progressed = inspect_generated_file(p)
            if not unmodified or existing_progressed:
                conflicts.append(str(p))
        if conflicts:
            raise DecomposeError(
                "Refusing to overwrite modified or progressed task record(s) without --force: "
                + ", ".join(conflicts)
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for file_path, body, prog in planned:
        safe_write_generated(file_path, body, progressed=prog, force=force)
        written.append(str(file_path))
    return {"out_dir": str(out_dir), "files": written}


def cmd_validate(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    spec = load_json_file(Path(args.spec).expanduser())
    repo = Path(args.repo).expanduser() if args.repo else None
    if repo is not None and not repo.is_dir():
        raise DecomposeError(f"--repo does not exist or is not a directory: {repo}")
    res = validate_spec(spec, repo=repo)
    clean = strip_private(res)
    exit_code = 0 if res["ok"] and (not args.strict_warnings or not res["warnings"]) else 1
    return clean, exit_code


def cmd_render(args: argparse.Namespace) -> tuple[dict[str, Any] | str, int]:
    spec = load_json_file(Path(args.spec).expanduser())
    repo = Path(args.repo).expanduser() if args.repo else None
    if repo is not None and not repo.is_dir():
        raise DecomposeError(f"--repo does not exist or is not a directory: {repo}")
    res = validate_spec(spec, repo=repo)
    if not res["ok"]:
        return strip_private(res), 1

    any_progressed = any(task_has_progress(t) for t in res["_normalized_tasks"])

    if args.format == "mermaid":
        text = render_mermaid(res) + "\n"
        if args.out:
            out_path = Path(args.out).expanduser()
            state = safe_write_generated(out_path, text, progressed=False, force=args.force)
            return {"written": str(out_path), "state": state, "format": "mermaid"}, 0
        return text, 0

    if args.format == "md":
        text = render_markdown(res)
        if args.out:
            out_path = Path(args.out).expanduser()
            state = safe_write_generated(out_path, text, progressed=any_progressed, force=args.force)
            return {"written": str(out_path), "state": state, "format": "md", "warnings": res["warnings"]}, 0
        return text, 0

    if args.format == "files":
        if not args.out:
            raise DecomposeError("--format files requires --out <directory>")
        info = render_files(res, Path(args.out).expanduser(), force=args.force)
        info["warnings"] = res["warnings"]
        return info, 0

    raise DecomposeError(f"Unsupported format: {args.format}")


def cmd_ready(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    spec = load_json_file(Path(args.spec).expanduser())
    repo = Path(args.repo).expanduser() if args.repo else None
    if repo is not None and not repo.is_dir():
        raise DecomposeError(f"--repo does not exist or is not a directory: {repo}")

    # Apply --done overrides BEFORE full validation (including --repo and prerequisite closure)
    # so --done is guaranteed mathematically equivalent to persisted status='done'.
    done_override = set(args.done or [])
    if done_override:
        raw_tasks = spec.get("tasks")
        if isinstance(raw_tasks, list):
            known_slugs = {
                t["slug"].strip()
                for t in raw_tasks
                if isinstance(t, dict) and isinstance(t.get("slug"), str) and t["slug"].strip()
            }
            unknown_done = sorted(s for s in done_override if s not in known_slugs)
            if unknown_done:
                raise DecomposeError(f"Unknown task slug(s) in --done: {', '.join(unknown_done)}")
            spec = json.loads(json.dumps(spec))
            for t in spec["tasks"]:
                if isinstance(t, dict) and isinstance(t.get("slug"), str) and t["slug"].strip() in done_override:
                    t["status"] = "done"

    res = validate_spec(spec, repo=repo)
    if not res["ok"]:
        return strip_private(res), 1

    tasks_by_slug = res["_tasks_by_slug"]
    effective_done = {s for s, t in tasks_by_slug.items() if t["status"] == "done"}
    in_progress_slugs = [s for s, t in tasks_by_slug.items() if t["status"] == "in_progress"]

    ready_slugs: list[str] = []
    provisional_tasks: list[dict[str, Any]] = []
    explicitly_blocked: list[dict[str, Any]] = []
    waiting_on_prerequisites: list[dict[str, Any]] = []

    for wave in res["waves"]:
        for item in wave["tasks"]:
            slug = item["slug"]
            t = tasks_by_slug[slug]
            if slug in effective_done or t["status"] == "in_progress":
                continue
            unmet = [d["task"] for d in t["depends_on"] if d["task"] not in effective_done]
            if t["status"] == "blocked":
                explicitly_blocked.append(
                    {
                        "slug": slug,
                        "title": t["title"],
                        "notes": t["notes"],
                        "waiting_on": [{"slug": u, "title": tasks_by_slug[u]["title"]} for u in unmet],
                    }
                )
                continue
            if t["status"] == "provisional":
                provisional_tasks.append(
                    {
                        "slug": slug,
                        "title": t["title"],
                        "prerequisites_done": len(unmet) == 0,
                        "waiting_on": [{"slug": u, "title": tasks_by_slug[u]["title"]} for u in unmet],
                        "reason": "Provisional tasks require explicit reassessment before starting",
                    }
                )
                continue
            if not unmet:
                ready_slugs.append(slug)
            else:
                waiting_on_prerequisites.append(
                    {
                        "slug": slug,
                        "title": t["title"],
                        "waiting_on": [{"slug": u, "title": tasks_by_slug[u]["title"]} for u in unmet],
                    }
                )

    case_insensitive = is_fs_case_insensitive(repo) if repo is not None else (sys.platform in ("darwin", "win32"))
    ready_overlaps = find_declared_overlaps(
        ready_slugs, tasks_by_slug, repo=repo, case_insensitive=case_insensitive
    )

    active_overlaps: list[dict[str, Any]] = []
    for r_slug in ready_slugs:
        rt = tasks_by_slug[r_slug]
        if not rt["_touchpoints_declared"] or not rt["_all_touchpoints"]:
            continue
        r_map = {canonical_path_identity(p, repo, case_insensitive): p for p in rt["_all_touchpoints"]}
        for a_slug in in_progress_slugs:
            at = tasks_by_slug[a_slug]
            if not at["_touchpoints_declared"] or not at["_all_touchpoints"]:
                continue
            a_map = {canonical_path_identity(p, repo, case_insensitive): p for p in at["_all_touchpoints"]}
            shared_ids = sorted(set(r_map) & set(a_map))
            if shared_ids:
                paths = sorted({r_map[cid] for cid in shared_ids} | {a_map[cid] for cid in shared_ids})
                active_overlaps.append(
                    {
                        "ready_task": r_slug,
                        "in_progress_task": a_slug,
                        "titles": [rt["title"], at["title"]],
                        "paths": paths,
                    }
                )

    conflicting_ready = {s for ov in ready_overlaps for s in ov["tasks"]} | {
        ov["ready_task"] for ov in active_overlaps
    }
    any_active_undeclared = any(not tasks_by_slug[s]["_touchpoints_declared"] for s in in_progress_slugs)
    undeclared_ready_slugs = {s for s in ready_slugs if not tasks_by_slug[s]["_touchpoints_declared"]}

    ready_rows = []
    for s in ready_slugs:
        t = tasks_by_slug[s]
        other_ready_undeclared = bool(undeclared_ready_slugs - {s})
        if s in conflicting_ready:
            no_conflict: bool | None = False
        elif not t["_touchpoints_declared"] or any_active_undeclared or other_ready_undeclared:
            no_conflict = None
        else:
            no_conflict = True
        ready_rows.append(
            {
                "slug": s,
                "title": t["title"],
                "lens": t["lens"],
                "status": t["status"],
                "touchpoints_declared": t["_touchpoints_declared"],
                "no_declared_write_conflict": no_conflict,
                "touchpoints": t["_all_touchpoints"],
            }
        )

    return (
        {
            "ok": True,
            "goal": res["goal"],
            "done_count": len(effective_done),
            "in_progress": [
                {"slug": s, "title": tasks_by_slug[s]["title"], "touchpoints": tasks_by_slug[s]["_all_touchpoints"]}
                for s in in_progress_slugs
            ],
            "total_count": len(tasks_by_slug),
            "ready": ready_rows,
            "ready_write_conflicts": ready_overlaps,
            "active_write_conflicts": active_overlaps,
            "provisional": provisional_tasks,
            "explicitly_blocked": explicitly_blocked,
            "waiting_on_prerequisites": waiting_on_prerequisites,
            "note": (
                "no_declared_write_conflict checks only declared file-path overlap (with symlink and "
                "filesystem-case awareness) against ready peers and in-progress tasks; confirm independent "
                "contracts, migrations, and test environments before running tasks concurrently."
            ),
        },
        0,
    )


def cmd_brief(args: argparse.Namespace) -> tuple[dict[str, Any] | str, int]:
    spec = load_json_file(Path(args.spec).expanduser())
    res = validate_spec(spec)
    if not res["ok"]:
        return strip_private(res), 1

    tasks_by_slug = res["_tasks_by_slug"]
    requirements = res["_requirements"]
    slug = args.task.strip()
    if slug not in tasks_by_slug:
        raise DecomposeError(f"Unknown task slug '{slug}'")

    task = tasks_by_slug[slug]
    dependents = [
        {"slug": other["slug"], "title": other["title"]}
        for other in res["_normalized_tasks"]
        if any(d["task"] == slug for d in other["depends_on"])
    ]
    if args.format == "md":
        return format_task_card(task, tasks_by_slug, requirements, context=res["context"], heading="#") + "\n", 0

    return (
        {
            "goal": res["goal"],
            "context": res["context"],
            "slug": task["slug"],
            "title": task["title"],
            "lens": task["lens"],
            "reviewer_focus": task["lens_question"],
            "secondary_constraints": task["secondary_constraints"],
            "single_responsibility": task["purpose"],
            "preserved": task["preserved"],
            "proof": task["proof"],
            "stop_here": task["stop_here"],
            "depends_on": [
                {
                    "slug": d["task"],
                    "title": tasks_by_slug[d["task"]]["title"],
                    "needs": d["needs"],
                }
                for d in task["depends_on"]
            ],
            "unlocks": dependents,
            "implements": [requirements[rid] for rid in task["implements"]],
            "verifies": [requirements[rid] for rid in task["verifies"]],
            "scenarios": task["scenarios"],
            "touchpoints": task["touchpoints"],
            "reading_order": task["reading_order"],
            "verifies_assembled": task["verifies_assembled"],
            "status": task["status"],
            "evidence": task["evidence"],
            "notes": task["notes"],
        },
        0,
    )


def cmd_diff(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    old_spec = load_json_file(Path(args.old).expanduser())
    new_spec = load_json_file(Path(args.new).expanduser())
    repo = Path(args.repo).expanduser() if args.repo else None
    if repo is not None and not repo.is_dir():
        raise DecomposeError(f"--repo does not exist or is not a directory: {repo}")

    # Baseline receives structural validation (historical repo state may differ); new receives --repo validation.
    old_res = validate_spec(old_spec)
    new_res = validate_spec(new_spec, repo=repo)

    errors: list[dict[str, Any]] = []
    if not old_res["ok"]:
        for err in old_res["errors"]:
            errors.append({"source": "old", **err})
    if not new_res["ok"]:
        for err in new_res["errors"]:
            errors.append({"source": "new", **err})

    old_tasks = old_res["_tasks_by_slug"]
    new_tasks = new_res["_tasks_by_slug"]
    old_reqs = old_res["_requirements"]
    new_reqs = new_res["_requirements"]

    # 1. Accepted obligations check (goal, context, requirements IDs + meanings).
    obligations_changed: list[dict[str, Any]] = []
    if old_res["goal"] != new_res["goal"]:
        obligations_changed.append({"field": "goal", "old": old_res["goal"], "new": new_res["goal"]})
        if not args.reconcile_obligations:
            errors.append(
                {
                    "code": "goal_changed",
                    "message": "Top-level 'goal' changed relative to baseline (pass --reconcile-obligations if explicitly approved)",
                }
            )
    if old_res["context"] != new_res["context"]:
        obligations_changed.append({"field": "context", "old": old_res["context"], "new": new_res["context"]})

    dropped_reqs = sorted(set(old_reqs) - set(new_reqs))
    added_reqs = sorted(set(new_reqs) - set(old_reqs))
    mutated_reqs: list[dict[str, Any]] = []

    for rid in dropped_reqs:
        obligations_changed.append({"field": f"requirement:{rid}", "change": "dropped", "old": old_reqs[rid]})
        if not args.reconcile_obligations:
            errors.append(
                {
                    "code": "requirement_dropped",
                    "requirement": rid,
                    "message": f"Accepted requirement '{rid}' was dropped in the revised plan",
                }
            )

    for rid in sorted(set(old_reqs) & set(new_reqs)):
        if old_reqs[rid] != new_reqs[rid]:
            mutated_reqs.append({"id": rid, "old": old_reqs[rid], "new": new_reqs[rid]})
            obligations_changed.append(
                {"field": f"requirement:{rid}", "change": "mutated", "old": old_reqs[rid], "new": new_reqs[rid]}
            )
            if not args.reconcile_obligations:
                errors.append(
                    {
                        "code": "requirement_mutated",
                        "requirement": rid,
                        "message": (
                            f"Accepted requirement '{rid}' changed summary/kind/scenarios "
                            "(pass --reconcile-obligations if explicitly approved)"
                        ),
                    }
                )
            else:
                # 1. Never rewrite the meaning of a requirement already claimed by a completed task;
                #    introduce a superseding requirement ID instead so historical briefs stay true.
                old_done_claimants = sorted(
                    {
                        s
                        for s in (
                            old_res["coverage"].get(rid, {}).get("implements", [])
                            + old_res["coverage"].get(rid, {}).get("verifies", [])
                        )
                        if s in old_tasks and old_tasks[s]["status"] == "done"
                    }
                )
                if old_done_claimants:
                    errors.append(
                        {
                            "code": "cannot_mutate_completed_requirement",
                            "requirement": rid,
                            "done_tasks": old_done_claimants,
                            "message": (
                                f"Requirement '{rid}' is referenced by already-completed task(s) "
                                f"({', '.join(old_done_claimants)}); keep '{rid}' intact for historical truth "
                                "and introduce a new superseding requirement ID instead"
                            ),
                        }
                    )
                else:
                    # 2. Require an unfinished verifier in --new that actually observes implements(rid),
                    #    AND require fresh unfinished ownership for every declared scenario on rid.
                    req_new = new_reqs[rid]
                    new_impls = set(new_res["coverage"].get(rid, {}).get("implements", []))
                    new_vers = new_res["coverage"].get(rid, {}).get("verifies", [])
                    new_anc = new_res["_ancestors"]

                    fresh_applicable_verifiers = [
                        v
                        for v in new_vers
                        if v in new_tasks
                        and new_tasks[v]["status"] != "done"
                        and (req_new["kind"] != "change" or new_impls <= ({v} | new_anc.get(v, set())))
                    ]
                    if not fresh_applicable_verifiers:
                        errors.append(
                            {
                                "code": "reconciled_requirement_lacks_fresh_verification",
                                "requirement": rid,
                                "verifies": new_vers,
                                "message": (
                                    f"Reconciled requirement '{rid}' changed meaning and requires an unfinished "
                                    "verifier whose prerequisite closure observes all implementing tasks"
                                ),
                            }
                        )
                    for sid in req_new["scenarios"]:
                        sc_owners = new_res["scenario_owners"].get(sid, [])
                        fresh_sc_owners = [
                            o
                            for o in sc_owners
                            if o in new_tasks
                            and new_tasks[o]["status"] != "done"
                            and o in set(new_vers)
                            and (req_new["kind"] != "change" or new_impls <= ({o} | new_anc.get(o, set())))
                        ]
                        if not fresh_sc_owners:
                            errors.append(
                                {
                                    "code": "reconciled_scenario_lacks_fresh_verification",
                                    "requirement": rid,
                                    "scenario": sid,
                                    "message": (
                                        f"Reconciled requirement '{rid}' scenario '{sid}' requires an unfinished "
                                        "owner that verifies the updated requirement at or after implementation"
                                    ),
                                }
                            )

    # 2. Task comparison: done contract immutable; recorded evidence preserved across ALL statuses!
    added = sorted(set(new_tasks) - set(old_tasks))
    removed = sorted(set(old_tasks) - set(new_tasks))
    changed: list[dict[str, Any]] = []
    dep_changes: list[dict[str, Any]] = []

    for slug in removed:
        ot = old_tasks[slug]
        if ot["status"] == "done":
            errors.append(
                {
                    "code": "completed_task_removed",
                    "task": slug,
                    "title": ot["title"],
                    "message": f"Completed task '{ot['title']}' ({slug}) was removed in the revised plan",
                }
            )
        elif ot["evidence"]:
            errors.append(
                {
                    "code": "task_with_evidence_removed",
                    "task": slug,
                    "title": ot["title"],
                    "evidence_count": len(ot["evidence"]),
                    "message": (
                        f"Task '{ot['title']}' ({slug}) carries recorded evidence and was removed; "
                        "preserve or archive its evidence explicitly before removing"
                    ),
                }
            )

    for slug in sorted(set(old_tasks) & set(new_tasks)):
        ot = old_tasks[slug]
        nt = new_tasks[slug]
        contract_diffs = [f for f in IMMUTABLE_DONE_FIELDS if ot[f] != nt[f]]
        meta_diffs = [f for f in ("evidence", "notes") if ot[f] != nt[f]]

        if ot["depends_on"] != nt["depends_on"]:
            old_dep_slugs = [d["task"] for d in ot["depends_on"]]
            new_dep_slugs = [d["task"] for d in nt["depends_on"]]
            dep_changes.append(
                {
                    "task": slug,
                    "title": nt["title"],
                    "edges_changed": old_dep_slugs != new_dep_slugs,
                    "old": ot["depends_on"],
                    "new": nt["depends_on"],
                }
            )

        if contract_diffs or meta_diffs:
            changed.append(
                {
                    "slug": slug,
                    "title": nt["title"],
                    "changed_contract_fields": contract_diffs,
                    "changed_metadata_fields": meta_diffs,
                }
            )

        if ot["status"] == "done" and contract_diffs:
            errors.append(
                {
                    "code": "completed_task_mutated",
                    "task": slug,
                    "changed_fields": contract_diffs,
                    "message": (
                        f"Completed task '{ot['title']}' ({slug}) mutated immutable contract field(s): "
                        + ", ".join(contract_diffs)
                    ),
                }
            )

        # Evidence is append-only across ALL statuses (in_progress, done, pending, etc.)!
        old_ev = ot["evidence"]
        new_ev = nt["evidence"]
        if old_ev and new_ev[: len(old_ev)] != old_ev:
            errors.append(
                {
                    "code": "recorded_evidence_mutated",
                    "task": slug,
                    "status": nt["status"],
                    "message": (
                        f"Task '{ot['title']}' ({slug}) modified or removed recorded evidence "
                        "(recorded execution evidence is append-only)"
                    ),
                }
            )

    # 3. Qualitative ownership movement across requirements and scenarios (sorted sets -> order-independent).
    moved_obligations: list[dict[str, Any]] = []
    for rid in sorted(set(old_reqs) & set(new_reqs)):
        old_cov = old_res["coverage"].get(rid, {"implements": [], "verifies": []})
        new_cov = new_res["coverage"].get(rid, {"implements": [], "verifies": []})
        if old_cov != new_cov:
            moved_obligations.append({"requirement": rid, "old": old_cov, "new": new_cov})

    moved_scenarios: list[dict[str, Any]] = []
    all_sids = sorted(set(old_res["scenario_owners"]) | set(new_res["scenario_owners"]))
    for sid in all_sids:
        old_sc = old_res["scenario_owners"].get(sid, [])
        new_sc = new_res["scenario_owners"].get(sid, [])
        if old_sc != new_sc:
            moved_scenarios.append({"scenario": sid, "old": old_sc, "new": new_sc})

    out = {
        "ok": len(errors) == 0,
        "errors": errors,
        "obligations_changed": obligations_changed,
        "added_requirements": added_reqs,
        "dropped_requirements": dropped_reqs,
        "mutated_requirements": mutated_reqs,
        "moved_obligations": moved_obligations,
        "moved_scenarios": moved_scenarios,
        "added_tasks": [{"slug": s, "title": new_tasks[s]["title"]} for s in added],
        "removed_tasks": [{"slug": s, "title": old_tasks[s]["title"]} for s in removed],
        "changed_tasks": changed,
        "dependency_changes": dep_changes,
        "summary_delta": {
            "task_count": [old_res["summary"]["task_count"], new_res["summary"]["task_count"]],
            "wave_count": [old_res["summary"]["wave_count"], new_res["summary"]["wave_count"]],
            "max_touchpoints_per_task": [
                old_res["summary"]["max_touchpoints_per_task"],
                new_res["summary"]["max_touchpoints_per_task"],
            ],
            "undeclared_touchpoints_count": [
                old_res["summary"]["undeclared_touchpoints_count"],
                new_res["summary"]["undeclared_touchpoints_count"],
            ],
            "declared_write_conflict_count": [
                old_res["summary"]["declared_write_conflict_count"],
                new_res["summary"]["declared_write_conflict_count"],
            ],
        },
    }
    return out, (0 if out["ok"] else 1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    val_p = sub.add_parser("validate", help="validate decomposition structure, lenses, DAG, ownership, and repo paths")
    val_p.add_argument("--spec", required=True, help="path to decomposition JSON spec")
    val_p.add_argument("--repo", help="optional target repository root to verify touchpoints and FS aliases")
    val_p.add_argument("--strict-warnings", action="store_true", help="exit non-zero if any warnings are emitted")

    ren_p = sub.add_parser("render", help="render a validated decomposition to human-readable Markdown or Mermaid")
    ren_p.add_argument("--spec", required=True, help="path to decomposition JSON spec")
    ren_p.add_argument("--repo", help="optional target repository root for path verification")
    ren_p.add_argument("--format", choices=("md", "files", "mermaid"), default="md", help="output format")
    ren_p.add_argument("--out", help="destination file (md/mermaid) or directory (files)")
    ren_p.add_argument("--force", action="store_true", help="allow overwriting manually modified output files")

    rdy_p = sub.add_parser("ready", help="list eligible pending tasks and detect declared write conflicts")
    rdy_p.add_argument("--spec", required=True, help="path to decomposition JSON spec")
    rdy_p.add_argument("--repo", help="optional target repository root for symlink and FS-case alias detection")
    rdy_p.add_argument("--done", action="append", default=None, help="treat additional task slug as done (repeatable)")

    brf_p = sub.add_parser("brief", help="emit a focused ship-ready handoff brief for one task")
    brf_p.add_argument("--spec", required=True, help="path to decomposition JSON spec")
    brf_p.add_argument("--task", required=True, help="task slug")
    brf_p.add_argument("--format", choices=("json", "md"), default="json", help="output format")

    dif_p = sub.add_parser("diff", help="compare a revised decomposition against the accepted baseline")
    dif_p.add_argument("--old", required=True, help="baseline decomposition JSON spec")
    dif_p.add_argument("--new", required=True, help="revised decomposition JSON spec")
    dif_p.add_argument("--repo", help="optional target repository root to validate --new against")
    dif_p.add_argument(
        "--reconcile-obligations",
        action="store_true",
        help="allow explicitly approved goal/requirement changes (still requires fresh verification for mutated requirements)",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "validate": cmd_validate,
        "render": cmd_render,
        "ready": cmd_ready,
        "brief": cmd_brief,
        "diff": cmd_diff,
    }
    try:
        payload, code = handlers[args.subcommand](args)
    except DecomposeError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    if isinstance(payload, str):
        sys.stdout.write(payload)
    else:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
