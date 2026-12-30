> **Reference note:** Earlier standalone terminal Playground workflow, retained as implemented. For the current hosted developer workflow see [developer API](../../docs/developer-api.md).

# Ownio Terminal Playground

**Your models. Your infrastructure.**

Use this internal terminal tool to inspect and chat with installed models on an
existing Ollama service at `http://127.0.0.1:11434`. The client uses native
Ollama endpoints and keeps the conversation and last request statistics in memory.

## Set up on Ubuntu

From an existing checkout with the playground branch and venv already set up,
fast-forward the branch and launch the app.

```bash
git switch feat/001-terminal-playground
git fetch origin
git merge --ff-only origin/feat/001-terminal-playground
source .venv/bin/activate
python app.py
```

For a fresh setup, clone the branch and install the pinned dependencies once.

```bash
git clone --branch feat/001-terminal-playground https://github.com/FunDood155/ownio.git
cd ownio
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r playgrounds/terminal/requirements.txt
python app.py
```

Use Python 3.12 or newer. `app.py` is a convenience launcher for this terminal
playground. `python -m playgrounds.terminal` opens the same application.
Both launchers support `--help` with the Ollama service offline.

## Main menu and conversation

| Option | Action |
| --- | --- |
| **1** Start conversation | Open `OWNIO / CHAT`. At `You:`, text and numbers are prompts. Use `/menu` to return and preserve the conversation. |
| **2** Select model | Choose an installed tag. The 4B tag is preselected when present. A confirmed model change clears chat. |
| **3** Runtime status | Check the connected Ollama version and verify residency. |
| **4** Inference settings | Toggle thinking, select 0, 1m, or 5m keep-alive, or enter a 1–1,024 token output limit. Context is fixed at 4,096 tokens. |
| **5** Load model | Preload the selected model and verify it through `/api/ps`. |
| **6** Unload model | Select a resident model and confirm the unload. |
| **7** Performance statistics | Show the most recent completed chat request. |
| **8** Help | Show navigation and slash commands. |
| **0** Exit Ownio | Exit the application. In submenus, **0** goes back. |

The main menu reports selection and residency separately. The residency line is
a snapshot from the last check, or **Unknown** if there is no verified result
for the selected model. Use **3** to check again. Use `/refresh` to retry the
connection and refresh the installed model catalog.

## Slash commands

| Command | Behavior |
| --- | --- |
| `/models`, `/switch` | Show exact catalog tags and disk sizes. Select by number. The 4B tag is preselected when present. Selecting a model clears chat. Switching away from a model used in this session asks before unloading it. |
| `/load` | Preload the selected model with a requested 4,096-token context. Verify residency through `/api/ps`. |
| `/unload` | Choose an installed resident model and explicitly confirm unloading it. |
| `/clear` | Clear in-memory chat. The last completed request's stats remain available. |
| `/settings` | Open interactive settings. Use **0** to return to the menu or chat you opened it from. |
| `/menu` | Return to the main menu and keep the current history, model, and settings. |
| `/settings think on` or `off` | Request Ollama's boolean thinking setting where supported. Thinking starts off. |
| `/settings output 128` | Set `num_predict` to 1–1,024 tokens. Default is 512. |
| `/settings keep-alive 0`, `1m`, or `5m` | Request immediate release after chat, or a one- or five-minute idle lifetime. Default is five minutes. Preloading requires `1m` or `5m`. |
| `/status`, `/refresh` | Inspect the current runtime and resident models, or retry connection and refresh the catalog. |
| `/stats` | Show Ollama's total and load durations, input and output token counts and rates, and locally measured wall time and time to first answer text. |
| `/help`, `/exit` | Show commands or exit. Interactive exit offers to unload the model this session brought into memory, subject to confirmation and current residency. |

After choosing **1**, enter a line of text to chat. A prompt can cold-load
the selected model. Settings apply to subsequent requests and persist when
you return to the menu or switch models. `/status`
shows the resident context only if Ollama reports it. The runtime may reload
a runner when request options require a different configuration.

## Limits and troubleshooting

