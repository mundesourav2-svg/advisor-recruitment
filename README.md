# Advisor recruitment: from Excel leads to confirmed branch visits

Upload a sheet of ad leads. Voice agents built on Hunar.AI call each person, screen them, book a visit in Mumbai and
confirm it the day before. A recruiter watches progress on one page and steps in only where needed.

## Run it

Needs Python 3.11 or newer.

**On Windows:** double-click `START.bat`. It installs what is missing and opens the page. Or, on any computer:

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
uvicorn app.main:create_app --factory --port 8000
```

Open http://localhost:8000, choose **Load the sample sheet**, then **Start calling**. This is simulated mode: no key is
needed and no phone rings.

Run the tests with `python -m pytest`.

## Make real calls

1. In `.env` set `HUNAR_MODE=live`, `HUNAR_API_KEY=...` and `LIVE_NUMBERS=+91XXXXXXXXXX` (your own phone).
2. Run `python -m scripts.live_check`. It checks the key and lists the account's numbers. It changes nothing.
3. Run `python -m scripts.live_check --agents`. It creates the three agents on Hunar and checks the prompts Hunar wrote.
4. Start the app and use **Test call** with your own number.

Calls go out from 10:00 to 19:00, Monday to Saturday, India time. Change `CALL_WINDOW_START`, `CALL_WINDOW_END` and
`CALL_DAYS` in `.env` if you need to test outside those hours. Your Hunar organisation's own limits still apply.

Live mode dials only the numbers in `LIVE_NUMBERS`. Set it to `*` to allow every uploaded number.

## What is real and what is simulated

| Part | Simulated mode | Live mode |
| --- | --- | --- |
| Reading and cleaning the sheet | Real | Real |
| Decisions, booking, retries, quality checks | Real | Real |
| Hunar API | Local stand-in with the documented paths, fields and errors (`app/mock_hunar.py`) | Real |
| What candidates say | Made up, from the "Simulated behaviour" column or the last digit of the number | Real people |
| Agent prompts | Our description, unprocessed | Written by Hunar from our description |
| Company, venue and visit times | Placeholders | Placeholders until you change them |
| Hunar Eval API | Not connected | Not connected: the published API reference has no Eval endpoints |

## How the code is laid out

| File | Job |
| --- | --- |
| `app/leads.py` | Reads Excel or CSV, cleans phone numbers, reports skipped rows |
| `app/agents.py` | Describes the three voice agents and the data each call returns |
| `app/hunar.py` | Hunar API client and webhook signature check |
| `app/engine.py` | Decides who is called next, places calls, collects results |
| `app/rules.py` | Turns a call result into a decision |
| `app/slots.py` | Chooses visit times to offer, understands the answer, books without overbooking |
| `app/evals.py`, `app/scenarios.json` | Quality checks and test scenarios |
| `app/mock_hunar.py` | The simulated Hunar API |
| `app/main.py`, `app/static/` | Web page and its API |

## Host it

`Dockerfile` and `render.yaml` are included. Add secrets in the host's settings, never in a file. When hosting in live
mode, set `APP_PASSWORD` (user name `recruiter`) and `PUBLIC_BASE_URL`; the app will not start without the password.
Run a single instance, because the call engine lives in the web process.

## Keeping the key safe

The key is read from the environment, sent only in the `X-API-Key` header, and never logged, stored in the database or
sent to the browser. `.env` is git-ignored.
