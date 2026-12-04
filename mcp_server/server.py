# SPPO knowledge MCP server  (version 5: cloud-ready paths, RAID write tool)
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


@mcp.tool()
def get_audit_log() -> list[dict]:
    """Return the audit trail of every write: who approved what, and when."""
    path = DATA / "audit_log.csv"
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


if __name__ == "__main__":
    mcp.run()
