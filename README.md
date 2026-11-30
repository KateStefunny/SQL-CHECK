# SQLCheck Web — MySQL Lab Booklet Grader (Vercel Ready)

A mobile-first Python web application (**FastAPI + Responsive PWA**) that checks handwritten MySQL statements from multi-page student laboratory examination booklets and deploys directly to **Vercel**.

## Features
- **Create & Remove Classes** with cascading cleanup.
- **Multi-Set Laboratory Exams** — configure any number of sets (`Set A`, `Set B`, `Set C`, ...), upload problem files (**Image, PDF, DOC, DOCX**), and extract all questions and point values.
- **Drag-and-Drop Question Reordering** — add questions at any position and drag the `⋮⋮` handle to reorder.
- **Accurate MySQL Answer Key Generation** — DQL (`UPPER`, `LOWER`, `ROUND`, `YEAR/MONTH/QUARTER`, `GROUP BY`, `HAVING`, multi-column `ORDER BY`, `JOIN`) and sequential DML (`INSERT`, `UPDATE`, `DELETE`, `ROLLBACK`).
- **Multi-Page Student Booklet Scanner (Unlimited Pages)** — direct mobile **Camera** capture & Gallery/PDF upload with client-side image compression (keeps multi-page uploads fast and well below Vercel's 4.5 MB limit), **Automatic Set A/B Detection**, ~4-second single-pass **Gemini Vision** scanning + failover, **Hybrid SQL Grading (Gemini + SQL Parser + SQLite Sandbox)**, one-tap **Re-Scan**, and instructor score overrides.
- **Class Results Summary & Exports** — KPI dashboard, Set filter (`All Sets`, `Set A`, `Set B`), score distribution chart, per-question item analysis, and instant **Excel (`.xlsx`)**, **CSV (`.csv`)**, and **Printable HTML** downloads.
- **Dual Database Backend** — automatically uses **PostgreSQL** (`POSTGRES_URL` / `DATABASE_URL` on Vercel/Neon/Supabase) for permanent cloud persistence, or **SQLite** locally for zero-config development.

---

## Run Locally

```powershell
cd "C:\Users\Kate Stefunny\.gemini\antigravity\scratch\sqlcheck-web"
.\run_local.bat
```
Open http://localhost:8080 (or `http://<your-PC-IP>:8080` on your phone).

---

## Deploy to Vercel (Free Tier)

### Option A — Deploy via GitHub (Recommended)
1. Push this folder (`sqlcheck-web`) to a new **GitHub repository**:
   ```powershell
   cd "C:\Users\Kate Stefunny\.gemini\antigravity\scratch\sqlcheck-web"
   git init
   git add .
   git commit -m "Initial commit: SQLCheck Web"
   git branch -M main
   git remote add origin https://github.com/<your-username>/sqlcheck-web.git
   git push -u origin main
   ```
2. Go to https://vercel.com/new and **Import** your `sqlcheck-web` GitHub repository.
3. Under **Environment Variables**, add:
   - `GEMINI_API_KEY` = your free Google AI Studio key (https://aistudio.google.com/apikey)
4. Click **Deploy** — Vercel automatically detects `vercel.json` + `api/index.py` (FastAPI) + `public/`!

### Add Permanent Cloud Storage (Free Neon Postgres on Vercel)
Without a cloud database, Vercel's serverless `/tmp` storage resets on cold starts. To save classes, exams, answer keys, and student scores permanently:
1. Open your project in the **Vercel Dashboard → Storage → Create Database → Neon (Serverless Postgres)** (Free tier).
2. Connect it to your Vercel project — Vercel automatically adds `POSTGRES_URL` / `DATABASE_URL` to your Environment Variables.
3. Click **Redeploy** — `core/database.py` automatically detects PostgreSQL and creates all tables on startup!

### Option B — Deploy via Vercel CLI
```powershell
npm i -g vercel
cd "C:\Users\Kate Stefunny\.gemini\antigravity\scratch\sqlcheck-web"
vercel --prod
```

## Run Automated Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
