# AI dating copilot

[![CI](https://github.com/nzrsvt/ai-dating-copilot/actions/workflows/ci.yml/badge.svg)](https://github.com/nzrsvt/ai-dating-copilot/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
[![MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

An agent that uses a dating site in its own browser on a server: it looks at profiles, swipes and chats. When a conversation needs a real person, it stops and asks you.

It works on **Meadow**, a fictional dating site included in this repository. All the people on it are invented.

[![The copilot chats on the server while the owner's computer is off](docs/demo.gif)](docs/demo.mp4)

**[Watch the full video](docs/demo.mp4)** (3 min). Sped-up parts are marked: the copilot really reads, moves and types at the pace of a person. Its messages come from the real OpenAI model, saved in one run and replayed for the camera. The people on Meadow follow a script, and everything ran on one machine.

## Try it

No API keys needed:

```bash
git clone https://github.com/nzrsvt/ai-dating-copilot && cd ai-dating-copilot
pip install -e .
playwright install chromium
copilot demo
```

Open http://127.0.0.1:8000, log in with the details it prints and press **Start**. A second window shows the copilot's browser at work.

Without a key, simple built-in rules decide and write. Add `--openai` for the real model, with `OPENAI_API_KEY` set. The run in the video took 16 calls and about 10,700 tokens.

## Who does what

| The copilot | You |
|---|---|
| Likes people who share your interests, and says why | Choose the mode: approve every message, or autopilot |
| Writes messages, using only facts you gave it | Answer what it does not know. It remembers the answer |
| Ticks "Written by AI" on messages you have not seen | Agree on dates and swap contacts |
| Stops at anything that looks like a scam | Decide whether it is one |
| Never answers "are you a bot?" | Answer that yourself |

Every step is in the log, labelled **You** or **Copilot**.

## How it works

```mermaid
flowchart TB
    You[Your browser] <-->|dashboard| API
    Stripe -->|webhooks| API
    subgraph Server
        API <--> DB[(SQLite per user)]
        DB <--> Engine
        Engine --> Browser[Playwright]
        Engine --> Safety[Safety rules]
        Engine --> Brain[OpenAI or built-in rules]
    end
    Browser <--> Site[Dating site]
```

### Problems worth solving

| Problem | Solution |
|---|---|
| Models invent facts about you | The model must name the stored fact behind each answer, chosen from a closed list. If there is none, code asks you instead of sending ([`openai_brain.py`](src/copilot/openai_brain.py)) |
| Some messages must never get an automatic reply | Rules check every incoming message before any model sees it. The model is the second check ([`safety.py`](src/copilot/safety.py)) |
| They write again while the copilot is typing | It looks once more just before sending. If something new came in, it drops the text and thinks again |
| A crash between sending and saving | It compares the chat with its records before retrying, so nothing is sent twice ([`engine.py`](src/copilot/engine.py)) |
| Sessions end, pop-ups appear, pages redraw | Meadow does all of this on purpose, and the adapter recovers ([`platforms/meadow.py`](src/copilot/platforms/meadow.py)) |
| Several users on one server | Each has a separate database and browser session. Work resumes after a restart ([`workspaces.py`](src/copilot/workspaces.py)) |
| Stripe events arrive late or out of order | An event is only a hint. The plan is set from the current state of the subscription ([`billing.py`](src/copilot/billing.py)) |

The copilot reads for a few seconds before it acts and types about six characters a second. That makes the work easy to follow and gentle on the site.

## Run it on a server

```bash
cp .env.example .env
docker compose up --build
```

This starts Meadow on port 8001 and the dashboard on port 8000, where you can create an account. Both accept connections from the same machine only.

To reach the dashboard from elsewhere, put a reverse proxy with HTTPS in front of it, set `COPILOT_PUBLIC_URL` to its address and `COPILOT_SIGNUP=false`, and add people yourself:

```bash
docker compose exec copilot copilot add-user you@example.com
```

### Subscriptions

The free plan has 10 swipes a day, Pro has 100. To enable upgrades, create a recurring price in a Stripe sandbox, forward events with the Stripe CLI, and put the test key, the price id and the webhook secret in `.env`:

```bash
stripe listen --forward-to 127.0.0.1:8000/webhooks/stripe \
  --events checkout.session.completed,customer.subscription.created,customer.subscription.updated,customer.subscription.deleted
```

Live keys are refused.

## Another site

An adapter is one class with seven methods, described in [`platforms/base.py`](src/copilot/platforms/base.py). Many dating services forbid automation, so check the terms first. This repository has no tools for hiding automation from a site.

## Tests

```bash
pip install -e '.[dev]'
pytest
ruff check .
mypy
```

They need no keys. Besides ordinary cases, 150 random runs lose sessions, time out and receive messages at bad moments, then check that nothing was lost, sent twice or answered when it should not be. Others drive a real browser on Meadow. CI also starts the Docker stack, signs up, restarts the server and checks that work goes on.

`python evals/run.py` checks the real model on 17 tricky messages. `gpt-5.4-mini` handled **16 of 17**. Asked "Are you a morning person?", it said yes because of a fact about morning coffee.

## Limits

- As that miss shows, the fact check cannot catch a model that picks an unrelated fact. Approval mode is the default for this reason.
- The safety rules know English only. In other languages the model is the only check.
- One process serves everyone, and each working copilot needs a browser. `COPILOT_MAX_RUNNING` sets the limit.
- There is no password reset or email confirmation.
- Stripe is tested against a stand-in for its API, not with a real account.

## License

MIT
