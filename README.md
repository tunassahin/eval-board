# eval-board

![tests](https://github.com/tunassahin/eval-board/actions/workflows/tests.yml/badge.svg)

Live demo: [eval-board.onrender.com](https://eval-board.onrender.com) (free hosting: the first visit after a quiet spell takes about a minute to wake up)

New here? [How it works](https://eval-board.onrender.com/docs) explains grading, the perturbation gap and the `benchmark.json` format, and [an example report](https://eval-board.onrender.com/example) shows what a graded run looks like.

A web service that grades AI models on engineering benchmarks. You sign up, create an API key and submit a model's answers through the web or the JSON API. A few seconds later there is a report for each task and a place on the leaderboard.

The first benchmark is [engineering-ai-evals](https://github.com/tunassahin/engineering-ai-evals): 5 text problems and 12 beam sketches whose values appear only in the image. Every sketch has a *perturbed twin*, so a model that does not read the figure shows up as a perturbation gap.

![leaderboard](docs/leaderboard.jpg)

## What it does

| | |
|---|---|
| **Accounts** | Sign-up / log-in with signed session cookies, a limit on wrong passwords, scrypt password hashes, CSRF tokens on every form |
| **API keys** | Up to 5 per user, shown once, stored as SHA-256 hashes, revocable, `last used` tracked |
| **Submissions** | JSON API (`POST /api/v1/benchmarks/{slug}/submissions`) or file upload; 20 per hour per account |
| **Grading** | Per-item relative tolerance, multi-number answers, per-group accuracy and derived metrics (e.g. perturbation gap). Missing or malformed answers count as wrong, never as errors |
| **No answer leaks** | Prompts, API responses and reports never contain reference answers; reports are pass/fail only |
| **Leaderboard** | Best public run per (user, model); private runs are visible only to their owner |
| **Teams** | Create a team, invite people with single-use links (hashed, 7-day expiry), owner/reviewer/member roles. Owners upload private `benchmark.json` files (web or `PUT /api/v1/orgs/{team}/benchmarks`); tasks, runs and the leaderboard are visible to members only, and outsiders get the same 404 as for a benchmark that does not exist |
| **Task review** | Team members write tasks in the browser and prove each answer with a short calculation, which the server runs in a sandboxed arithmetic evaluator. A reviewer approves the task or sends it back with a comment (nobody reviews their own); owners publish approved tasks into a team benchmark as a new version. Members see only their own tasks, so a held-out set stays held out |
| **Benchmarks as data** | Each benchmark is a folder with a `benchmark.json`; a held-out set lives outside the repo via `BENCHMARKS_DIR` |

![report](docs/report.jpg)

![task review](docs/review.jpg)

Six real models are on the board of [SketchBench hard](https://eval-board.onrender.com/b/sketchbench-hard): 160 beam drawings, recorded runs, and every reply can be read in [engineering-ai-evals](https://github.com/tunassahin/engineering-ai-evals/tree/main/results). They are loaded from [`benchmarks/sketchbench-hard/runs`](benchmarks/sketchbench-hard/runs) by `python -m app.seed`.

The two rows on Engineering Mechanics v1 are synthetic baselines ([`scripts/baselines.py`](scripts/baselines.py)): the reference answers themselves (100 %), and an "image-blind" run that answers every perturbed sketch as if it were the original (gap = +100 pp). They show what the grader reports at both extremes.

## Run it

```bash
pip install -r requirements-dev.txt
python -m app.seed                                   # add the baselines and the recorded runs
uvicorn app.main:create_app --factory --reload       # http://localhost:8000
pytest -q
```

SQLite is used by default. Set `DATABASE_URL` for PostgreSQL. Other settings: `SECRET_KEY` (required in production), `SECURE_COOKIES=1` behind HTTPS, `SUBMISSIONS_PER_HOUR`, `BENCHMARKS_DIR`.

Docker: `docker build -t eval-board . && docker run -p 8000:8000 -e SECRET_KEY=change-me eval-board`
Render: [`render.yaml`](render.yaml) describes the web service; `DATABASE_URL` points at an external PostgreSQL (Neon's free tier in the [live demo](https://eval-board.onrender.com)).

## API in one call

```bash
curl -X POST http://localhost:8000/api/v1/benchmarks/engineering-mech-v1/submissions \
  -H "Authorization: Bearer $EVALBOARD_KEY" -H "Content-Type: application/json" \
  -d '{"model": "my-model", "answers": {"bolt-torque-m12": 88.0, "beam-01": [9.17, 22.92]}}'
```

Interactive reference: `/api/docs` (OpenAPI).

## Layout

```
app/
  main.py         app factory, sessions, error pages
  api.py          JSON API (bearer keys)
  web.py          server-rendered pages (Jinja2)
  services.py     accounts, keys, submissions, rate limit, leaderboard
  orgs.py         teams: members, roles, invites, private benchmarks, access rules
  tasks.py        task authoring: draft → review → approve → publish as a benchmark version
  calc.py         safe calculator for the answer check (AST whitelist, floats only)
  grading.py      scoring, independent of the web layer
  benchmarks.py   benchmark.json loader and validation
  security.py     scrypt, API keys, CSRF (standard library only)
  guard.py        size limit for requests, security headers, login and sign-up brakes
benchmarks/engineering-mech-v1/   tasks + images, generated by scripts/import_engineering_ai_evals.py
tests/            108 tests: grading, benchmark integrity, API, web, security, team access, task review, calculator
```

CI runs the test suite on SQLite and PostgreSQL 16, then builds the Docker image and checks that it starts and serves the leaderboard.

## Security

In December 2026 I went through this service as an attacker would, on my own copy. What I found, all fixed and each with a test in `tests/test_guard.py`:

- **A team's name could run as code.** It was printed inside a JavaScript confirm box, so a name with the right quotes in it ran in the browser of any member who pressed "Leave". Names are now plain text in the page, scripts are only accepted from the site's own file, and the browser enforces that (Content-Security-Policy).
- **Nothing slowed down password guessing.** Now an account takes ten wrong passwords in 15 minutes. The other side of this: somebody can lock you out for 15 minutes.
- **The login told which addresses have an account**, by answering in 5 ms instead of 41 ms. Both cases now do the same work.
- **A request could be any size.** The limit is 2 MB, counted while reading, so a missing length header doesn't get around it.
- **A few inputs ended in a server error**: `NaN` in an uploaded benchmark, a NUL character in a name, a very deeply nested calculation. They are refused with a message.

There is still no email verification, password reset or second factor. The limits are kept in memory, so they start again when the server restarts. To report a problem, see [SECURITY.md](SECURITY.md).

## Design notes

- Why pass/fail only? If a report showed the expected values, one submission would be enough to copy every answer into the next. The engineering-mech-v1 answers are public anyway (the source repo is open so they can be audited); the page says so and treats that leaderboard as a demonstration.
- Why scrypt and SHA-256? Passwords are low-entropy, so they get a slow, salted hash. API keys are 256-bit random, so a fast hash is enough and lets a key be looked up by its hash.
- Why do team benchmarks live in the database? A held-out set must never reach a public repository. Team uploads are validated by the same loader as file benchmarks and stored next to the runs, so one backup covers both. They are text-only for now (no image storage on the free tier).
- Why must a task come with a calculation? A wrong answer in a task is easy to miss (a unit slip, a digit dropped). The author writes the steps as plain assignments (`I = pi * d**4 / 64`, …, `answer = …`); the server runs them and refuses to send the task to review unless they reproduce the answer within a quarter of its tolerance. The evaluator parses the text with `ast` and walks a whitelist (numbers, arithmetic, named variables, a fixed set of math functions), so no Python is ever executed: no imports, attributes, calls to anything else, or loops. Every number is a float, so `10**10**10` overflows instead of hanging the server.
- Why two people per task? The same reason as code review: the author is the worst person to spot an ambiguous prompt. A reviewer cannot approve their own task, asking for changes needs a comment, and every decision is kept with the revision it applied to. Editing a published task reopens it, and the benchmark keeps the reviewed version until the new one is approved.
- Schema changes without migrations. Teams and task review were added as new tables only; existing tables kept their exact columns, so `create_all` upgrades a running database in place (a test pins the `submissions` columns).
- The pages are set in Barlow (SIL OFL, served from `app/static/fonts`).
- Why server-rendered pages? No build step, works without JavaScript, and the JSON API covers programmatic use.

## Roadmap

- Held-out split for engineering-mech-v1 (new sketches kept off GitHub)
- Model-judge grading of reasoning against the rubrics in engineering-ai-evals
- Email verification and password reset
- Per-topic breakdown and run-to-run comparison view
- JSON API for task authoring (bulk import of drafts from a script)

## License

MIT
