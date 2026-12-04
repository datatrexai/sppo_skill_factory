# SPPO Skill Factory: tollgate review demo

A working demo of how AI skills for drug-development governance can be built, served and proved.
**All programmes, people and figures are fictional.**

## What it does

| Section | What it is | Files |
|---|---|---|
| 1 · Business provides | The rules (tollgate checklist v1.1, RAID definitions) and the documents to check | `knowledge/`, `input/` |
| 2 · You build | The skill Claude follows, and the MCP server that serves rules and documents | `skills/tollgate-review/`, `mcp_server/server.py` |
| 3 · Claude runs it | The app is an MCP client. Claude (Anthropic API) gets only the **read** tools and calls them itself | `app.py` |
| 4 · Output and proof | Gap table scored against expert answers; proposed RAID entries written **only after a named person approves**, with an audit trail | `evals/answer_keys.json`, `data/` |

Documents: two **test** plans with answer keys (NVX-417, ZRX-208) and one **live** plan with no key (LMX-551).

The same `server.py` also works with Claude Desktop on a laptop. Only the client changes. That is the point: one server, many clients (Claude Desktop, this app, Claude Code, Copilot).

## Deploy on Streamlit Community Cloud (about an hour)

1. **Put the files in your repo.** Copy everything in this folder into the root of `sppo-skill-factory` on GitHub, keeping the folder structure, and push. Check that `.streamlit/secrets.toml` is **not** in the repo (the `.gitignore` excludes it).
2. **Get an API key with credit.** In the Claude Console: buy credit (around $10 is plenty), then API Keys → Create Key. Copy it somewhere private.
3. **Create the app.** Go to share.streamlit.io and sign in with GitHub. Click **Create app** → **Deploy a public app from GitHub**. Pick the repo, branch `main`, main file `app.py`. Choose a URL, e.g. `sppo-tollgate`.
4. **Advanced settings.** Python version **3.12**. In **Secrets**, paste:
   ```
   ANTHROPIC_API_KEY = "sk-ant-your-key"
   ACCESS_CODE = "a-code-you-choose"
   ```
5. **Deploy.** Wait for the build (a few minutes). Open the link, enter the access code in the sidebar, pick **NVX-417 (test)**, press **Run tollgate review**.

Share the link plus the access code with interviewers. Without the code, people can read everything but cannot spend your credit (max 10 live runs per browser session as well).

## Run it on your laptop first (optional)

```
python -m pip install -r requirements.txt
copy .streamlit\secrets.toml.example .streamlit\secrets.toml   (then put your key and code in it)
streamlit run app.py
```

## Good to know

- **The RAID log resets** when Streamlit restarts the app (its disk is temporary). Fine for a demo; in production it would be a SharePoint list or tracker.
- **Change a rule, see it used:** edit `knowledge/checklist.md` in GitHub, the app redeploys, and the next review reports the new version.
- **Model:** `claude-sonnet-5-5`, set at the top of `app.py`.
