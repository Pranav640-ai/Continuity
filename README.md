# Continuity

Continuity is a Slack-based service continuity workflow for teams that need to replace a failing provider organization before an essential service stops.

It brings the people who matter for a service into one Slack workflow:

- the coordination team
- the current provider or service owner
- field staff or ground-level representatives
- replacement providers / partner organizations

When someone in that operational conversation mentions a real service risk, Continuity can detect it, open a continuity case, surface evidence, guide investigation, route approval, contact a replacement provider, track the response, and confirm that service truly resumed.

This repository contains:

- the Slack Bolt app
- the local MCP server
- the SQLite persistence layer
- the local NLP pipeline
- the Block Kit / App Home workflow UI

## Product framing

Continuity is best understood as a **service continuity case system inside Slack**.

It is not mainly:

- a generic chatbot
- a simple alert bot
- a workspace-wide social directory

It is mainly:

- a risk intake workflow
- a continuity case tracker
- a replacement-provider routing system
- an approval and handoff workflow

The core problem it solves is:

> A service depends on a provider organization or delivery link. If that provider can no longer continue, the coordination team needs to find another provider and complete the handoff before the service fails.

Examples:

- a school feeding provider drops out
- a medicine distribution partner runs out of stock
- a water delivery link fails
- a nutrition support provider cannot continue

## Who uses Continuity

### Admins

- configure the workspace
- assign roles
- manage routing, providers, and external watch settings

### Coordinators

- investigate risk
- review evidence
- find replacement providers
- escalate when needed
- move the case through the workflow

### Approvers

- approve provider handoffs
- approve live routing decisions
- approve partner entries for operational use

### Field / reporting members

- post updates from the ground
- surface risk signals
- optionally trigger manual scans

### Partner / provider representatives

- accept
- decline
- ask for more information

## Workspace model

Continuity fits best in a shared operational Slack workspace used by:

- a lead coordination team
- field / reporting teams
- partner or provider organizations

Typical channel types:

- field / operational channels
- a continuity ops channel
- an approval channel
- a digest channel
- partner/provider channels or DM routes

The current implementation is route-based:

- detection can happen in a watched field channel
- approval is routed to an approval path
- partner contact is routed to the selected provider path
- case state is tracked centrally in App Home and SQLite

The ideal operating model is case-room-based:

- each real risk becomes one shared continuity case space
- investigation, approval, provider updates, and recovery confirmation all feed back into that case

The current codebase already supports the routing and persistence pieces for that model.

## End-to-end workflow

1. A risk is detected from watched Slack traffic, a manual scan, or a manually created case
2. Continuity creates or updates a structured case
3. A coordinator investigates the service risk
4. Evidence is pulled from stored signals and Slack search results
5. A replacement provider is identified
6. Approval is requested
7. The selected provider is contacted through its Slack route
8. The provider responds: Accept / Need More Info / Decline
9. Service resumption is confirmed with proof
10. The case is marked covered and reflected in impact reporting

## Provider / partner model

Continuity supports both known partners and newly mentioned provider suggestions.

### Registered partners

Registered partners live in the partner directory and can be used in matching.

Each operationally usable partner should have:

- partner name
- supported services
- covered locations
- approval status
- capacity / load
- either a Slack notification channel or a Slack user route

### Detected partner candidates

Continuity can also detect **probable provider suggestion messages** from operational chat.

Examples:

- "Green Kitchen may help"
- "Maybe CareBridge can cover tomorrow"
- "Ask Green Kitchen if they can take this over"

These are treated as **partner candidates**, not instantly trusted partners.

Flow:

1. a probable provider suggestion message is detected
2. a partner candidate record is saved
3. the candidate is posted for review
4. a human links or registers the provider properly
5. the provider gets a valid route
6. the provider is approved for live use

This means the app does **not** need every possible provider to be registered up front.

### Test this path on purpose

In a real workspace walkthrough, show this path end to end:

1. In a watched operational channel, post a message like:
   - `School feeding in Koramangala may stop Friday. Green Kitchen may be able to cover for three days.`
   - `Ask River Aid if they can support North Clinic Area nutrition until stock arrives.`
