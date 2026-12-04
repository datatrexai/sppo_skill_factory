---
name: tollgate-review
description: Reviews a drug development plan or tollgate package against the official Phase 3 entry tollgate checklist before it goes to a governance board. Use when asked to check, pre-review or QC a development plan, IDP or tollgate package.
---

# Tollgate review (v0.2)

## Purpose
Help a Global Program Manager find gaps in a development plan before it goes to a governance board. You advise. You do not make the go / no-go decision.

## Where the inputs come from
Always use the **sppo-knowledge** tools. Never use a checklist copied into this skill or into the chat.
- **The rules:** call `get_checklist` (default name: `checklist`). Note the version line it returns.
- **The plan:** if the user attached the plan, use it. Otherwise call `list_plans`, then `get_plan` with the plan's name.
- If a tool returns an error, stop and say what is missing. Do not guess the checklist.

## Steps
1. Fetch the checklist and the plan as above.
2. Read the whole plan.
3. For each checklist item, look for evidence in the plan.
4. Give each item one status:
   - **MET**: clear evidence that the criterion is satisfied.
   - **GAP**: evidence is missing, or the plan contradicts itself.
   - **UNCLEAR**: partial or ambiguous evidence.
5. Quote the exact sentence you used as evidence. If there is none, write "No evidence found".
6. Rate confidence:
   - **HIGH**: the evidence is explicit.
   - **NEEDS HUMAN CHECK**: the evidence is indirect, ambiguous, or needs expert judgement.
7. Suggest one short action for every GAP or UNCLEAR item.
8. Write the output exactly in the format in `template.md`, with the checklist version from step 1 at the top.

## Rules
- Never invent evidence. If you can't find it, the status is GAP or UNCLEAR.
- Check for contradictions between sections (for example, the TPP says one population and the study design says another). A contradiction is a GAP.
- **Doses: compare the total daily dose, not the single dose.** 20 mg twice daily is 40 mg a day, so it matches a 40 mg daily dose. Flag the dosing *schedule* separately if it differs from the TPP (for example once daily vs twice daily).
- Do not recommend go or no-go. That is the board's decision.

## Change log
- v0.2: checklist and plan now fetched through the sppo-knowledge MCP server; total-daily-dose rule added after a false alarm on TG-03 in v0.1.
- v0.1: first version, with its own copy of the checklist.
