"""SPPO tollgate review: a live demo of the skill-factory pattern.

1 · Business provides  -> knowledge/ (rules) and input/ (plans), served by the MCP server
2 · You build          -> skills/tollgate-review/SKILL.md + mcp_server/server.py
3 · Claude runs it     -> this app is an MCP client; Claude (Anthropic API) calls the read tools
4 · Output and proof   -> gap table, scored against evals/answer_keys.json; RAID write needs human approval
All programmes and data are fictional.
"""

import asyncio
import hashlib
import json
import math
import sys
import uuid
from datetime import datetime
from pathlib import Path

import anthropic
import pandas as pd
import streamlit as st
from fastmcp import Client
from fastmcp.client.transports import PythonStdioTransport

BASE = Path(__file__).resolve().parent
SERVER = BASE / "mcp_server" / "server.py"
SKILL = BASE / "skills" / "tollgate-review" / "SKILL.md"
ANSWER_KEYS = json.loads((BASE / "evals" / "answer_keys.json").read_text(encoding="utf-8"))
MODEL = "claude-sonnet-5-5"
MAX_RUNS_PER_SESSION = 10

# Least privilege: Claude only gets the READ tools. The write tool is called by the app,
# and only after a named person approves the exact entry.
READ_TOOLS = {"check_setup", "list_sources", "get_checklist", "list_checklists", "list_plans", "get_plan", "get_raid_log"}
APP_READ_TOOLS = {"get_skill", "list_history", "get_audit_log", "get_run_log", "get_reviews"}
WRITE_TOOLS = {"add_raid_entry", "upload_plan", "upload_checklist", "record_event", "update_library_file",
               "log_run", "record_review"}
DEFAULT_CHECKLIST = "checklist"   # the answer keys were written against this checklist

OUTPUT_SPEC = """
## Output for this app
Do not use template.md here. When you have finished, reply with ONLY one JSON object and no other text:
{"checklist_version": "<the version line get_checklist returned>",
 "plan": "<plan name>",
 "rows": [{"id": "TG-01", "criterion": "...", "status": "MET|GAP|UNCLEAR",
           "evidence": "exact quote, or 'No evidence found'",
           "confidence": "HIGH|NEEDS HUMAN CHECK", "action": "short action, or ''"}],
 "summary": "one sentence",
 "raid_proposals": [{"type": "Risk|Issue|Assumption|Dependency", "description": "...",
                     "owner": "a role named in the plan, or 'To be assigned'",
                     "due_date": "YYYY-MM-DD", "rating": "High|Medium|Low",
                     "source": "tollgate review finding TG-xx"}]}
Give one row for every checklist item. Propose at most 5 RAID entries, only for GAP items.
Classify them using the RAID definitions: call get_checklist with name "raid_definitions".
You cannot write to the RAID log. A person approves each proposal.
"""


# ---------------- MCP client helpers ----------------

def _transport():
    return PythonStdioTransport(script_path=str(SERVER), python_cmd=sys.executable)


def _text(result) -> str:
    content = getattr(result, "content", result) or []
    return "\n".join(getattr(c, "text", str(c)) for c in content)


def _schema(tool) -> dict:
    return getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {"type": "object", "properties": {}}


async def _call(name: str, args: dict) -> str:
    async with Client(_transport()) as c:
        return _text(await c.call_tool(name, args))


def mcp_call(name: str, args: dict | None = None):
    """Call one MCP tool and return its JSON result (or text)."""
    text = asyncio.run(_call(name, args or {}))
    if not text.strip():
        return []
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def as_rows(value) -> list:
    return value if isinstance(value, list) else []


@st.cache_data(ttl=60, show_spinner=False)
def tool_catalog() -> list[tuple[str, str]]:
    async def _list():
        async with Client(_transport()) as c:
            return await c.list_tools()
    return [(t.name, t.description or "") for t in asyncio.run(_list())]


def mcp_status() -> tuple[bool, str]:
    try:
        return True, "Online"
    except Exception:
        return False, "Offline"


@st.cache_data(ttl=120, show_spinner=False)
def claude_status(_key: str, key_set: bool) -> tuple[bool | None, str]:
    """Cheap check (no tokens used): can this key see the model?"""
    if not key_set:
        return None, "No API key set"
    try:
        anthropic.Anthropic(api_key=_key).models.retrieve(MODEL)
        return True, "Ready"
    except anthropic.AuthenticationError:
        return False, "Key rejected"
    except anthropic.NotFoundError:
        return False, "Model not available to this key"
    except Exception:
        return False, "Unreachable"


def pill(label: str, ok: bool | None, text: str) -> str:
    cls = "ok" if ok else ("off" if ok is None else "bad")
    return f'<div class="pill {cls}"><span class="dot"></span><b>{label}</b>&nbsp;{text}</div>'


def section(num: str, title: str, sub: str, colour: str) -> None:
    st.markdown(f'<div class="sec" style="--c:{colour}"><span class="num">{num}</span>'
                f'<div><div class="st">{title}</div><div class="ss">{sub}</div></div></div>',
                unsafe_allow_html=True)