2. Let Continuity detect the provider suggestion.
3. Open `/continuity partner-review`.
4. Show the **Detected provider candidates** queue.
5. Click **Add as pending partner**.
6. Then show the follow-up operational step:
   - add a Slack route with `/continuity partner-route-set PartnerName #channel` or `/continuity partner-route-set PartnerName @user`
   - linked partner contacts can update their own route with the same command
7. Finish by approving the provider for live use.

That workflow proves:

- a provider can be discovered from conversation
- the app does not require every provider to be pre-registered
- human review still stays in control

## What Continuity detects

### Risk intake

Continuity can detect:

- service continuity risk signals
- crisis-linked operational risk
- urgency clues
- service and location hints
- probable provider suggestion messages
- optional external weather disruption signals near watched service areas

### What it extracts

From important messages, the app tries to extract:

- service
- location
- risk type
- deadline / timing hints
- entity hints
- provider candidate context

## NLP pipeline

The runtime NLP pipeline supports a hybrid layout:

### Main detector

- loaded from `models2` when available
- falls back to `model1` if needed
- predicts:
  - `risk_label`
  - `crisis_label`
  - `should_store`
  - `autopilot_single_message_trigger`

This is the main "is this a real continuity risk?" model.

### Risk type classifier

- loaded from `model2`
- predicts the continuity-risk category

Examples:

- `FUNDING`
- `STOCKOUT`
- `PARTNER_GAP`
- `ACCESS`
- `STAFFING`
- `LOGISTICS`
- `SECURITY`
- `PROGRAM_SHUTDOWN`

### NER model

- loaded from `model3`
- extracts named entities and structured hints from important messages

### Provider suggestion detection

Provider suggestion detection is currently **hybrid**, not a dedicated trained fourth model.

It uses:

- partner-suggestion trigger phrases
- context / regex extraction
- false-positive filtering
- optional hosted AI refinement when enabled

That means:

- risk detection is model-based
- provider suggestion detection is mostly heuristic-based

## Key features

### Autopilot live detection

- normal messages in monitored channels can trigger continuity risk alerts without `/continuity scan`
- external weather watch can add early disruption warnings for configured service areas in the daily briefing

### Slack Assistant panel

- assistant prompts can show open cases
- investigate a risk
- find a replacement provider
- summarize channel risks
- summarize a thread
- produce meeting / huddle recaps from pasted notes

### Real-Time Search evidence

- Continuity uses Slack `assistant.search.context` to search the workspace for matching historical signals
- evidence cards can show channel name, timestamp, and message link

### MCP tool integration

- local MCP tools support partner matching
- handoff readiness checks
- case status tracking
- crisis-context lookup

### SQLite persistence

- cases
- signals
- approvals
- monitored channels
- settings
- partner candidates
- partners
- event history

all survive restart

### Partner response loop

- providers can accept, ask for more information, or decline directly from Slack actions

### App Home dashboard

- role-aware view of active risks
- waiting approvals
- saved services
- people protected
- next actions

### Impact reporting

- `/continuity impact`
- App Home metrics
- covered services
- active risks
- escalations
- estimated people protected

### External risk watch

- `/continuity external-watch`
- Open-Meteo forecast checks for configured service areas
- highlights likely rain, storm, or wind disruption before teams report it manually

### Internal search

- `/continuity search <query>` searches local cases, partners, partner candidates, approvals, events, and stored risk signals

## Repository map

- [app.py](./app.py) - Slack app entry point and workflow orchestration
- [app_home.py](./app_home.py) - App Home dashboard builder
- [database.py](./database.py) - SQLite persistence layer
- [mcp_server.py](./mcp_server.py) - local MCP server
- [mcp_client.py](./mcp_client.py) - client wrapper for MCP tool calls
- [rts_search.py](./rts_search.py) - Slack search integration for evidence
- [enterprise_search.py](./enterprise_search.py) - internal Continuity search over local records
- [slack_context_reader.py](./slack_context_reader.py) - Slack channel and thread context reader for assistant flows
- [continuity_summarizer.py](./continuity_summarizer.py) - continuity-focused summarizer for assistant channel, thread, and recap flows
- [modules](./modules) - summarization, privacy, digest, impact, onboarding, NLP
- [core](./core) - partner matching, provider candidate detection, autopilot engine, extraction logic
- [cards](./cards) - shared Block Kit builders
- [tests](./tests) - automated tests

## Architecture

High-level components:

