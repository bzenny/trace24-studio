# TRACE24 — Free GitHub Analyst Studio

> **Notice:** Research signal, not financial advice. Based on data from the stated window; may be incomplete or wrong. Verify independently.

A pared-down, **\$0/month**, zero-server edition of TRACE24 that runs automatically on **GitHub Actions** every morning at **07:00 Asia/Manila** and publishes a mobile-first **Analyst Studio** + **RSS 2.0** + **JSON Feed 1.1** straight to **GitHub Pages** (`docs/`).

- **Zero always-on computer or cloud bill** (GitHub Actions + GitHub Pages free tier)
- **Zero Python `pip` dependencies** (pure Python 3.12 standard library)
- **Strict 7-day rolling expiry** (ephemeral `market_intel.db` stays out of git; only rolling 7-day `docs/` exports & aggregate evaluation stats persist)
- **Four Liquidity Floor Presets:** `aggressive`, `moderate`, `conservative`, `no_loss_level_gain` (selectable right from the GitHub Actions **Run workflow** button!)
- **Daily AI Cost Cap (`\$5.00`/day) & 30% Single-Run Context Meter** (works with a free Google AI Studio `GEMINI_API_KEY` or `\$0` deterministic fallback)
- **Licence-Safe Public Pages (§5):** Raw prices from non-redistributable free feeds are automatically redacted on public Pages while preserving thesis, scores, invalidation rules, and source links.

---

## 5-Step Free GitHub Launch

1. **Create a new GitHub repository** (e.g., `trace24-studio`).
2. **Push this folder:**
   ```bash
   cd trace24-github-studio
   git init -b main
   git add .
   git commit -m "Initial TRACE24 Free Analyst Studio"
   git remote add origin https://github.com/<YOUR_USERNAME>/trace24-studio.git
   git push -u origin main
   ```
3. **Enable GitHub Pages:** Repo → **Settings → Pages → Build and deployment → Source: Deploy from a branch → `main` / `/docs` → Save**.
4. **Add optional free API keys** (Repo → **Settings → Secrets and variables → Actions**):
   - `GEMINI_API_KEY` — free key from Google AI Studio (activates LLM analyst summaries)
   - `FINNHUB_API_KEY` — free personal key from Finnhub (activates live US equity quotes)
   - `COINGECKO_DEMO_API_KEY` — optional free Demo key (100 req/min)
5. **Run on demand or wait for 07:00 Asia/Manila:** Repo → **Actions → TRACE24 Daily Analyst Brief → Run workflow** (pick your liquidity preset and click **Run**). Your mobile dashboard will be live at `https://<YOUR_USERNAME>.github.io/trace24-studio/`.
