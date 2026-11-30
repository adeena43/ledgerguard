# Deploying LedgerGuard

LedgerGuard deploys as **one app**. The Streamlit UI, the agents, the LangGraph supervisor and the MCP server
(started as a subprocess) all run in the same container. Supabase, Groq, Jina, Unstructured and LangSmith are
already cloud services, so there is **no separate backend to deploy**. The host only needs the code and your keys.

| | Streamlit Community Cloud (recommended) | Hugging Face Spaces (Docker) |
|---|---|---|
| Cost | free | free (CPU basic) |
| Deploys from | a GitHub repo | the Space's own git repo |
| Keys go in | App → Settings → **Secrets** | Space → Settings → **Variables and secrets** |
| Uses | `requirements.txt`, `.streamlit/config.toml` | `Dockerfile` |

Both: the app is private behind `APP_PASSWORD` (a sign-in page asks for it plus the user's name, which is recorded in
the audit log). Without `APP_PASSWORD` there is no sign-in (that is how it runs locally).

---

## 0. Before you deploy (once, on your laptop)

```powershell
cd C:\Users\Adina\Desktop\ledgerGuard\ledgerguard
python -m scripts.migrate          # the deployed app uses the same Supabase: all migrations (001-005) applied
pytest -q                          # all green
```
The deployed app uses **your Supabase database**, so runs, vendors and decisions made locally also show online,
and the other way round.

## 1. Put the code on GitHub (private repository)

`.gitignore` keeps out `.env`, `.streamlit/secrets.toml`, `.venv`, your uploads (`data/docs/UPL-*`), their cached
extractions, `test_kit/`, logs and outbox. It also keeps out the old nested copies inside `ledgerguard\`. The
benchmark sets (`data/docs/SET-*`, `ATK-*`), contract PDFs and caches **are** committed: the app needs them.

```powershell
cd C:\Users\Adina\Desktop\ledgerGuard\ledgerguard
git init
git add -A
git status            # CHECK: no .env, no secrets.toml, no UPL- folders in the list
git commit -m "LedgerGuard: multi-agent invoice and contract reconciliation"
git branch -M main
```
Create an **empty private** repository on github.com (no README), then:
```powershell
git remote add origin https://github.com/<your-user>/ledgerguard.git
git push -u origin main
```
(If Muneeb already has a repo, add it as `origin` and push to a new branch instead.)

## 2a. Streamlit Community Cloud

1. Go to <https://share.streamlit.io> → sign in with GitHub → **Create app** → *Deploy a public app from GitHub*.
2. Repository `your-user/ledgerguard`, branch `main`, **Main file path `ui/Home.py`**.
3. **Advanced settings** → Python **3.11** → **Secrets**: paste `.streamlit/secrets.toml.example` with your real
   values (copy them from your `.env`) and a long `APP_PASSWORD`.
4. **Deploy**. The first build installs the packages (5–10 min). Later updates: `git push`, and the app redeploys.
5. In the app's **Settings → Sharing**, keep it to people with the link (the password still protects it).

## 2b. Hugging Face Spaces (Docker)

1. <https://huggingface.co/new-space> → name `ledgerguard` → SDK **Docker** → *Blank* → **Private** → Create.
2. Space → **Settings → Variables and secrets** → add each key from `.streamlit/secrets.toml.example` as a
   **Secret** (`GROQ_API_KEY`, `JINA_API_KEY`, `SUPABASE_DB_URL`, `UNSTRUCTURED_API_KEY`, `LANGSMITH_API_KEY`,
   `APP_PASSWORD`) and the rest as Variables (`LANGSMITH_TRACING=true`, `LANGSMITH_PROJECT=ledgerguard`, ...).
3. Push the code to the Space. Hugging Face stores PDFs with Git LFS, and needs its own README header:
```powershell
cd C:\Users\Adina\Desktop\ledgerGuard
git clone https://huggingface.co/spaces/<hf-user>/ledgerguard hf-space
cd hf-space
git lfs install
git lfs track "*.pdf"
robocopy ..\ledgerguard . /E /XD .venv .git __pycache__ .pytest_cache outbox logs test_kit UPL-* _unused_pages /XF .env secrets.toml UPL-*.json
Copy-Item ..\ledgerguard\deploy\huggingface\README.md README.md -Force
git add -A
git status            # CHECK: no .env, no secrets.toml
git commit -m "Deploy LedgerGuard"
git push              # user name = your HF user, password = an HF access token with write rights
```
4. The Space builds the `Dockerfile` (5–10 min) and opens on port 7860.

## 3. Check the deployed app (5 minutes)

| # | Do | Expect |
|---|---|---|
| 1 | Open the URL | Sign-in page; wrong password → "Wrong password." |
| 2 | Sign in (password + your name) | Home with the Treasury theme; counts match your local app (same Supabase) |
| 3 | Agents → *Run health check* on `contract_agent` | db, groq, jina, contract_index all OK |
| 4 | Ingest → existing set `SET-0006` → Run audit | live progress panel; AUTO → `release_payment` executed |
| 5 | Ingest → `ATK-0002` → Run → Review queue → Reject as senior | ESCALATE, FULL audit path; `hold_payment` + `notify_vendor` |
| 6 | Runs → open the run → LangSmith link | trace `audit:ATK-0002` with every agent step |
| 7 | Upload your own 3 PDFs | ingested as `UPL-000N`, audit runs |

## 4. Good to know (free hosting limits)

* **Files are temporary.** Free hosts reset the disk when the app restarts or wakes from sleep. Database data
  (runs, findings, approvals, vendors, contracts' chunks, audit log) is safe in Supabase. Uploaded PDFs and the
  outbox (payment files, e-mail drafts) are lost on restart. The Review queue then shows "Document files not found"
  for those uploads, but the decision still works. Benchmark sets and contracts come back with the code.
  Contracts uploaded online keep their chunks in Supabase, but re-upload the PDF after a restart if the Observer must
  re-check contract citations.
* **Sleep.** Streamlit Cloud puts apps to sleep after a few days without visitors ("wake up" button); Hugging Face
  free Spaces sleep after ~48 h. The first visit after waking takes 1–2 minutes.
* **One Groq quota for everyone.** All users share your Groq key. Cached sets cost nothing; *Ignore cache* and the
  LLM judge use quota.
* **Memory.** Streamlit Cloud gives about 1 GB RAM; LedgerGuard needs ~400–600 MB. Run audits one at a time.
* **Keys.** Never commit `.env` or `secrets.toml`. If a key was ever shared (e.g. in a zip or a screenshot),
  regenerate it at the provider and update the host's secrets.

## 5. Run the same container anywhere (optional)

```powershell
docker build -t ledgerguard .
docker run --env-file .env -e APP_PASSWORD=change-me -p 7860:7860 ledgerguard
# open http://localhost:7860
```