- A prompt can occupy at most 4 KiB of UTF-8. History holds up to 20 messages and
  8 KiB of content. Admission estimates one token per UTF-8 byte plus 32 tokens
  per message and 256 for template overhead, then reserves the configured output
  budget within 4,096 tokens. Tokenization and model templates vary. Ollama may
  apply model-specific limits or truncate context. Use a shorter prompt or
  `/clear` if the playground rejects a turn. A completed answer that would
  exceed the history cap is displayed and the earlier history is preserved.
- The client makes sequential requests. Connection and read-idle limits are
  5 and 60 seconds. Read-only API calls have a 10-second total deadline. Each
  inference or load/unload request has a 180-second total deadline, followed by
  up to 8 seconds of residency verification for load/unload. The client limits
  response bodies and stream lines. No chat request is retried automatically.
- Ctrl+C during generation closes the client stream. Partial text is marked
  incomplete and the turn is dropped from history. If completion is uncertain,
  the session blocks further inference and load/unload. Check `/status`, exit,
  and confirm earlier work has settled before reopening. An empty
  resident list cannot prove cancellation or that the server queue is empty.
  Ctrl+C or Ctrl+D at any input prompt takes the normal exit path.
- If a different model is resident, wait for its expiry or explicitly select and
  confirm its unload. Coordinate with other Ollama clients first. Residency is
  a snapshot. Other clients can change Ollama state between requests and the
  playground cannot determine ownership or whether another client is using a model.
- The catalog can contain cloud aliases. The playground rejects cloud tags and
  models with remote metadata. If Ollama does not advertise compatible thinking
  settings, choose another local model or change the thinking setting. Thinking
  and answer text are shown separately. Only answer text enters history.
- For an offline runtime, `/refresh` retries discovery, and `/exit` remains
  available. If load or generation reports insufficient memory, check residency
  and use a smaller installed model once the runtime is idle. Missing stats are
  displayed as unavailable. Token rates and residency alone do not measure GPU
  allocation, hardware load, temperature, or available memory.
- Color is enabled for a terminal and can be suppressed with `NO_COLOR=1`.
  The playground makes no transcript files. Terminal scrollback and any shell
  redirection are controlled by the owner.

## Ubuntu live check

1. From the main menu choose **3**, **8**, then **3** again. Open **2**, check
   the catalog, enter an invalid number, and use **0** to return. Check **7**
   before generating. Expect the main menu to return after each action.
2. Open **4**. Toggle thinking, try all three keep-alive choices, and enter
   `1025` followed by `128` in the output control. Expect `1025` to be
   rejected. Choose `5m` for preloading and leave thinking off for the first
   chat. Use **0** to return to the main menu.
3. Under **2**, choose `qwen3.5:2b-q4_K_M` by its listed number. Choose **5**
   then use **3** or `ollama ps` to confirm 2B residency. Choose **1** and send
   `Define inference in one sentence.` Expect a streamed reply and stats.
   Use `/menu`, choose **7** to inspect stats, and choose **1** to resume.
   Send `Give one example of that.` to check that the prior turn is retained.
4. In chat, open `/settings`, toggle thinking on for a short prompt, and back
   out with **0**. Expect a separate thinking section if Ollama emits one.
   Turn thinking off again. Start a fresh chat with `/clear`.
5. Return with `/menu` and choose **2** to switch to `qwen3.5:0.8b-q8_0`.
   Confirm the switch and verify 2B is absent from `ollama ps` before loading
   0.8B. Use **5** and **6** to test load and confirmed unload. Load it again
   and choose **0** to test exit. Confirm the exit unload and check `ollama ps`.
6. Run the mocked offline test below to check refresh and clean exit while
   leaving the Ollama service alone.

## Mocked verification

From the root with the venv active:

```bash
python -m unittest discover -s tests/playgrounds/terminal -v
python -m compileall -q app.py playgrounds tests/playgrounds/terminal
python app.py --help
python -m playgrounds.terminal --help
python -m pip check
```

Run only the offline startup/retry/exit test:

```bash
python -m unittest discover -s tests/playgrounds/terminal -k offline_terminal -v
```

See Ollama's [native chat reference](https://docs.ollama.com/api/chat),
[thinking controls](https://docs.ollama.com/capabilities/thinking) and
[model loading FAQ](https://docs.ollama.com/faq) for the runtime semantics.
