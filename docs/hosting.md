# Sharing the demo

The demo replays saved model replies, so anyone can try it with **no API key** and it can never
spend one. This page covers how a tester runs it, and how to host it for people who just want a link.

A copy is *demo-only* when `PLANNER_DEMO_ONLY=1` is set, or whenever no `ANTHROPIC_API_KEY` is
configured. In both cases the "Real model" option is not offered at all.

## For a tester

**In the browser (GitHub Codespaces).** On the repo page choose **Code, then Codespaces, then
Create codespace**. It installs what it needs and opens the app on its own (give it a minute or
two). It runs demo-only. This needs access to the repo, and the codespace counts against the
tester's own free Codespaces allowance.

**On your machine.** Needs Python 3.11+.

```bash
git clone <the repo url>
cd agentic-planner
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run app.py
```

While that is running, open `http://localhost:8501` in your browser (a page on your own computer,
so it only works while the command is running). Pick an example case in the sidebar, then **Build media plan**.
Try `chat_missing_budget`, `chat_two_goals`, `chat_budget_tiers` and `chat_publisher_aliases`
to see the agent ask, warn or branch, and **Add rules from a document** to see the prose-rules
review.

## For you: a hosted link (Streamlit Community Cloud)

1. Go to share.streamlit.io, sign in with GitHub, and choose **New app**.
2. Pick this repository, the `main` branch, and `app.py` as the main file.
3. Under advanced settings choose Python 3.12. Add the secret `PLANNER_DEMO_ONLY = "1"` (not
   required, since there is no key to find, but it makes the intent explicit).
4. Deploy. You get a URL. In the app's settings under Sharing, choose who can open it.

Notes, from Streamlit's own documentation (check the current page, limits change):

- A free workspace can deploy from a **private** repository, but only one private app. Streamlit
  asks GitHub for read access to the repo to do it.
- An app's visibility is set separately from the repository's.
- Never add `ANTHROPIC_API_KEY` to a hosted demo.

**One thing I could not verify.** `.streamlit/config.toml` binds the app to `localhost` so that,
on your own machine, nobody else on your network can reach it. If the hosted app fails to load,
that line is the first suspect: deploy from a branch where the `[server]` section is removed. The
Codespaces setup is not affected, because it passes `--server.address 0.0.0.0` on the command
line, which overrides the file (checked).

## Before you make the repo public

- The old `docs/spec.md` skeleton has been removed; the design lives in the README and the PRD doc.
- Commit history uses a private (noreply) address, and no key has ever been committed. The
  pre-commit hook in `githooks/` keeps it that way once you run `git config core.hooksPath githooks`.
- Commit trailers name Claude as co-author, and your GitHub username is visible.
- Check that nothing here is confidential to an employer (the fixtures are all fictional).
- Add a LICENSE if you want others to be able to reuse the code.
