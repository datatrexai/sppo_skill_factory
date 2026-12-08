# SPPO knowledge MCP server  (version 8: checklist upload, reviewer decisions, run log, package upload and audit trail)
# The same server works on your laptop (Claude Desktop starts it) and in the web app
# (app.py starts it as its own MCP client). Only the client changes.

import csv
import os
from datetime import datetime
from pathlib import Path

from fastmcp import FastMCP

# Folders sit next to mcp_server/, so the project works wherever it lives.
BASE = Path(os.environ.get("SPPO_BASE", Path(__file__).resolve().parent.parent))
KNOWLEDGE = BASE / "knowledge"   # trusted rules (SharePoint stand-in)
INPUT = BASE / "input"           # documents to check
DATA = BASE / "data"             # trackers the server may write to

RAID_FIELDS = ["id", "type", "description", "owner", "due_date", "rating", "status", "source", "last_updated"]
AUDIT_FIELDS = ["timestamp", "action", "entry_id", "approved_by", "details"]
RAID_PREFIX = {"Risk": "R", "Assumption": "A", "Issue": "I", "Dependency": "D"}

mcp = FastMCP("sppo-knowledge")


def _info(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return {
        "source": path.name,
        "version_line": text.splitlines()[0] if text else "",
        "last_modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
    }


# ---------- Read tools: rules ----------

@mcp.tool()
def check_setup() -> dict:
    """Diagnostic: show which folders the server reads and the files it can see."""
    def names(folder: Path) -> list[str]:
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []
    return {"knowledge": names(KNOWLEDGE), "input": names(INPUT), "data": names(DATA)}


@mcp.tool()
def list_sources() -> list[dict]:
    """List every trusted knowledge source, with its version and when it was last changed."""
    return [_info(p) for p in sorted(KNOWLEDGE.glob("*.md"))]


@mcp.tool()
def get_checklist(name: str = "checklist") -> dict:
    """Return a trusted checklist (default: the Phase 3 tollgate checklist) with its version and freshness."""
    path = KNOWLEDGE / f"{name}.md"
    if not path.exists():
        return {"error": f"No source called '{name}'", "available": [p.stem for p in KNOWLEDGE.glob("*.md")]}
    return {**_info(path), "content": path.read_text(encoding="utf-8")}


NOT_CHECKLISTS = {"raid_definitions"}  # knowledge files that are reference material, not review rules


@mcp.tool()
def list_checklists() -> list[dict]:
    """List the checklists a package can be reviewed against (official and uploaded), with versions."""
    return [{"name": p.stem, **_info(p)} for p in sorted(KNOWLEDGE.glob("*.md")) if p.stem not in NOT_CHECKLISTS]


@mcp.tool()
def upload_checklist(name: str, content: str, uploaded_by: str, reason: str) -> dict:
    """WRITE TOOL. Add an uploaded checklist to the rules library as a new, separately named checklist.
    Never replaces the official checklist (use update_library_file for that) and never overwrites:
    a name already in use gets a numbered suffix. Records who, when and why in the audit log."""
    if not uploaded_by.strip() or not reason.strip():
        return {"error": "Refused: an uploaded checklist needs the person's name and a reason."}
    if not content.strip():
        return {"error": "Refused: the checklist is empty."}
    if len(content) > 200_000:
        return {"error": "Refused: the checklist is too large (over 200,000 characters)."}
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name.strip())[:60].strip("_") or "uploaded_checklist"
    if safe in NOT_CHECKLISTS or safe in LIBRARY:
        safe = f"{safe}_uploaded"
    KNOWLEDGE.mkdir(parents=True, exist_ok=True)
    final, n = safe, 2
    while (KNOWLEDGE / f"{final}.md").exists():
        final, n = f"{safe}_{n}", n + 1
    (KNOWLEDGE / f"{final}.md").write_text(content, encoding="utf-8")
    first = content.splitlines()[0][:120]
    now = _audit("upload_checklist", final, uploaded_by, f"{reason} | first line: {first}")
    return {"saved_as": final, "audit": f"logged at {now}, uploaded by {uploaded_by}"}


# ---------- Read tools: documents to check ----------

@mcp.tool()
def list_plans() -> list[str]:
    """List the programme documents waiting to be checked."""
    return sorted(p.stem for p in INPUT.glob("*.md"))


@mcp.tool()
def get_plan(name: str) -> dict:
    """Return one programme document (e.g. 'NVX-417_development_plan') for review."""
    path = INPUT / f"{name}.md"
    if not path.exists():
        return {"error": f"No plan called '{name}'", "available": sorted(p.stem for p in INPUT.glob("*.md"))}
    return {
        "document": path.name,
        "last_modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
        "content": path.read_text(encoding="utf-8"),
    }