STATUS_COLOURS = {"MET": "background-color:#DCFCE7;color:#166534",
                  "GAP": "background-color:#FEE2E2;color:#991B1B",
                  "UNCLEAR": "background-color:#FEF3C7;color:#92400E"}


def colour_status(v) -> str:
    return STATUS_COLOURS.get(str(v).upper(), "")


def colour_match(v) -> str:
    return {"Yes": "color:#166534;font-weight:600", "No": "color:#991B1B;font-weight:600"}.get(v, "")


def styled(df: pd.DataFrame):
    sty = df.style
    for col in ("Finding", "Expert answer"):
        if col in df:
            sty = sty.map(colour_status, subset=[col])
    if "Agrees with expert" in df:
        sty = sty.map(colour_match, subset=["Agrees with expert"])
    return sty


@st.cache_data(ttl=30, show_spinner=False)
def cached(name: str, args_json: str = "{}"):
    return mcp_call(name, json.loads(args_json))


# ---------------- The agent loop ----------------

async def run_review(plan: str, checklist: str, api_key: str, status) -> tuple[str, list[dict]]:
    """Claude follows SKILL.md and calls the MCP read tools until it returns its answer."""
    llm = anthropic.Anthropic(api_key=api_key)
    log: list[dict] = []
    messages = [{"role": "user", "content":
                 f"Run a tollgate review on the plan named '{plan}'. "
                 f"Use the checklist named '{checklist}' (call get_checklist with name '{checklist}'). "
                 "Fetch the checklist and the plan with the sppo-knowledge tools."}]

    async with Client(_transport()) as mcp:
        try:  # the skill comes from the library, so an edit there changes the next review
            skill_text = json.loads(_text(await mcp.call_tool("get_skill", {"name": "tollgate-review"})))["content"]
        except Exception:
            skill_text = SKILL.read_text(encoding="utf-8")
        system = skill_text + "\n" + OUTPUT_SPEC
        tools = [{"name": t.name, "description": t.description or "", "input_schema": _schema(t)}
                 for t in await mcp.list_tools() if t.name in READ_TOOLS]
        status.write("Connected to the knowledge store. Claude can read documents but cannot change anything.")

        for _ in range(12):
            resp = llm.messages.create(model=MODEL, max_tokens=6000, system=system,
                                       tools=tools, messages=messages)
            messages.append({"role": "assistant",
                             "content": [b.model_dump(exclude_none=True) for b in resp.content]})
            if resp.stop_reason != "tool_use":
                return "".join(b.text for b in resp.content if b.type == "text"), log

            results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                if block.name not in READ_TOOLS:
                    text = "Refused: Claude may only call read tools. Writes need human approval."
                else:
                    text = _text(await mcp.call_tool(block.name, block.input))
                log.append({"tool": block.name, "input": json.dumps(block.input), "returned": text[:160]})
                status.write(friendly(block.name, block.input))
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": text})
            messages.append({"role": "user", "content": results})

    return "", log


def extract_text(upload) -> str:
    """Turn an uploaded .md, .txt, .docx or .pdf into plain text."""
    name = upload.name.lower()
    data = upload.getvalue()
    if name.endswith((".md", ".txt")):
        return data.decode("utf-8", errors="replace")
    if name.endswith(".docx"):
        import io
        import docx
        d = docx.Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n".join(parts)
    if name.endswith(".pdf"):
        import io
        from pypdf import PdfReader
        return "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(data)).pages)
    raise ValueError("Unsupported file type")


def audit(action: str, subject: str, details: str) -> None:
    """Record a process step in the audit trail, once per session per step."""
    done = st.session_state.setdefault("audited", set())
    tag = f"{action}|{subject}|{details}"
    if tag not in done and user_name:
        mcp_call("record_event", {"action": action, "subject": subject, "by": user_name, "details": details})
        done.add(tag)


def friendly(tool: str, args: dict) -> str:
    name = str(args.get("name", "")).replace("_", " ")
    return {
        "check_setup": "Checking the knowledge store…",
        "list_sources": "Listing the official rulebooks…",
        "get_checklist": f"Reading the official {name or 'checklist'}…",
        "list_plans": "Looking up the available packages…",
        "get_plan": f"Reading the package: {name}…",
        "get_raid_log": "Reading the current RAID log…",
    }.get(tool, f"Blocked: Claude tried to use '{tool}', which needs human approval.")


def package_label(p: str) -> str:
    code = p.split("_")[0]
    kind = ("test case with expert answers" if p in ANSWER_KEYS else
            ("sample live package" if p == "LMX-551_development_plan" else "uploaded package"))
    return f"{code} · Phase 3 entry · {kind}"


FRIENDLY_COLUMNS = {"id": "Rule", "criterion": "Requirement", "status": "Finding",
                    "evidence": "Evidence from the plan", "confidence": "Confidence",
                    "action": "Suggested action", "answer_key": "Expert answer",
                    "matches_key": "Agrees with expert"}


def parse_answer(text: str):
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None


