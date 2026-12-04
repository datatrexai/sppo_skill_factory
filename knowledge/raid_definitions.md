# RAID definitions: programme RAID log (v1.0, updated 2026-12-03)

*Fictional standard for practice. Owned by SPPO Global Program Management.*

## What a RAID log is
A RAID log is the programme's single tracker for Risks, Assumptions, Issues and Dependencies. Every entry has an ID, a type, an owner and a due date, and is reviewed at each governance meeting.

## The four types

| Type | Definition | Test | Example |
|------|------------|------|---------|
| **Risk (R)** | Something that **might** happen and would affect the programme | It has **not happened yet** | Liver enzyme elevations seen in Phase 2 may recur in Phase 3 |
| **Assumption (A)** | Something treated as **true for planning**, without proof | If it turned out false, the plan would change | Recruitment will average 1.5 patients per site per month |
| **Issue (I)** | Something that **has already happened** and needs action now | It is **already true** | Database lock for study 201 slipped by 6 weeks |
| **Dependency (D)** | Something the programme **needs from someone else** before it can proceed | It sits **outside the team's control** | FDA End-of-Phase-2 meeting outcome needed before Phase 3 design is final |

## Rules for classification
1. If it has already happened, it is an **Issue**, not a Risk.
2. If a Risk happens, close the Risk and open a linked **Issue**.
3. If the plan relies on something being true, record it as an **Assumption** and say how it will be checked.
4. If the programme is waiting on another team, function or regulator, it is a **Dependency**.
5. When unsure, mark it **NEEDS HUMAN CHECK** rather than guessing.

## Required fields for every entry

| Field | Rule |
|-------|------|
| ID | Type letter + number, e.g. R-001, I-004 |
| Type | Risk, Assumption, Issue or Dependency |
| Description | One sentence, specific and measurable |
| Owner | A named role or person, never "TBD" |
| Due date | A real date, never "TBD" |
| Rating | High, Medium or Low (Risks and Issues only) |
| Mitigation / action | Required for every High Risk and every Issue |
| Status | Open, Monitoring or Closed |
| Source | Where it came from, e.g. tollgate review finding TG-04, or meeting notes dated 2026-12-03 |

## Rating guide (Risks and Issues)
- **High:** could delay a tollgate or submission, or affect patient safety.
- **Medium:** could delay a study milestone or increase cost noticeably.
- **Low:** manageable within the team, with no milestone impact.
