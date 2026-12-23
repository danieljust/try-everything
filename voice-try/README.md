# voice-try

Ask a question out loud and hear the answer. Run `voice.py`, press Enter, speak, press Enter again.

```
your voice -> Whisper (local) -> text -> Free-LLM router -> Gemini -> text -> Kokoro (local) -> speech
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

### 4. The language model, through the Free-LLM router

`voice.py` sends the question to a local router at `http://127.0.0.1:4000`, which forwards it to Gemini.
You need Node.js 18.17 or newer, the router, and a Google AI Studio key.

Install the router from <https://github.com/nejib1/Free-LLM> (read it first, it will hold your keys):

```bash
npm install -g github:nejib1/Free-LLM
```

Set it up with the router stopped. `FREE_LLM_NO_ENV_IMPORT=1` stops the router copying keys from
shell variables such as `GEMINI_API_KEY`, which can bring back a wrong or old key.

```bash
export FREE_LLM_NO_ENV_IMPORT=1
free-llm stop
read -s "K?Paste Google key: " && free-llm keys add google-ai-studio "$K"; unset K
free-llm chain add voice google-ai-studio/gemini-3.5-flash-lite --no-fallback
free-llm keys        # check the Google key looks like AQ.A... or AIza..., not sk-...
free-llm start --daemon
```

Get the key at <https://aistudio.google.com/apikey>. Never paste keys into a chat or commit them.

`MODEL = "chain:voice"` in `voice.py` limits the script to the models in that list, so questions never
fall back to other providers by surprise. To add Groq as a second choice, add a Groq key the same way
and run:

```bash
free-llm chain add voice google-ai-studio/gemini-3.5-flash-lite groq-cloud/openai/gpt-oss-20b --no-fallback
```

The script reads the router's own local password from `~/.free-llm/config.json` by itself.
Set `FREE_LLM_API_KEY` only to override it.

## Run

```bash
.venv/bin/python voice.py
```

macOS asks once to let the terminal use the microphone.

## Tools the model can call

The model can call four functions, defined in `voice.py` in the `TOOLS` table. Each call is printed as `[tool] name(args) -> result`. To add one, write a function and add an entry to `TOOLS` with a description and a parameter schema. Tool calling needs a model that supports it. In our runs, Gemini through this router did not get past the first tool step, so add Groq as a second choice (see step 4 above) if you use the tools.

| Tool | What it does |
|---|---|
| `get_current_time` | Current date and time. The model uses it to turn "Friday" into a real date. |
| `calculate` | Arithmetic only, evaluated safely. |
| `add_calendar_event` | Books through the bookings backend: `date`, `time`, `title`. "Book 3pm next Friday for a dentist visit." |
| `list_bookings` | Reads one day's bookings from the backend: `date`. "What's on Friday?" |

### Booking needs the backend running

Bookings are stored by the server in [`../bookings-api`](../bookings-api/README.md), not by this app. Start it in a second terminal, from that folder:

```bash
.venv/bin/uvicorn main:create_app --factory --host 127.0.0.1 --port 8000
```

`BOOKINGS_API_URL` in `.env` points somewhere else if needed (default `http://127.0.0.1:8000`). If the backend is down or rejects a booking, the model is told why and says so; everything else keeps working.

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
| `Can't reach the router` | Run `free-llm start --daemon`. |
| `Router error 503 ... bad_request 400` | Google rejected the key. Run `free-llm keys`; it must not show `sk-...`. |
| `... cooling down` | The router pauses a model after failures. Restart it, or wait a few minutes. |
| `Kokoro files not found` | Step 3 not done. The macOS voice is used instead. |
