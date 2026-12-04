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
        status.write(f"Connected to MCP server: {len(tools)} read tools offered to Claude "
                     "(write tool withheld).")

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
                status.write(f"Claude called `{block.name}` {json.dumps(block.input)}")
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": text})
            messages.append({"role": "user", "content": results})

    return "", log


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

st.set_page_config(page_title="Tollgate QC demo", layout="wide")
st.title("Tollgate QC: skill factory demo")
st.caption("A working demo of the SPPO skill pattern: business rules and plans served by an MCP server, "
           "a Claude skill that applies them, and a score against expert answers. "
           "All programmes, people and figures are fictional.")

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

# 1 · Business provides
st.header("1 · Business provides")
plans = cached("list_plans")
labels = {p: (f"{p} (test: has an answer key)" if p in ANSWER_KEYS else f"{p} (live: no answer key)") for p in plans}
plan = st.selectbox("Document to check", plans, format_func=lambda p: labels[p])
c1, c2 = st.columns(2)
with c1:
    checklist = cached("get_checklist", json.dumps({"name": "checklist"}))
    st.markdown(f"**Checklist:** {checklist.get('version_line', '').lstrip('# ')}")
    with st.expander("Read the checklist (the rules)"):
        st.markdown(checklist.get("content", ""))
with c2:
    doc = cached("get_plan", json.dumps({"name": plan}))
    st.markdown(f"**Plan:** {doc.get('document', plan)}")
    with st.expander("Read the plan (the document being checked)"):
        st.markdown(doc.get("content", ""))

# 2 · You build
st.header("2 · You build")
c1, c2 = st.columns(2)
with c1:
    st.markdown("**The skill:** tollgate-review")
    with st.expander("Read SKILL.md (the instructions Claude follows)"):
        st.markdown(SKILL.read_text(encoding="utf-8"))
with c2:
    st.markdown("**The MCP server:** sppo-knowledge")
    st.dataframe(pd.DataFrame([{"tool": n, "who may call it": "Claude (read)" if n in READ_TOOLS else
                                ("App, after human approval (write)" if n in WRITE_TOOLS else "Owner only"),
                                "what it does": d.split("\n")[0]} for n, d in tool_catalog()]),
                 hide_index=True, width="stretch")

# 3 · Claude runs it
st.header("3 · Claude runs it")
can_run = unlocked and st.session_state.get("runs", 0) < MAX_RUNS_PER_SESSION
if st.button("Run tollgate review", type="primary", disabled=not can_run):
    st.session_state["runs"] = st.session_state.get("runs", 0) + 1
    with st.status("Claude is running the review…", expanded=True) as status:
        try:
            raw, log = asyncio.run(run_review(plan, api_key, status))
            st.session_state["result"] = {"plan": plan, "raw": raw, "log": log, "answer": parse_answer(raw)}
            status.update(label=f"Done: {len(log)} tool calls", state="complete", expanded=False)
        except anthropic.APIError as e:
            status.update(label="Claude could not be reached", state="error")
            st.error(f"API error: {e}")
if not unlocked:
    st.info("Enter the access code in the sidebar to run a live review.")

result = st.session_state.get("result")
if result:
    with st.expander(f"Tool calls Claude made ({len(result['log'])})"):
        st.dataframe(pd.DataFrame(result["log"]), hide_index=True, width="stretch")

# 4 · Output and proof
st.header("4 · Output and proof")
if not result:
    st.write("Run a review to see the gap table here.")
elif not result["answer"]:
    st.error("Claude's answer was not valid JSON, so it cannot be scored. Raw answer below.")
    st.code(result["raw"])
else:
    ans = result["answer"]
    st.markdown(f"**Plan:** {ans.get('plan', result['plan'])}  \n**Checked against:** "
                f"{str(ans.get('checklist_version', '')).lstrip('# ')}  \n**Summary:** {ans.get('summary', '')}")
    rows = ans.get("rows", [])
    key = ANSWER_KEYS.get(result["plan"])
    if key:
        df, s = score(rows, key)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Gaps caught", f"{s['caught']} of {s['total_gaps']}")
        m2.metric("Gaps missed", s["missed"])
        m3.metric("False alarms", s["false_alarms"])
        m4.metric("Extra human checks", s["extra_checks"])
        st.dataframe(df, hide_index=True, width="stretch")
    else:
        st.info("Live document: there is no answer key, so a person reviews this output before it is used.")
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

    proposals = ans.get("raid_proposals", [])
    st.subheader("Proposed RAID entries (nothing is written until a person approves)")
    if not proposals:
        st.write("No RAID entries proposed.")
    else:
        approver = st.text_input("Your name (recorded in the audit log)")
        for i, p in enumerate(proposals):
            c1, c2 = st.columns([5, 1])
            c1.markdown(f"**{p.get('type')}** · {p.get('rating')} · owner {p.get('owner')} · due "
                        f"{p.get('due_date')}  \n{p.get('description')}  \n*Source: {p.get('source')}*")
            done = st.session_state.setdefault("approved", set())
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

    with st.expander("RAID log and audit trail"):
        st.markdown("**RAID log**")
        st.dataframe(pd.DataFrame(as_rows(mcp_call("get_raid_log"))), hide_index=True, width="stretch")
        st.markdown("**Audit trail: who approved what, and when**")
        st.dataframe(pd.DataFrame(as_rows(mcp_call("get_audit_log"))), hide_index=True, width="stretch")
