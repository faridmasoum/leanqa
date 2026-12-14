# How LeanQA uses AI

Short version: it mostly does not. Every check in [checks.md](checks.md) runs locally and
deterministically. A model is asked only when the local method is not confident, and with no model
configured LeanQA still runs every check; it simply skips the few things that need one.

## What a model is used for

| Task | Model | When it happens |
|---|---|---|
| Turn a journey described in words into scenario steps | text | `leanqa run --goal "..."`, the agent tool `test_website(goal=...)` without `scenarios`, or *Suggest scenarios* in the panel, and only when the goal describes a journey ("log in and check out", "user can reset the password"). Goals such as "forms", "accessibility on mobile" or "broken links" are mapped to checks by keywords, with no model. |
| Find an element whose target no longer matches | text | Only after the remembered heal and local fuzzy matching both failed to find a confident match. |
| Confirm a locally suspected blurry image | vision | Only for images the local sharpness measure flagged. At most 3 per run in `minimal` mode, 15 in `full`. |
| Answer an `ask_vision` step | vision | Only when your scenario contains one. |
| Look at each page once for visible defects | vision | Only in `full` mode, at most 15 per run. |
| Decide what an unrecognised dialog is and which button closes it safely | text | Only for a dialog whose words match none of the known kinds (install prompt, cookies, notifications, newsletter, update, tour, promotion, error, confirmation). At most 4 per run; each answer is cached. |
| Decide whether an unclear page is a sign-in screen | text | Only when the page alone does not say (for example a lone phone field with one hint). Clear sign-in screens and ordinary pages are decided locally. |
| Find where a project's app runs (URL and start command) | text | Only when the files do not say clearly (low confidence), when the chosen URL turns out to be another server or nothing answers and nothing can start it, or when you press *Ask AI* on the project page. The model sees a summary of a few KB: compose file, `.env` key names with secrets masked, scripts, README setup section. Its URL must be local, and its start command is used only if it starts with a known launcher (`docker compose`, `npm run`, `php artisan serve`, ...). Any command still needs your permission before it runs. |

## When LeanQA is not sure, it says so

Whenever LeanQA cannot decide something locally and no model could help (none is configured, the budget is used
up, or the answer was unusable), it does not guess quietly. It records a **notice**: shown live in the activity
log, in a *Needs your attention* card on the run page, in the CLI summary, in the HTML report and in the result an
agent gets through MCP. Notices that a model would resolve are marked *needs a text model* and link to
Settings → Models. Notices also cover things no model can fix, such as a sign-in that did not stick or an app that
rate-limits the test.

## Modes

Set with `LEANQA_AI_MODE`, in the panel (Settings), or per run (`leanqa run --ai off`).

| Mode | Behaviour |
|---|---|
| `off` | Never calls a model and never asks the coding agent. |
| `minimal` (default) | Calls a model only for the tasks above, when needed. |
| `full` | Also lets the vision model look at each page once (the "vision review"). |

## The ladder

When a question has to be asked, LeanQA climbs a ladder and stops at the first rung that gives a
usable answer (`src/leanqa/ai/router.py`):

1. **Cache.** The same question to the same model was answered before: the stored answer is used,
   free. The cache key is the model, its endpoint, the output format, the full prompt and the image
   bytes, so a different page or a different element is a different question. Cached answers are kept
   in the local database with no expiry.
2. **Configured models, cheapest first.** Models are sorted by input price + output price. Local models
   (price 0) therefore come first. If an answer is unusable (empty, not valid JSON when JSON was asked,
   or not a valid scenario), the next model is tried. Only usable answers are cached. A model that
   fails (network error, HTTP error) is skipped: AI problems never fail a test run.
