# voice-try

Ask a question out loud and hear the answer. Run `voice.py`, press Enter, speak, press Enter again.

```
your voice -> Whisper (local) -> text -> FreeLLMAPI router -> Gemini -> text -> Kokoro (local) -> speech
```

Your voice never leaves your machine. The text of your question and the answer go to the model provider, and, if you turn on tracing (below), to Langfuse as well.

## Everything needed for a fully working setup

The Python packages are not enough. These four things must also be in place.

### 1. Python packages

Python 3.12 on macOS. The script uses the macOS `say` command as a fallback voice.

```bash
cd voice-try
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

On an Intel Mac, `onnxruntime` stops at 1.23.2. pip picks that version by itself.

### 2. Whisper speech recognition (downloads itself)

The first run downloads `Systran/faster-whisper-base.en` (about 148 MB) from Hugging Face
into `~/.cache/huggingface/hub/`. Nothing to do by hand. Change `WHISPER_MODEL` in `voice.py`
for other languages (`base`) or a smaller model (`tiny.en`).

### 3. Kokoro voice files (download by hand, not in git)

Without them the script still works and uses the macOS `say` voice.
They are too large for git, so `models/` is git-ignored.

```bash
mkdir -p models
curl -L -o models/kokoro-v1.0.onnx https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
curl -L -o models/voices-v1.0.bin  https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
```

| File | Size |
|---|---|
| `kokoro-v1.0.onnx` | 326 MB |
| `voices-v1.0.bin` | 28 MB |

A smaller `kokoro-v1.0.int8.onnx` (92 MB) exists on the same release page. Change `KOKORO_MODEL`
in `voice.py` to use it. Pick a voice with `VOICE` (Kokoro has built-in voices only; it cannot copy yours).

### 4. The language model, through the FreeLLMAPI router

`voice.py` sends the question to a local router at `http://127.0.0.1:3001`, which forwards it to Gemini.
You need Node.js 20.18 or newer with npm, the router, and a Google AI Studio key.