@mcp.tool()
def get_raid_log() -> list[dict]:
    """Return the programme RAID log (risks, assumptions, issues, dependencies)."""
    path = DATA / "raid_log.csv"
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ---------- Write tool: only after a named human approves ----------

@mcp.tool()
def add_raid_entry(
    type: str,
    description: str,
    owner: str,
    due_date: str,
    rating: str,
    source: str,
    approved_by: str,
) -> dict:
    """WRITE TOOL. Add one approved entry to the RAID log and record it in the audit log.
    Only call this after a named person has approved the exact entry. approved_by is required."""
    if not approved_by.strip():
        return {"error": "Refused: no approver named. A person must approve every write."}
    if type not in RAID_PREFIX:
        return {"error": f"type must be one of {list(RAID_PREFIX)}"}

    DATA.mkdir(parents=True, exist_ok=True)
    raid_path = DATA / "raid_log.csv"
    rows = get_raid_log()
    prefix = RAID_PREFIX[type]
    n = 1 + sum(1 for r in rows if r.get("id", "").startswith(prefix + "-"))
    entry_id = f"{prefix}-{n:03d}"
    now = datetime.now().isoformat(timespec="seconds")
    new_row = {
        "id": entry_id, "type": type, "description": description, "owner": owner,
        "due_date": due_date, "rating": rating, "status": "Open", "source": source, "last_updated": now,
    }
    write_header = not raid_path.exists()
    with raid_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=RAID_FIELDS)
        if write_header:
            w.writeheader()
        w.writerow(new_row)

    audit_path = DATA / "audit_log.csv"
    write_header = not audit_path.exists()
    with audit_path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=AUDIT_FIELDS)
        if write_header:
            w.writeheader()
        w.writerow({"timestamp": now, "action": "add_raid_entry", "entry_id": entry_id,
                    "approved_by": approved_by, "details": f"{type}: {description}"})
    return {"added": new_row, "audit": f"logged at {now}, approved by {approved_by}"}


SKILLS = BASE / "skills"
HISTORY = BASE / "history"
LIBRARY = {  # the files that may be edited through the app, and where they live
    "checklist": KNOWLEDGE / "checklist.md",
    "raid_definitions": KNOWLEDGE / "raid_definitions.md",
    "tollgate-review": SKILLS / "tollgate-review" / "SKILL.md",
}


@mcp.tool()
def get_skill(name: str = "tollgate-review") -> dict:
    """Return a skill's instructions (SKILL.md) with when it was last changed."""
    path = SKILLS / name / "SKILL.md"
    if not path.exists():
        return {"error": f"No skill called '{name}'"}
    return {"skill": name, "last_modified": datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds"),
            "content": path.read_text(encoding="utf-8")}


@mcp.tool()
def update_library_file(name: str, content: str, changed_by: str, reason: str) -> dict:
    """WRITE TOOL. Save a new version of a library file (checklist, raid_definitions or the
    tollgate-review skill). Keeps the previous version in history/ and records who, when and why."""
    if name not in LIBRARY:
        return {"error": f"'{name}' is not an editable library file. Choose one of {list(LIBRARY)}"}
    if not changed_by.strip() or not reason.strip():
        return {"error": "Refused: a change needs the person's name and a reason."}
    if not content.strip():
        return {"error": "Refused: the new version is empty."}
    path = LIBRARY[name]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    HISTORY.mkdir(parents=True, exist_ok=True)
    if path.exists():
        (HISTORY / f"{name}__{stamp}.md").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    first = content.splitlines()[0][:120] if content else ""
    now = _audit("library_updated", name, changed_by, f"{reason} | new first line: {first}")
    return {"saved": name, "previous_version_kept_as": f"history/{name}__{stamp}.md", "audit": now}


@mcp.tool()
def list_history() -> list[dict]:
    """List earlier versions of library files kept by update_library_file."""
    if not HISTORY.exists():
        return []
    out = []
    for p in sorted(HISTORY.glob("*.md"), reverse=True):
        name, _, stamp = p.stem.partition("__")
        out.append({"file": name, "replaced_at": stamp, "kept_as": f"history/{p.name}"})
    return out


def _audit(action: str, entry_id: str, by: str, details: str) -> str:
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "audit_log.csv"
    now = datetime.now().isoformat(timespec="seconds")
    write_header = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=AUDIT_FIELDS)
        if write_header:
            w.writeheader()
        w.writerow({"timestamp": now, "action": action, "entry_id": entry_id, "approved_by": by, "details": details})
    return now


