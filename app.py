"""SPPO tollgate review: a live demo of the skill-factory pattern.

1 · Business provides  -> knowledge/ (rules) and input/ (plans), served by the MCP server
2 · You build          -> skills/tollgate-review/SKILL.md + mcp_server/server.py
3 · Claude runs it     -> this app is an MCP client; Claude (Anthropic API) calls the read tools
4 · Output and proof   -> gap table, scored against evals/answer_keys.json; RAID write needs human approval
All programmes and data are fictional.
"""

import asyncio
import json
import sys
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
READ_TOOLS = {"check_setup", "list_sources", "get_checklist", "list_plans", "get_plan", "get_raid_log"}
WRITE_TOOLS = {"add_raid_entry"}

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

async def run_review(plan: str, api_key: str, status) -> tuple[str, list[dict]]:
    """Claude follows SKILL.md and calls the MCP read tools until it returns its answer."""
    llm = anthropic.Anthropic(api_key=api_key)
    log: list[dict] = []
    system = SKILL.read_text(encoding="utf-8") + "\n" + OUTPUT_SPEC
    messages = [{"role": "user", "content":
                 f"Run a tollgate review on the plan named '{plan}'. "
                 "Fetch the checklist and the plan with the sppo-knowledge tools."}]

    async with Client(_transport()) as mcp:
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
    kind = "test case with expert answers" if p in ANSWER_KEYS else "live package"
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
    return pd.DataFrame(table), {"caught": caught, "total_gaps": total_gaps, "missed": missed,
                                 "false_alarms": false_alarms, "extra_checks": extra_checks}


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
            + pill("Access", *access) + "</div>", unsafe_allow_html=True)

result = st.session_state.get("result")
STEPS = ["Choose the package", "Confirm the rules", "Run the pre-review", "Review the findings", "Approve follow-ups"]


def stepper(plan_name: str) -> None:
    ran = bool(result and result.get("plan") == plan_name)
    approved = any(t.startswith(plan_name) for t in st.session_state.get("approved", set()))
    done = [True, True, ran, ran, approved]
    now = done.index(False) if False in done else None
    html = ""
    for i, label in enumerate(STEPS):
        cls = "done" if done[i] else ("now" if i == now else "")
        html += f'<div class="step {cls}"><span class="n">{i + 1}</span>{label}</div>'
    st.markdown('<div class="steps">' + html + "</div>", unsafe_allow_html=True)


# Step 1
plans = cached("list_plans")
plans = sorted(plans if isinstance(plans, list) else [], key=lambda p: (p not in ANSWER_KEYS, p))
section("1", "Choose the tollgate package", "Pick the development plan going to the governance board", "#64748B")
plan = st.selectbox("Tollgate package", plans, format_func=package_label)
stepper(plan)
doc = cached("get_plan", json.dumps({"name": plan}))
with st.expander("Read the package (the development plan being checked)"):
    st.markdown(doc.get("content", "") if isinstance(doc, dict) else "")

# Step 2
checklist = cached("get_checklist", json.dumps({"name": "checklist"}))
version = checklist.get("version_line", "").lstrip("# ") if isinstance(checklist, dict) else ""
section("2", "Confirm the rules", "Owned by SPPO governance; the review always uses the latest official version", "#EA580C")
st.markdown(f"**Rules in force:** {version}")
with st.expander("Read the tollgate checklist"):
    st.markdown(checklist.get("content", "") if isinstance(checklist, dict) else "")

# Step 3
section("3", "Run the pre-review", "Claude checks every rule against the package and quotes its evidence", "#0D9488")
can_run = unlocked and mcp_ok and llm_ok is not False and st.session_state.get("runs", 0) < MAX_RUNS_PER_SESSION
if st.button("Run tollgate pre-review", type="primary", disabled=not can_run):
    st.session_state["runs"] = st.session_state.get("runs", 0) + 1
    with st.status("Pre-review in progress…", expanded=True) as status:
        try:
            raw, log = asyncio.run(run_review(plan, api_key, status))
            st.session_state["result"] = {"plan": plan, "raw": raw, "log": log, "answer": parse_answer(raw)}
            status.update(label="Pre-review complete", state="complete", expanded=False)
            st.rerun()
        except anthropic.APIError as e:
            status.update(label="Claude could not be reached", state="error")
            st.error(f"API error: {e}")