def score(rows: list[dict], key: dict) -> tuple[pd.DataFrame, dict]:
    expected, acceptable = key["expected"], key.get("acceptable", {})
    table, caught, missed, false_alarms, extra_checks = [], 0, 0, 0, 0
    for r in rows:
        rid, got = r.get("id", ""), str(r.get("status", "")).upper()
        exp = expected.get(rid)
        ok = exp is not None and (got == exp or got in acceptable.get(rid, []))
        if exp == "GAP":
            if got in ("GAP", "UNCLEAR"):
                caught += 1
            else:
                missed += 1
        elif exp == "MET":
            if got == "GAP" and not ok:
                false_alarms += 1
            elif got == "UNCLEAR" and not ok:
                extra_checks += 1
        table.append({**r, "answer_key": exp or "no key", "matches_key": "Yes" if ok else "No"})
    total_gaps = sum(1 for v in expected.values() if v == "GAP")
    total_met = sum(1 for v in expected.values() if v == "MET")
    # Positive = a real gap. TP caught, FN missed, FP false alarm, TN correctly left as MET.
    # An UNCLEAR on a MET item is not a false alarm: it goes to a human ("extra check").
    counts = {"tp": caught, "fn": missed, "fp": false_alarms, "tn": total_met - false_alarms - extra_checks}
    return pd.DataFrame(table), {"caught": caught, "total_gaps": total_gaps, "missed": missed,
                                 "false_alarms": false_alarms, "extra_checks": extra_checks,
                                 **counts, **metrics(**counts)}