@mcp.tool()
def upload_plan(name: str, content: str, uploaded_by: str) -> dict:
    """WRITE TOOL. Save an uploaded tollgate package into the input folder and record it in the audit log.
    Never overwrites: a name already in use gets a numbered suffix."""
    if not uploaded_by.strip():
        return {"error": "Refused: no uploader named."}
    if not content.strip():
        return {"error": "Refused: the document is empty."}
    if len(content) > 300_000:
        return {"error": "Refused: the document is too large (over 300,000 characters)."}
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name.strip())[:80].strip("_") or "uploaded_plan"
    INPUT.mkdir(parents=True, exist_ok=True)
    final, n = safe, 2
    while (INPUT / f"{final}.md").exists():
        final, n = f"{safe}_{n}", n + 1
    (INPUT / f"{final}.md").write_text(content, encoding="utf-8")
    now = _audit("upload_plan", final, uploaded_by, f"{len(content):,} characters")
    return {"saved_as": final, "audit": f"logged at {now}, uploaded by {uploaded_by}"}


@mcp.tool()
def record_event(action: str, subject: str, by: str, details: str) -> dict:
    """WRITE TOOL. Record a process step in the audit log (e.g. rules confirmed, review run, findings reviewed)."""
    if not by.strip():
        return {"error": "Refused: no person named."}
    now = _audit(action, subject, by, details)
    return {"logged": now}


@mcp.tool()
def get_audit_log() -> list[dict]:
    """Return the audit trail of every write: who approved what, and when."""
    path = DATA / "audit_log.csv"
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))



# ---------- Runtime evidence: run log and reviewer decisions ----------

RUN_FIELDS = ["timestamp", "run_id", "user", "plan", "plan_sha256", "checklist", "checklist_version",
              "skill_last_modified", "model", "gaps", "unclear", "met", "tool_calls",
              "tp", "fp", "fn", "tn", "precision", "recall"]
REVIEW_FIELDS = ["timestamp", "run_id", "plan", "rule_id", "model_finding", "decision", "reviewer", "note"]


def _append(path: Path, fields: list[str], row: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


@mcp.tool()
def log_run(run: dict, user: str) -> dict:
    """WRITE TOOL. Append one review run to the run log: who, which plan (and its hash), which checklist
    version, which skill version, the counts, and the test metrics when an answer key exists. Append-only."""
    if not user.strip():
        return {"error": "Refused: no user named."}
    now = datetime.now().isoformat(timespec="seconds")
    _append(DATA / "run_log.csv", RUN_FIELDS, {**run, "timestamp": now, "user": user})
    _audit("review_logged", str(run.get("run_id", "")), user, f"{run.get('plan', '')} | {run.get('checklist_version', '')}")
    return {"logged": now}


@mcp.tool()
def get_run_log() -> list[dict]:
    """Return every logged review run, oldest first."""
    return _read(DATA / "run_log.csv")


@mcp.tool()
def record_review(run_id: str, plan: str, decisions: list[dict], reviewer: str) -> dict:
    """WRITE TOOL. Record a reviewer's Accept/Reject decision on each finding of a run.
    Each decision: {"rule_id", "model_finding", "decision": "Accept"|"Reject", "note"}. Append-only."""
    if not reviewer.strip():
        return {"error": "Refused: no reviewer named."}
    bad = [d for d in decisions if d.get("decision") not in ("Accept", "Reject")]
    if bad:
        return {"error": f"Refused: every finding needs Accept or Reject ({len(bad)} missing)."}
    now = datetime.now().isoformat(timespec="seconds")
    for d in decisions:
        _append(DATA / "reviews.csv", REVIEW_FIELDS, {"timestamp": now, "run_id": run_id, "plan": plan,
                "rule_id": d.get("rule_id", ""), "model_finding": d.get("model_finding", ""),
                "decision": d["decision"], "reviewer": reviewer, "note": d.get("note", "")})
    rejected = sum(d["decision"] == "Reject" for d in decisions)
    _audit("findings_reviewed", run_id, reviewer, f"{plan}: {len(decisions) - rejected} accepted, {rejected} rejected")
    return {"recorded": len(decisions), "rejected": rejected, "at": now}


@mcp.tool()
def get_reviews() -> list[dict]:
    """Return every reviewer decision, oldest first. Live precision = accepted GAP flags / all GAP flags."""
    return _read(DATA / "reviews.csv")


if __name__ == "__main__":
    mcp.run()