Install [FreeLLMAPI](https://github.com/tashfeenahmed/freellmapi) as a local Node.js server, without
Docker, in a folder outside this repo (read it first, it will hold your keys):

```bash
git clone https://github.com/tashfeenahmed/freellmapi.git
cd freellmapi
npm install
(umask 077; node -e 'console.log("ENCRYPTION_KEY="+require("crypto").randomBytes(32).toString("hex")+"\nPORT=3001\nHOST=127.0.0.1\nNODE_ENV=production")' > .env)
npm run build
```

`HOST=127.0.0.1` keeps the router reachable from this machine only. Then start it, and leave it running:

```bash
node server/dist/index.js
```

Set it up once at <http://localhost:3001>:

1. Create the dashboard account.
2. On the **Keys** page, add your Google AI Studio key (from <https://aistudio.google.com/apikey>).
3. On the chat models page, expand **Fallback chains**, create a chain named `voice` with **Start empty**
   ticked, and click **Activate**. Set its **Routing strategy** to **Manual order**, then switch on only the
   Gemini model you want.
4. Copy the unified API key from the **Keys** page into `voice-try/.env` as `FREELLMAPI_API_KEY`.

Never paste keys into a chat or commit them.

`MODEL = "auto:voice"` in `voice.py` routes through that chain only. Disable every other model in it:
a new install also enables providers that need no key, and your questions would go to any you leave on.
To add Groq as a second choice, add a Groq key and enable `openai/gpt-oss-20b` below Gemini in the chain.

## Run

```bash
.venv/bin/python voice.py
```

macOS asks once to let the terminal use the microphone.

## Tools the model can call

The model can call four functions, defined in `voice.py` in the `TOOLS` table. Each call is printed as `[tool] name(args) -> result`. To add one, write a function and add an entry to `TOOLS` with a description and a parameter schema. Tool calling needs a model that supports it. Gemini needs the `thought_signature` of each tool call sent back with its result; the router supplies it and `voice.py` returns it unchanged.

| Tool | What it does |
|---|---|
| `get_current_time` | Current date and time. The model uses it to turn "Friday" into a real date. |
| `calculate` | Arithmetic only, evaluated safely. |
| `add_booking` | Books through the bookings backend: `date`, `time`, `title`, and an optional `duration` in minutes (30 unless said). "Book the dentist at 3pm Friday for an hour." "Book the whole day" is `00:00` for 1440 minutes. It books for the member in `BOOKINGS_MEMBER` only (Alice unless set) and cannot book for other people or add things. |
| `list_bookings` | Reads one day's bookings from the backend, with each duration, members and things: `date`. "What's on Friday?" |

### Booking needs the backend running

Bookings are stored by the server in [`../bookings-api`](../bookings-api/README.md), not by this app. Start it in a second terminal, from that folder:

```bash
.venv/bin/uvicorn main:create_app --factory --host 127.0.0.1 --port 8000
```

`BOOKINGS_API_URL` in `.env` points somewhere else if needed (default `http://127.0.0.1:8000`). If the backend is down or rejects a booking, the model is told why and says so; everything else keeps working. A booking that clashes with an existing one is refused and the model is told which booking it clashes with and who or what is busy; the app never retries on its own.

`BOOKINGS_MEMBER` in `.env` is the Member every booking from this app is made for. It must be a Member the backend knows: `Alice` or `Bob` to start with. Unset or empty, it means `Alice`.

`BOOKINGS_PIN` in `.env` is that Member's PIN, 4 to 8 digits. Unset or empty, it means `1234`, the local-development default the backend gives its start Members. The app signs in as that Member when it first needs to, keeps the token in memory, and signs in again once if the backend refuses the token. A PIN the backend refuses is reported to the model as an error, and is remembered for this run: the app fails without sending it again until `BOOKINGS_PIN` or `BOOKINGS_MEMBER` changes or the app restarts. A lock (429) is not remembered, so the next request sends the sign-in again. Five wrong PINs lock the Member in the backend for five minutes. The PIN and the token are never printed or traced.

`calendar.md` is the old file-based calendar, kept as an example. Nothing writes to it now.

### Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

They cover the booking tools against a stand-in server, so they need no microphone, model or router.

## Tracing with Langfuse (optional)

Every turn is traced to [Langfuse](https://langfuse.com), so you can see what was heard, which model answered, which tools ran, and how many tokens it cost. Without keys the app runs exactly as before and tracing is switched off.

1. Create a Langfuse project (cloud or self-hosted) and an API key pair under **Settings > API Keys**.
2. `cp .env.example .env` and fill in the three values. `.env` is git-ignored. Never paste keys into chat or commit them.
3. Run `voice.py` as usual.

What a trace looks like, following Langfuse's [best practices](https://langfuse.com/docs/observability/best-practices):

```
voice-turn                  one trace per spoken question; input = what you said, output = the answer
├── transcribe-speech       Whisper
├── answer-question         agent: the tool loop
│   ├── generate-response   one generation per model call: model, tokens, reasoning
│   ├── <tool name>         one per tool call, with its arguments and result
│   └── generate-response
└── speak-answer            Kokoro or macOS say
```

All turns of one run share a session (`voice-<id>`), and the model's earlier messages are repeated in each generation's input so the session reads as a conversation. Environment defaults to `development`; set `LANGFUSE_TRACING_ENVIRONMENT` to change it.

**Privacy:** with tracing on, your transcribed questions, the answers, tool arguments and results (such as your bookings) and the model's reasoning are stored in your Langfuse project. Your voice recording and API keys are never sent. To stop sending traces, remove the keys from `.env`.

The repo also contains the Langfuse agent skill in `.claude/skills/langfuse/` (from github.com/langfuse/skills), which agents use for instrumentation work.

## Troubleshooting

| Message | Cause |
|---|---|
| `Can't reach the router` | Start FreeLLMAPI: `node server/dist/index.js` in its folder. |
| `Router error 401` | Set `FREELLMAPI_API_KEY` in `.env` to the unified key from the router's Keys page. |
| `Router error 400 ... Profile 'voice'` | Create the `voice` chain and enable a model in it. |
| `Router error 429` or `503` | The model is rate limited or failing. Check the router's Keys and Analytics pages, or wait a few minutes. |
| `Kokoro files not found` | Step 3 not done. The macOS voice is used instead. |