- **Slack workspace**
  - slash command
  - monitored message events
  - Block Kit cards
  - App Home
  - assistant panel

- **Slack Bolt app**
  - orchestration
  - case workflow
  - routing and permissions

- **Real-Time Search integration**
  - workspace evidence lookup through Slack search and channel-resolution APIs

- **MCP server**
  - provider matcher
  - handoff requirements checker
  - case status tracker
  - crisis context fetcher

- **SQLite**
  - `data/continuitybridge.db`

- **Partner directory**
  - SQLite-backed in `data/continuitybridge.db`
  - optional legacy bootstrap import from `data/partners.json` only when `CONTINUITY_BOOTSTRAP_PARTNERS_JSON=1`

- **NLP layer**
  - `models2` or `model1` for main risk detection
  - `model2` for risk type
  - `model3` for named entity extraction

## Local requirements

- Python 3.11+ recommended
- Slack app with Socket Mode enabled
- Slack bot token and app token
- local model folders present:
  - `models2` or `model1`
  - `model2`
  - `model3`

## Environment variables

Create a `.env` file in the project root.

Minimum:

```env
SLACK_BOT_TOKEN=xoxb-your-bot-token
SLACK_APP_TOKEN=xapp-your-app-level-token
CONTINUITY_ADMINS=U123,U456
```

Recommended / optional:

```env
API_KEY=optional-hosted-ai-key
LLM_BASE_URL=optional-hosted-summary-api
RISK_MAIN_URL=optional-hosted-main-risk-api
RISK_TYPE_URL=optional-hosted-risk-type-api
NER_URL=optional-hosted-ner-api
CONTINUITY_USE_HOSTED_NLP=0

SLACK_USER_TOKEN=optional

CONTINUITY_APPROVAL_CHANNEL_ID=optional
ESCALATION_CHANNEL_ID=optional
DIGEST_CHANNEL_ID=optional
DIGEST_TIME=08:00
EXTERNAL_RISK_WATCH_ENABLED=0
EXTERNAL_RISK_WATCH_AREAS_JSON=Koramangala|School Feeding Program;North Clinic Area|Nutrition Support
EXTERNAL_RISK_WATCH_DAYS=3
CONTINUITY_BOOTSTRAP_PARTNERS_JSON=0
```

Notes:

- `SLACK_USER_TOKEN` is recommended for stronger Real-Time Search evidence results
- hosted AI is optional; if it is not configured, Continuity falls back to local/rule-based summaries and guides
- `EXTERNAL_RISK_WATCH_AREAS_JSON` accepts `Area|Service;Area 2|Service 2`
- if external watch areas are not configured, Continuity can fall back to case locations and partner coverage locations
- `CONTINUITY_BOOTSTRAP_PARTNERS_JSON=0` keeps the provider directory empty after reset; set it to `1` only when you intentionally want starter providers from `data/partners.json`

## Slack app setup

At a minimum, configure:

1. **Socket Mode**
2. **Slash command**
   - `/continuity`
3. **Event subscriptions**
   - `app_home_opened`
   - `app_mention`
   - `message.channels`
   - `message.groups` if you want private-channel monitoring
4. **Bot scopes**
   - `app_mentions:read`
   - `chat:write`
   - `commands`
   - `users:read`
   - `channels:history`
   - `groups:history` for private-channel monitoring
   - `channels:read`
   - `groups:read` for private-channel name resolution
   - `im:write` for direct provider DM routing

Depending on how you deploy and test, you may also need:

- DM permissions for direct provider routing if your workspace requires additional approval
- Slack search access for stronger evidence resolution

After changing scopes or events, reinstall the app.

## Running the app

### Option 1: one command

```bash
bash start.sh
```

This starts:

- the MCP server on port `8080`
- the Slack app process

### Option 2: run services separately

Terminal 1:

```bash
uvicorn mcp_server:app --port 8080
```

Terminal 2:

```bash
python app.py
```

## First-time setup in Slack

Recommended path:

1. run `/continuity setup`
2. choose monitored channels
3. configure digest, escalation, and approval routing
4. optionally turn on external weather watch and set service areas
5. assign roles
6. register or review providers
7. run `/continuity health`

## Main commands

### Operational commands