def ratio(a: int, b: int) -> float | None:
    return a / b if b else None


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson interval for a proportion k/n: honest on small samples (7 of 7 is not '100%')."""
    if not n:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def metrics(tp: int, fp: int, fn: int, tn: int) -> dict:
    precision, recall, specificity = ratio(tp, tp + fp), ratio(tp, tp + fn), ratio(tn, tn + fp)
    f1 = (2 * precision * recall / (precision + recall)) if precision and recall else (0.0 if precision is not None and recall is not None else None)
    return {"precision": precision, "recall": recall, "f1": f1, "specificity": specificity,
            "recall_ci": wilson(tp, tp + fn), "precision_ci": wilson(tp, tp + fp)}


def fmt(x) -> str:
    return "n/a" if x is None else f"{x:.2f}"


def scorable(res: dict) -> dict | None:
    """The answer key applies only to its own plan, checked against the default checklist."""
    return ANSWER_KEYS.get(res["plan"]) if res.get("checklist") == DEFAULT_CHECKLIST else None


def log_this_run(res: dict) -> None:
    """One append-only line per run: who, which plan (hashed), which rules and skill, counts, metrics."""
    rows = (res.get("answer") or {}).get("rows", [])
    plan_doc = mcp_call("get_plan", {"name": res["plan"]})
    plan_text = plan_doc.get("content", "") if isinstance(plan_doc, dict) else ""
    skill = mcp_call("get_skill", {"name": "tollgate-review"})
    entry = {"run_id": res["run_id"], "plan": res["plan"],
             "plan_sha256": hashlib.sha256(plan_text.encode("utf-8")).hexdigest()[:16],
             "checklist": res["checklist"], "checklist_version": res["version"],
             "skill_last_modified": skill.get("last_modified", "") if isinstance(skill, dict) else "",
             "model": MODEL, "tool_calls": len(res.get("log", [])),
             **{k: sum(1 for r in rows if str(r.get("status")).upper() == v)
                for k, v in (("gaps", "GAP"), ("unclear", "UNCLEAR"), ("met", "MET"))}}
    key = scorable(res)
    if key and rows:
        _, sc = score(rows, key)
        entry.update({k: sc[k] for k in ("tp", "fp", "fn", "tn")},
                     precision=fmt(sc["precision"]), recall=fmt(sc["recall"]))
    mcp_call("log_run", {"run": entry, "user": user_name})


# ---------------- Page ----------------

st.set_page_config(page_title="Tollgate pre-review", layout="wide")
st.markdown("""<style>
.hero{background:linear-gradient(120deg,#0F766E 0%,#1D4ED8 55%,#7C3AED 100%);color:#fff;border-radius:18px;
 padding:28px 32px;margin-bottom:14px}
.hero h1{color:#fff;font-size:2.1rem;margin:0 0 6px 0;padding:0}
.hero p{color:#E0F2FE;margin:0;font-size:1.02rem;max-width:900px}
.pills{display:flex;flex-wrap:wrap;gap:10px;margin:4px 0 18px 0}
.pill{display:flex;align-items:center;gap:6px;border-radius:999px;padding:8px 16px;font-size:.95rem;border:1px solid}
.pill .dot{width:11px;height:11px;border-radius:50%;display:inline-block}
.pill.ok{background:#ECFDF5;border-color:#6EE7B7;color:#065F46}.pill.ok .dot{background:#10B981;box-shadow:0 0 0 4px #A7F3D0}
.pill.bad{background:#FEF2F2;border-color:#FCA5A5;color:#991B1B}.pill.bad .dot{background:#EF4444;box-shadow:0 0 0 4px #FECACA}
.pill.off{background:#F8FAFC;border-color:#CBD5E1;color:#475569}.pill.off .dot{background:#94A3B8}
.sec{display:flex;align-items:center;gap:14px;margin:26px 0 10px 0;padding:12px 18px;border-radius:14px;
 background:color-mix(in srgb,var(--c) 10%,transparent);border-left:6px solid var(--c)}
.sec .num{background:var(--c);color:#fff;font-weight:700;border-radius:50%;width:38px;height:38px;
 display:flex;align-items:center;justify-content:center;font-size:1.1rem;flex:none}
.sec .st{font-size:1.35rem;font-weight:700;color:var(--c)}
.sec .ss{font-size:.92rem;opacity:.8}
.steps{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 6px 0}
.step{display:flex;align-items:center;gap:8px;padding:7px 14px;border-radius:12px;font-size:.92rem;
 background:#F1F5F9;color:#475569;border:1px solid #E2E8F0}
.step .n{width:24px;height:24px;border-radius:50%;background:#CBD5E1;color:#fff;display:flex;align-items:center;
 justify-content:center;font-weight:700;font-size:.8rem}
.step.done{background:#ECFDF5;color:#065F46;border-color:#A7F3D0}.step.done .n{background:#10B981}
.step.now{background:#EFF6FF;color:#1E3A8A;border-color:#93C5FD}.step.now .n{background:#2563EB}
[data-testid="stMetric"]{background:color-mix(in srgb,#1D4ED8 7%,transparent);border-radius:14px;padding:12px 16px}
</style>""", unsafe_allow_html=True)
st.markdown('<div class="hero"><h1>Tollgate pre-review</h1><p>Check a development '
            'plan against the official tollgate rules before it goes to the governance board: every rule checked, '
            'evidence quoted, follow-ups approved by you. Demo with fictional programmes, people and figures.</p></div>', unsafe_allow_html=True)

def secret(name: str) -> str:
    try:
        return str(st.secrets.get(name, ""))
    except Exception:  # no secrets file yet
        return ""


api_key = secret("ANTHROPIC_API_KEY")
access_code = secret("ACCESS_CODE")
with st.sidebar:
    st.subheader("You")
    user_name = st.text_input("Your name", help="Recorded in the audit trail for uploads, reviews and approvals.").strip()
    st.subheader("Area")
    area = st.radio("Area", ["Run a pre-review", "Rules and skill library"], label_visibility="collapsed")
    st.subheader("Access")
    code = st.text_input("Access code", type="password", help="Ask the owner of this demo for the code.")
    unlocked = bool(access_code) and code == access_code
    if not api_key or not access_code:
        st.warning("The owner has not set ANTHROPIC_API_KEY and ACCESS_CODE in the app's secrets.")
    elif unlocked:
        st.success("Unlocked: you can run live reviews.")
    elif code:
        st.error("That code is not right.")
    runs = st.session_state.get("runs", 0)
    st.caption(f"Live runs this session: {runs} of {MAX_RUNS_PER_SESSION}")

# Live status
mcp_ok, mcp_text = mcp_status()
llm_ok, llm_text = claude_status(api_key, bool(api_key))
access = (True, "Unlocked") if unlocked else ((None, "Locked: enter the code in the sidebar") if access_code else (False, "Not configured"))
st.markdown('<div class="pills">' + pill("Rules library", mcp_ok, mcp_text) + pill("AI reviewer", llm_ok, llm_text)
            + pill("Access", *access) + pill("You", bool(user_name) or None, user_name or "Add your name in the sidebar")
            + "</div>", unsafe_allow_html=True)

result = st.session_state.get("result")
STEPS = ["Choose the package", "Confirm the rules", "Run the pre-review", "Review the findings", "Approve follow-ups"]
step_bar = st.empty()


def draw_steps(done: list[bool]) -> None:
    now = done.index(False) if False in done else None
    html = ""
    for i, label in enumerate(STEPS):
        cls = "done" if done[i] else ("now" if i == now else "")
        state = "done" if done[i] else ("you are here" if i == now else "to do")
        html += f'<div class="step {cls}"><span class="n">{i + 1}</span>{label} · {state}</div>'
    step_bar.markdown('<div class="steps">' + html + "</div>", unsafe_allow_html=True)



LIBRARY_FILES = {
    "Tollgate checklist (the rules)": ("checklist", "get_checklist", {"name": "checklist"}),
    "RAID definitions (how to log follow-ups)": ("raid_definitions", "get_checklist", {"name": "raid_definitions"}),
    "Review skill (the instructions Claude follows)": ("tollgate-review", "get_skill", {"name": "tollgate-review"}),
}


def show_audit() -> None:
    st.divider()
    st.markdown("#### Audit trail")
    st.caption("Every upload, confirmation, review, approval and library change, with who did it and when. "
               "This demo resets when the app restarts; in production it would be a validated system.")
    st.dataframe(pd.DataFrame(as_rows(mcp_call("get_audit_log"))).rename(
        columns={"approved_by": "by", "entry_id": "subject"}), hide_index=True, width="stretch")


if area == "Rules and skill library":
    section("L", "Rules and skill library", "One trusted copy of each file; every pre-review uses the latest version", "#7C3AED")
    st.caption("Change control: each save needs your name and a reason, keeps the previous version, and is logged. "
               "Changes here last until the app restarts; download the new file and commit it to GitHub to keep it.")
    choice = st.selectbox("File", list(LIBRARY_FILES))
    lib_name, tool, args = LIBRARY_FILES[choice]
    current = mcp_call(tool, args)
    current_text = current.get("content", "") if isinstance(current, dict) else ""
    st.markdown(f"**Last changed:** {current.get('last_modified', 'unknown') if isinstance(current, dict) else 'unknown'}")
    new_text = st.text_area("Content", current_text, height=420, key=f"edit-{lib_name}")
    reason = st.text_input("Reason for change", key=f"reason-{lib_name}",
                           placeholder="e.g. Board added a patient diversity requirement")
    changed = new_text.strip() != current_text.strip()
    if changed and lib_name != "tollgate-review" and new_text.splitlines()[:1] == current_text.splitlines()[:1]:
        st.warning("Tip: update the version line at the top (e.g. v1.1 → v1.2) so every review shows which rules it used.")
    blockers = [m for ok, m in [(changed, "make a change"), (bool(reason.strip()), "give a reason"),
                                (unlocked, "enter the access code"), (bool(user_name), "add your name")] if not ok]
    if st.button("Save new version", type="primary", disabled=bool(blockers)):
        out = mcp_call("update_library_file", {"name": lib_name, "content": new_text,
                                               "changed_by": user_name, "reason": reason.strip()})
        if isinstance(out, dict) and out.get("saved"):
            cached.clear()
            st.session_state["just_saved"] = (lib_name, new_text, out.get("previous_version_kept_as"))
            st.rerun()
        else:
            st.error(str(out))
    if blockers:
        st.caption("To save: " + ", ".join(blockers) + ".")
    saved = st.session_state.get("just_saved")
    if saved and saved[0] == lib_name:
        st.success(f"Saved. The previous version is kept as {saved[2]}. The next pre-review uses this version.")
        fname = "SKILL.md" if lib_name == "tollgate-review" else f"{lib_name}.md"
        st.download_button(f"Download {fname} to commit to GitHub", saved[1], file_name=fname)
    st.markdown("**Earlier versions**")
    st.dataframe(pd.DataFrame(as_rows(mcp_call("list_history"))), hide_index=True, width="stretch")
    show_audit()
    st.stop()

# ---- Step 1: choose or upload the package ----
section("1", "Choose the tollgate package", "Pick a package, or upload your own development plan", "#64748B")
plans = cached("list_plans")
plans = sorted(plans if isinstance(plans, list) else [], key=lambda p: (p not in ANSWER_KEYS, p))
pending = st.session_state.pop("select_after_upload", None)
if pending in plans:
    st.session_state["plan_choice"] = pending
c1, c2 = st.columns([3, 2])
with c1:
    plan = st.selectbox("Tollgate package", plans, index=None, key="plan_choice",
                        placeholder="Choose a package…", format_func=package_label)
with c2:
    up = st.file_uploader("…or upload a plan", type=["md", "txt", "docx", "pdf"],
                          help="Word, PDF, Markdown or text. It is added to the packages and logged in the audit trail.")
    if up is not None:
        if st.button("Add this plan", disabled=not (unlocked and user_name),
                     help="Needs the access code and your name."):
            try:
                text = extract_text(up)
                out = mcp_call("upload_plan", {"name": up.name.rsplit(".", 1)[0], "content": text,
                                               "uploaded_by": user_name})
                if isinstance(out, dict) and out.get("saved_as"):
                    cached.clear()
                    st.session_state["select_after_upload"] = out["saved_as"]
                    st.rerun()
                else:
                    st.error(str(out))
            except Exception as e:
                st.error(f"Could not read that file: {e}")
        if not (unlocked and user_name):
            st.caption("Enter the access code and your name in the sidebar to add a plan.")

step1 = plan is not None
if step1:
    doc = cached("get_plan", json.dumps({"name": plan}))
    with st.expander("Read the package (the development plan being checked)"):
        st.markdown(doc.get("content", "") if isinstance(doc, dict) else "")

# ---- Step 2: choose and confirm the rules ----
section("2", "Confirm the rules", "Pick the checklist for this package, or upload one; every version is logged", "#EA580C")
lists = as_rows(cached("list_checklists"))
names = [c["name"] for c in lists] or [DEFAULT_CHECKLIST]
pending_cl = st.session_state.pop("select_checklist_after_upload", None)
if pending_cl in names:
    st.session_state["checklist_choice"] = pending_cl
labels = {c["name"]: f"{c['name']} · {c.get('version_line', '').lstrip('# ')}" for c in lists}
c1, c2 = st.columns([3, 2])
with c1:
    checklist_name = st.selectbox("Checklist", names, key="checklist_choice",
                                  index=names.index(DEFAULT_CHECKLIST) if DEFAULT_CHECKLIST in names else 0,
                                  format_func=lambda n: labels.get(n, n))
with c2:
    cl_up = st.file_uploader("…or upload a checklist", type=["md", "txt", "docx", "pdf"], key="cl_upload",
                             help="Added as a new, separately named checklist. It never replaces the official one.")
    if cl_up is not None:
        cl_reason = st.text_input("Why is this checklist needed?", key="cl_reason",
                                  placeholder="e.g. Phase 2 entry tollgate, v0.3 draft from the process owner")
        if st.button("Add this checklist", disabled=not (unlocked and user_name and cl_reason.strip()),
                     help="Needs the access code, your name and a reason."):
            try:
                out = mcp_call("upload_checklist", {"name": cl_up.name.rsplit(".", 1)[0], "content": extract_text(cl_up),
                                                    "uploaded_by": user_name, "reason": cl_reason.strip()})
                if isinstance(out, dict) and out.get("saved_as"):
                    cached.clear()
                    st.session_state["select_checklist_after_upload"] = out["saved_as"]
                    st.rerun()
                else:
                    st.error(str(out))
            except Exception as e:
                st.error(f"Could not read that file: {e}")
checklist = cached("get_checklist", json.dumps({"name": checklist_name}))
version = checklist.get("version_line", "").lstrip("# ") if isinstance(checklist, dict) else ""
st.markdown(f"**Rules in force:** {version}")
if checklist_name != DEFAULT_CHECKLIST:
    st.info("This checklist has no expert answer key yet, so findings are reviewed by you rather than scored.")
with st.expander("Read the checklist"):
    st.markdown(checklist.get("content", "") if isinstance(checklist, dict) else "")
step2 = st.checkbox("I confirm these are the right rules for this package", key=f"confirm-{plan}-{checklist_name}",
                    disabled=not step1)
if step2:
    audit("rules_confirmed", plan, f"{checklist_name}: {version}")

# ---- Step 3: run the pre-review ----
section("3", "Run the pre-review", "Claude checks every rule against the package and quotes its evidence", "#0D9488")
ran = bool(result and result.get("plan") == plan and result.get("checklist") == checklist_name)
missing = [m for ok, m in [(step1, "choose a package"), (step2, "confirm the rules"), (unlocked, "enter the access code"),
                           (bool(user_name), "add your name"), (mcp_ok, "rules library online"),
                           (llm_ok is not False, "AI reviewer ready")] if not ok]
can_run = not missing and st.session_state.get("runs", 0) < MAX_RUNS_PER_SESSION
if st.button("Run tollgate pre-review", type="primary", disabled=not can_run):
    st.session_state["runs"] = st.session_state.get("runs", 0) + 1
    with st.status("Pre-review in progress…", expanded=True) as status:
        try:
            raw, log = asyncio.run(run_review(plan, checklist_name, api_key, status))
            ans = parse_answer(raw)
            run_id = f"RUN-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
            st.session_state["result"] = {"plan": plan, "checklist": checklist_name, "raw": raw, "log": log,
                                          "answer": ans, "run_id": run_id, "version": version}
            log_this_run(st.session_state["result"])
            status.update(label="Pre-review complete", state="complete", expanded=False)
            st.rerun()
        except anthropic.APIError as e:
            status.update(label="Claude could not be reached", state="error")
            st.error(f"API error: {e}")
if missing:
    st.caption("To run the pre-review: " + ", ".join(missing) + ".")
elif result and not ran:
    st.caption("The findings below are for a different package. Run the pre-review for this one.")

# ---- Step 4: review the findings ----
section("4", "Review the findings", "Agree or reject each finding; your decisions are logged and measure the tool", "#4F46E5")
step4 = False
step5 = False
decided: dict = {}
if not ran:
    st.write("Run the pre-review to see the findings here.")
elif not result["answer"]:
    st.error("Claude's answer could not be read, so it cannot be scored. Raw answer below.")
    st.code(result["raw"])
else:
    ans = result["answer"]
    run_id = result["run_id"]
    st.markdown(f"**Package:** {package_label(result['plan'])}  \n**Checked against:** "
                f"{str(ans.get('checklist_version', '')).lstrip('# ')}  \n**Run:** {run_id}  \n"
                f"**Summary:** {ans.get('summary', '')}")
    rows = ans.get("rows", [])
    key = scorable(result)
    sc = None
    if key:
        df, sc = score(rows, key)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Gaps found", f"{sc['caught']} of {sc['total_gaps']}")
        m2.metric("Gaps missed", sc["missed"])
        m3.metric("False alarms", sc["false_alarms"])
        m4.metric("Extra human checks", sc["extra_checks"])
        p1, p2, p3, p4 = st.columns(4)
        p1.metric("Precision", fmt(sc["precision"]))
        p1.caption(f"Of the gaps flagged, share that were real: TP / (TP + FP) = {sc['tp']} / ({sc['tp']} + {sc['fp']})")
        ci = sc["recall_ci"]
        p2.metric("Recall", fmt(sc["recall"]))
        p2.caption(f"Of the real gaps, share caught: TP / (TP + FN) = {sc['tp']} / ({sc['tp']} + {sc['fn']})"
                   + (f". 95% CI {ci[0]:.2f} to {ci[1]:.2f}" if ci else ""))
        p3.metric("F1", fmt(sc["f1"]))
        p3.caption("Harmonic mean 2PR / (P + R): pulled down by the weaker of the two")
        p4.metric("Specificity", fmt(sc["specificity"]))
        p4.caption(f"Of the rules truly met, share left alone: TN / (TN + FP) = {sc['tn']} / ({sc['tn']} + {sc['fp']})")
        with st.expander("How these are calculated (confusion matrix)"):
            st.table(pd.DataFrame({"Flagged as gap": [sc["tp"], sc["fp"]], "Not flagged": [sc["fn"], sc["tn"]]},
                                  index=["Real gap (expert)", "Rule met (expert)"]))
            st.caption("An UNCLEAR on a real gap counts as caught, because a human will look at it. An UNCLEAR on a met "
                       "rule is an extra human check, not a false alarm. One plan is a small sample: the interval "
                       "under recall shows how much it could move.")
        st.caption("Test case: Claude's findings are compared with the expert answers.")
    else:
        df = pd.DataFrame(rows)
        st.info("No expert answer key for this package and checklist: your Accept or Reject decisions below are the measure.")

    # Reviewer decisions: the human is the answer key in live use
    view = df.rename(columns=FRIENDLY_COLUMNS)
    st.dataframe(styled(view), hide_index=True, width="stretch")
    saved_runs = st.session_state.setdefault("decisions_saved", {})
    if run_id in saved_runs:
        decided = saved_runs[run_id]
        rej = sum(1 for v in decided.values() if v["decision"] == "Reject")
        st.success(f"Decisions saved: {len(decided) - rej} accepted, {rej} rejected. Logged against {run_id}.")
        step4 = True
    else:
        st.markdown("**Your decision.** Every finding is accepted unless you pick it below.")
        ids = [str(r.get("id", "")) for r in rows]
        finding = {str(r.get("id", "")): str(r.get("status", "")).upper() for r in rows}
        reject = st.multiselect("Reject these findings", ids, key=f"reject-{run_id}",
                                format_func=lambda i: f"{i} · {finding.get(i, '')}",
                                placeholder="None: I agree with every finding")
        notes = {i: st.text_input(f"Why is {i} wrong?", key=f"note-{run_id}-{i}",
                                  placeholder="e.g. the decision is stated in section 1") for i in reject}
        missing_note = [i for i in reject if not notes[i].strip()]
        label = (f"Accept all {len(ids)} and save" if not reject
                 else f"Save: {len(ids) - len(reject)} accepted, {len(reject)} rejected")
        if missing_note:
            st.caption("Give a reason for each rejected finding: " + ", ".join(missing_note) + ".")
        if st.button(label, type="primary", key=f"save-{run_id}",
                     disabled=bool(missing_note) or not (unlocked and user_name)):
            decisions = [{"rule_id": i, "model_finding": finding[i],
                          "decision": "Reject" if i in reject else "Accept",
                          "note": notes.get(i, "").strip()} for i in ids]
            out = mcp_call("record_review", {"run_id": run_id, "plan": result["plan"],
                                             "decisions": decisions, "reviewer": user_name})
            if isinstance(out, dict) and out.get("recorded"):
                saved_runs[run_id] = {d["rule_id"]: d for d in decisions}
                st.rerun()
            else:
                st.error(str(out))
    # Table for the download: findings plus the saved decisions
    edited = view.copy()
    edited.insert(0, "Your decision", [decided.get(str(i), {}).get("decision") for i in edited["Rule"]])
    edited["Note"] = [decided.get(str(i), {}).get("note", "") for i in edited["Rule"]]

    # Live precision across every reviewed run: the production measure
    reviews = as_rows(mcp_call("get_reviews"))
    flagged = [r for r in reviews if r.get("model_finding") == "GAP"]
    if flagged:
        ok = sum(1 for r in flagged if r.get("decision") == "Accept")
        lci = wilson(ok, len(flagged))
        st.caption(f"Live precision from reviewers, all runs: {ok} of {len(flagged)} flagged gaps accepted = "
                   f"{ok / len(flagged):.2f}" + (f" (95% CI {lci[0]:.2f} to {lci[1]:.2f})" if lci else "")
                   + ". Live recall needs gaps found later by the board, logged against the run.")

    # ---- Step 5: approve follow-ups ----
    section("5", "Approve follow-up actions", "Only for findings you accepted; nothing is logged until a named person approves", "#DB2777")
    rejected_ids = {rid for rid, d in decided.items() if d["decision"] == "Reject"}
    proposals = [p for p in ans.get("raid_proposals", [])
                 if not any(rid in str(p.get("source", "")) for rid in rejected_ids)]
    done = st.session_state.setdefault("approved", set())
    if not step4:
        st.write("Save your decisions above to approve follow-up actions.")
    elif not proposals:
        st.write("No follow-up actions for the findings you accepted.")
        step5 = True
    else:
        for i, p in enumerate(proposals):
            c1, c2 = st.columns([5, 1])
            c1.markdown(f"**{p.get('type')}** · {p.get('rating')} · owner {p.get('owner')} · due "
                        f"{p.get('due_date')}  \n{p.get('description')}  \n*From: {p.get('source')}*")
            tag = f"{run_id}-{i}-{p.get('description')}"
            if tag in done:
                c2.success("Approved")
            elif c2.button("Approve", key=f"approve-{run_id}-{i}", disabled=not (unlocked and user_name)):
                out = mcp_call("add_raid_entry", {
                    "type": p.get("type", ""), "description": p.get("description", ""),
                    "owner": p.get("owner", ""), "due_date": p.get("due_date", ""),
                    "rating": p.get("rating", ""), "source": p.get("source", ""),
                    "approved_by": user_name})
                if isinstance(out, dict) and out.get("added"):
                    done.add(tag)
                    st.rerun()
                else:
                    c2.error(str(out))
        step5 = any(t.startswith(run_id) for t in done)

    # ---- Download the reviewed findings ----
    if step4:
        st.markdown("#### Download the reviewed findings")
        out_df = edited.copy()
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        approved = [p for i, p in enumerate(proposals) if f"{run_id}-{i}-{p.get('description')}" in done]
        lines = [f"# Tollgate pre-review: {result['plan']}", "",
                 f"- Run: {run_id}", f"- Checklist: {result['checklist']} ({result['version']})",
                 f"- Reviewed by: {user_name}, {stamp}", f"- Model: {MODEL}", ""]
        if sc:
            ci = sc["recall_ci"]
            lines += ["## Test-case metrics (against the expert answer key)", "",
                      "| Precision | Recall | F1 | Specificity | TP | FP | FN | TN |",
                      "| --- | --- | --- | --- | --- | --- | --- | --- |",
                      f"| {fmt(sc['precision'])} | {fmt(sc['recall'])}"
                      + (f" (95% CI {ci[0]:.2f} to {ci[1]:.2f})" if ci else "")
                      + f" | {fmt(sc['f1'])} | {fmt(sc['specificity'])} | {sc['tp']} | {sc['fp']} | {sc['fn']} | {sc['tn']} |", ""]
        for title, want in (("Accepted findings", "Accept"), ("Rejected findings", "Reject")):
            part = out_df[out_df["Your decision"] == want]
            lines += [f"## {title} ({len(part)})", ""]
            for _, r in part.iterrows():
                lines.append(f"- **{r['Rule']} {r['Finding']}**: {r['Requirement']}. Evidence: {r['Evidence from the plan']}"
                             + (f". Action: {r['Suggested action']}" if r.get("Suggested action") else "")
                             + (f". Reviewer note: {r['Note']}" if r.get("Note") else ""))
            lines.append("")
        lines += [f"## Follow-ups approved into the RAID log ({len(approved)})", ""]
        lines += [f"- {p.get('type')} ({p.get('rating')}), owner {p.get('owner')}, due {p.get('due_date')}: "
                  f"{p.get('description')}" for p in approved] or ["- None"]
        d1, d2 = st.columns(2)
        d1.download_button("Download report (Markdown)", "\n".join(lines),
                           file_name=f"{result['plan']}_{run_id}_review.md", mime="text/markdown")
        d2.download_button("Download findings with decisions (CSV)", out_df.to_csv(index=False),
                           file_name=f"{result['plan']}_{run_id}_findings.csv", mime="text/csv")

draw_steps([step1, step2, ran, step4, step5])

# ---- Audit trail (always visible) ----
show_audit()

# ---- Behind the scenes ----
with st.expander("Behind the scenes: how this works"):
    st.markdown("**The skill** (instructions Claude follows, served from the library): tollgate-review")
    sk = mcp_call("get_skill", {"name": "tollgate-review"})
    st.markdown(sk.get("content", "") if isinstance(sk, dict) else "")
    st.markdown("**The MCP server** (sppo-knowledge) and who may call each tool")
    st.dataframe(pd.DataFrame([{"tool": n, "who may call it": "Claude (read only)" if n in READ_TOOLS else
                                ("The app (read only)" if n in APP_READ_TOOLS else
                                ("The app, after a person acts (write)" if n in WRITE_TOOLS else "Owner only")),
                                "what it does": d.split("\n")[0]} for n, d in tool_catalog()]),
                 hide_index=True, width="stretch")
    if result:
        st.markdown(f"**Tool calls Claude made in the last run** ({len(result['log'])})")
        st.dataframe(pd.DataFrame(result["log"]), hide_index=True, width="stretch")
    st.markdown("**Run log** (one line per pre-review: who, which plan and its hash, which rules and skill, metrics)")
    st.dataframe(pd.DataFrame(as_rows(mcp_call("get_run_log"))), hide_index=True, width="stretch")
    st.markdown("**Reviewer decisions** (the live answer key)")
    st.dataframe(pd.DataFrame(as_rows(mcp_call("get_reviews"))), hide_index=True, width="stretch")
    st.markdown("**RAID log**")
    st.dataframe(pd.DataFrame(as_rows(mcp_call("get_raid_log"))), hide_index=True, width="stretch")