if not unlocked:
    st.info("Enter the access code in the sidebar to run a pre-review.")
elif result and result.get("plan") != plan:
    st.caption("The findings below are for a different package. Run the pre-review for this one.")

# Step 4
section("4", "Review the findings", "What the board would query, with the evidence and a suggested fix", "#4F46E5")
if not result:
    st.write("Run the pre-review to see the findings here.")
elif not result["answer"]:
    st.error("Claude's answer could not be read, so it cannot be scored. Raw answer below.")
    st.code(result["raw"])
else:
    ans = result["answer"]
    st.markdown(f"**Package:** {package_label(result['plan'])}  \n**Checked against:** "
                f"{str(ans.get('checklist_version', '')).lstrip('# ')}  \n**Summary:** {ans.get('summary', '')}")
    rows = ans.get("rows", [])
    key = ANSWER_KEYS.get(result["plan"])
    if key:
        df, sc = score(rows, key)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Gaps found", f"{sc['caught']} of {sc['total_gaps']}")
        m2.metric("Gaps missed", sc["missed"])
        m3.metric("False alarms", sc["false_alarms"])
        m4.metric("Extra human checks", sc["extra_checks"])
        st.caption("Test case: Claude's findings are compared with the expert answers.")
    else:
        df = pd.DataFrame(rows)
        st.info("Live package: there are no expert answers, so a programme manager reviews these findings before use.")
    st.dataframe(styled(df.rename(columns=FRIENDLY_COLUMNS)), hide_index=True, width="stretch")

    # Step 5
    section("5", "Approve follow-up actions", "Nothing is added to the RAID log until a named person approves it", "#DB2777")
    proposals = ans.get("raid_proposals", [])
    if not proposals:
        st.write("No follow-up actions proposed.")
    else:
        approver = st.text_input("Your name (recorded in the audit trail)")
        done = st.session_state.setdefault("approved", set())
        for i, p in enumerate(proposals):
            c1, c2 = st.columns([5, 1])
            c1.markdown(f"**{p.get('type')}** · {p.get('rating')} · owner {p.get('owner')} · due "
                        f"{p.get('due_date')}  \n{p.get('description')}  \n*From: {p.get('source')}*")
            tag = f"{result['plan']}-{i}-{p.get('description')}"
            if tag in done:
                c2.success("Approved")
            elif c2.button("Approve", key=f"approve-{i}", disabled=not (unlocked and approver.strip())):
                out = mcp_call("add_raid_entry", {
                    "type": p.get("type", ""), "description": p.get("description", ""),
                    "owner": p.get("owner", ""), "due_date": p.get("due_date", ""),
                    "rating": p.get("rating", ""), "source": p.get("source", ""),
                    "approved_by": approver.strip()})
                if isinstance(out, dict) and out.get("added"):
                    done.add(tag)
                    st.rerun()
                else:
                    c2.error(str(out))

# Behind the scenes
st.divider()
with st.expander("Behind the scenes: how this works"):
    st.markdown("**The skill** (instructions Claude follows): tollgate-review")
    st.markdown(SKILL.read_text(encoding="utf-8"))
    st.markdown("**The MCP server** (sppo-knowledge) and who may call each tool")
    st.dataframe(pd.DataFrame([{"tool": n, "who may call it": "Claude (read only)" if n in READ_TOOLS else
                                ("The app, after human approval (write)" if n in WRITE_TOOLS else "Owner only"),
                                "what it does": d.split("\n")[0]} for n, d in tool_catalog()]),
                 hide_index=True, width="stretch")
    if result:
        st.markdown(f"**Tool calls Claude made in the last run** ({len(result['log'])})")
        st.dataframe(pd.DataFrame(result["log"]), hide_index=True, width="stretch")
    st.markdown("**RAID log**")
    st.dataframe(pd.DataFrame(as_rows(mcp_call("get_raid_log"))), hide_index=True, width="stretch")
    st.markdown("**Audit trail: who approved what, and when**")
    st.dataframe(pd.DataFrame(as_rows(mcp_call("get_audit_log"))), hide_index=True, width="stretch")