- `/continuity help`
- `/continuity setup`
- `/continuity dashboard`
- `/continuity impact`
- `/continuity digest`
- `/continuity config set external-watch on`
- `/continuity external-watch` checks and manages watched areas
- `/continuity search <query>`
- `/continuity health`

### Detection commands

- `/continuity scan Koramangala`
- `/continuity watch`
- `/continuity unwatch`
- `/continuity channels`

### Case commands

- `/continuity case Koramangala`
- `/continuity new`
- `/continuity escalate Koramangala`

### Partner / admin commands

- `/continuity partner-register`
- `/continuity partner-review`
- `/continuity approve-partner PartnerName`
- `/continuity deactivate-partner PartnerName`
- `/continuity partner-route-set PartnerName #channel-or-@user`
- `/continuity partner-capacity PartnerName AVAILABLE`
- `/continuity partner-load PartnerName 1 3`
- `/continuity reset confirm` clears cases and activity, keeps setup and partners
- `/continuity reset keep-partners confirm` clears cases, setup, watched channels, and activity, keeps partners
- `/continuity reset all confirm` clears everything, including partners

## Role model

Continuity uses role-based actions.

- **Field reporters**
  - surface risks
  - trigger scans

- **Coordinators**
  - investigate
  - find cover
  - draft handoffs
  - escalate

- **Approvers**
  - approve handoffs
  - manage routing settings
  - approve provider entries

- **Partners**
  - respond to assigned handoff requests

## Slack Assistant behaviors

Current assistant capabilities:

- **Show Open Cases**
  - reads open cases from SQLite
  - hides `Covered` and `Closed`

- **Investigate Risk**
  - can inspect recent channel messages when opened from a channel
  - can also investigate pasted text directly

- **Find Replacement Partner**
  - uses typed service / location when present
  - falls back to the active or latest open case
  - calls MCP partner matcher first
  - falls back to the local partner directory if MCP is unavailable

- **Summarize Channel Risks**
  - reads recent channel messages
  - ignores casual chatter
  - summarizes only service continuity risks

- **Thread Summary**
  - when used inside a thread, reads thread replies and summarizes continuity risk

- **Meeting / Huddle Recap**
  - summarizes pasted meeting or huddle notes
  - does not capture audio

## Real-Time Search evidence

The RTS path is used to:

- search the workspace for matching continuity-risk signals with Slack `assistant.search.context`
- pull message text
- resolve channel names
- include timestamps
- include permalinks for evidence cards

For best results:

- the bot must have access to the relevant channels
- private-channel evidence requires private-channel access and events
- `SLACK_USER_TOKEN` is recommended because Slack bot-token RTS calls can require an `action_token`
- if RTS is unavailable in a sandbox, Continuity falls back to legacy Slack message search for evidence only

## Data and persistence

Persistent data lives in:

- SQLite database: `data/continuitybridge.db`
- partner directory tables inside `data/continuitybridge.db`
- optional legacy bootstrap file: `data/partners.json`, disabled by default

Stored data includes:

- cases
- signals
- monitored channels
- workspace settings
- alert state / alert controls
- partner candidates
- approved / pending providers
- approvals
- events / audit history

## Demo / clean mode

Continuity runs in clean mode by default.

- `CONTINUITY_BOOTSTRAP_PARTNERS_JSON=0` or unset
  - provider directory starts empty after `/continuity reset all confirm`
  - register providers through Slack

- `CONTINUITY_BOOTSTRAP_PARTNERS_JSON=1`
  - when the provider database is empty, the app can import starter providers from `data/partners.json`
  - use this only for demo seeding

Restart the app after changing this value.

## Testing

Run the test suite:

```bash
python -m pytest -q
```

Manual Slack testing should cover:

- slash commands
- Assistant prompts
- channel message autopilot detection
- partner candidate review
- partner routing by channel or DM
- partner response actions
- App Home
- impact and digest views
- internal search

## Current implementation notes

- providers need either a Slack channel route or a Slack user route before they are operationally ready for live handoff
- detected provider suggestions are saved as partner candidates first
- approval alone is not enough if the provider has no route
- if hosted AI is not configured, the workflow still runs with local/rule-based summaries

## Why this project exists

Continuity is meant to be more than a chatbot. It is a continuity-handoff workflow that stays inside Slack, watches real operational signals, structures the case, identifies replacement providers, and moves the team through the handoff before a health, nutrition, feeding, or relief service fails.