3. **The coding agent.** If the run was started by a coding agent (MCP or the agent REST endpoint) and
   no model could help, the run pauses and the agent gets one short request (status `waiting_agent`; see
   [agents.md](agents.md)). This covers every decision a model would make: is this page a sign-in
   screen, what is this dialog and which button closes it safely, which values will this form accept.
   Questions about a screenshot go to agents that declared the `view_images` capability (a `look`
   request with the image's file path). At most 8 per run (`LEANQA_AGENT_MAX_QUESTIONS`, or the
   project's `agent_max_questions`), 20 when no text model is configured, since the agent is then the
   only one who can decide. `LEANQA_AGENT_HELP=false` turns it off. The run continues without an answer
   after 300 seconds (`LEANQA_AGENT_HELP_TIMEOUT_S`). An answer stored with a key is reused by later runs.

With no model configured, the panel shows a notice with a link to Settings → Models, and the agent is
told (in `connect`, `get_ai_status` and once in a run report) to suggest a cheap or local model to its
user: each answer LeanQA gets from its own model is a request the agent does not spend tokens on.

When no rung helps, the run log says why in words: no text model configured, the run's budget used up,
a model not reachable, or a model that answered but not in the requested format (too small for the
task). `leanqa doctor` asks the cheapest text model one small question of this kind and reports
whether it can do the job.

### Budget

`LEANQA_AI_BUDGET_USD` (default `0.25`) is a hard cap per run. Before every call to a paid model,
LeanQA adds up what this run has spent so far; once that reaches the cap, paid models are treated as
if they were not configured for the rest of the run. Free models (price 0) and the cache keep
working. The check happens before each call, so the last call can take the total slightly past the
cap.

### Prices

Each model has an input and an output price in **USD per 1 million tokens**. They are used to sort
models (cheapest first), to compute the cost of each call from the token counts the provider returns,
to enforce the budget, and for the cost figures in the run summary and in Analytics. LeanQA does not
know your provider's real prices: the defaults (`0.30` in, `2.50` out) are only placeholders, so set
the prices from your provider's price list. Set both to `0` for local models.

## What leaves your machine (and what does not)

Only when a model is actually asked, and only to the endpoint you configured:

| Task | What is sent |
|---|---|
| Healing an element | The target as written in the scenario (for example `role='button', name='Sign in'`) and a list of up to 40 interactive elements of the current page: an internal id, the role or tag, and up to 60 characters of visible text / label / placeholder each. |
| Planning a journey | Your goal, the scenario format description, and a compact project brief of at most 2500 characters: detected frameworks, up to 40 route paths, up to 25 visited pages with their title and form field names, and up to 25 names of your existing tests. |
| Unclear sign-in screen | The page's address path, title, headings, the kind and label of each input, and the main button's text. Never what is typed into the fields. |
| Image questions | The image or a screenshot, re-encoded as a JPEG no larger than `LEANQA_VISION_MAX_SIDE` (default 1024 px), with a fixed question. |

**Never sent:** your source code files, the code outline, environment variables, cookies, the values
in your setup steps, sign-in details, or anything when the mode is `off`. Screenshots show whatever the page shows, so
do not enable a hosted vision model for pages that display data you may not share; use a local model
or `off` instead.

Every call is recorded (model, purpose, tokens, cost, cached or not) and shown per run and in
Analytics.

## Configuring models

Any endpoint that speaks the OpenAI-compatible `/chat/completions` API works: hosted (Gemini, OpenAI,
OpenRouter, Groq, Mistral, DeepSeek, ...) or local (Ollama, LM Studio, vLLM, ...). Endpoints on
`localhost`, `127.0.0.1` or `host.docker.internal` need no API key.

Two ways, which can be combined:

- **`.env`** in the folder where you start LeanQA (copy `.env.example`), or environment variables:
  one text model and one vision model. These appear in the panel as read-only.
- **The panel**: Settings > Models. Add as many as you like, each marked `text`, `vision` or `both`,
  with prices; *Test* sends a one-word prompt to check the connection.

### Google Gemini (the default vision model)

The vision model defaults to `gemini-3.5-flash-lite` through Google's OpenAI-compatible endpoint, so a
key is all it needs:

```sh
# .env
LEANQA_VISION_API_KEY=your-gemini-key

# optional: the same model for text questions
LEANQA_TEXT_MODEL=gemini-3.5-flash-lite
LEANQA_TEXT_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
LEANQA_TEXT_API_KEY=your-gemini-key
```

### Any OpenAI-compatible provider

```sh
LEANQA_TEXT_MODEL=<model name at your provider>
LEANQA_TEXT_BASE_URL=<the provider's OpenAI-compatible base URL, ending before /chat/completions>
LEANQA_TEXT_API_KEY=<your key>
LEANQA_TEXT_PRICE_IN=<USD per 1M input tokens>
LEANQA_TEXT_PRICE_OUT=<USD per 1M output tokens>
```

The same variables exist with `VISION` instead of `TEXT`. Take the base URL and model name from your
provider's documentation.

### Ollama (local, free)

```sh
ollama pull qwen2.5:7b
```

```sh
# .env
LEANQA_TEXT_MODEL=qwen2.5:7b
LEANQA_TEXT_BASE_URL=http://localhost:11434/v1
LEANQA_TEXT_PRICE_IN=0
LEANQA_TEXT_PRICE_OUT=0
```

For image questions, pull a vision-capable model and set the `LEANQA_VISION_*` variables the same
way. LM Studio works the same way with its local server URL. When LeanQA runs in Docker, use
`http://host.docker.internal:11434/v1`.

## Checking what was spent

- The end of every run: `AI: 0 calls, $0.0000.` (terminal, agent report, panel).
- Analytics in the panel: calls, cache hits, tokens and cost per model and tier.
- `GET /api/analytics` (see [api.md](api.md)).
