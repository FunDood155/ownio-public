import asyncio
import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import httpx

from playgrounds.terminal.cli import Terminal, choose_index, terminal_text
from playgrounds.terminal.ollama import ORIGIN, OllamaClient, OllamaError
from playgrounds.terminal.session import SUGGESTED_MODEL, PlaygroundError, Session, Stats

SMALL = "qwen3.5:2b-q4_K_M"
THIRD = "qwen3.5:0.8b-q8_0"


def event(content="", thinking="", *, done=False, **metrics):
    return json.dumps({
        "message": {"role": "assistant", "content": content, "thinking": thinking},
        "done": done,
        **metrics,
    }).encode() + b"\n"


class Chunks(httpx.AsyncByteStream):
    def __init__(self, *pieces, delay=0):
        self.pieces = pieces
        self.delay = delay
        self.closed = False
        self.started = asyncio.Event()

    async def __aiter__(self):
        self.started.set()
        for piece in self.pieces:
            await asyncio.sleep(self.delay)
            yield piece

    async def aclose(self):
        self.closed = True


class FakeOllama:
    def __init__(self):
        self.installed = [SMALL, SUGGESTED_MODEL, THIRD]
        self.resident = set()
        self.capabilities = ["completion", "thinking"]
        self.details = {}
        self.calls = []
        self.output = None
        self.change_residency = True

    async def handle(self, request):
        self.assert_local(request)
        path = request.url.path
        data = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, path, data))
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.99.1"})
        if path == "/api/tags":
            return httpx.Response(200, json={
                "models": [{"name": name, "size": 2000000000} for name in self.installed],
            })
        if path == "/api/ps":
            return httpx.Response(200, json={
                "models": [{"model": name, "context_length": 4096} for name in sorted(self.resident)],
            })
        if path == "/api/show":
            return httpx.Response(200, json={"capabilities": self.capabilities, **self.details})
        if path == "/api/generate":
            if self.change_residency:
                if data["keep_alive"] == 0:
                    self.resident.discard(data["model"])
                else:
                    self.resident.add(data["model"])
            return httpx.Response(200, json={"done": True})
        if path == "/api/chat":
            if data["keep_alive"] != 0:
                self.resident.add(data["model"])
            return self.output or httpx.Response(
                200,
                stream=Chunks(event("Hello"), event(" there.", done=True, eval_count=4,
                                                     eval_duration=2_000_000_000)),
            )
        raise AssertionError(path)

    @staticmethod
    def assert_local(request):
        if str(request.url).split("/api/")[0] != ORIGIN:
            raise AssertionError(f"Unexpected request origin {request.url}")

    @property
    def mutations(self):
        return [(path, payload) for _, path, payload in self.calls
                if path in ("/api/chat", "/api/generate")]


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeOllama()
        self.session = Session(OllamaClient(transport=httpx.MockTransport(self.fake.handle)))
        await self.session.refresh()

    def ignore_text(self, kind, text):
        pass

    async def test_startup_gets_version_catalog_and_suggests_4b_without_loading(self):
        self.assertEqual(self.session.version, "0.99.1")
        self.assertEqual(self.session.selected, SUGGESTED_MODEL)
        self.assertEqual([model.name for model in self.session.installed], self.fake.installed)
        self.assertEqual(self.fake.mutations, [])
        self.assertEqual(await self.session.residents(), [])

    async def test_empty_catalog_and_no_default(self):
        for catalog in ([], [SMALL]):
            with self.subTest(catalog=catalog):
                self.fake.installed = catalog
                session = Session(self.session.client)
                await session.refresh()
                self.assertIsNone(session.selected)
                self.assertEqual(len(session.installed), len(catalog))
                with self.assertRaisesRegex(PlaygroundError, "Choose an installed model"):
                    await session.chat("Hello", self.ignore_text)
        self.assertFalse(self.fake.mutations)

    async def test_explicit_load_and_unload(self):
        model = await self.session.load()
        self.assertEqual(model.name, SUGGESTED_MODEL)
        self.assertEqual(self.fake.mutations[0], ("/api/generate", {
            "model": SUGGESTED_MODEL, "stream": False, "keep_alive": "5m",
            "options": {"num_ctx": 4096},
        }))
        self.assertEqual((await self.session.residents())[0].context, 4096)
        self.assertTrue(await self.session.unload(SUGGESTED_MODEL))
        self.assertEqual(self.fake.mutations[1][1]["keep_alive"], 0)
        self.assertEqual(await self.session.residents(), [])
        self.assertIsNone(self.session.started_model)

    async def test_unrelated_resident_blocks_inference_and_requires_explicit_unload(self):
        self.fake.resident.add(THIRD)
        await self.session.switch(SMALL)
        with self.assertRaisesRegex(PlaygroundError, THIRD):
            await self.session.load()
        with self.assertRaisesRegex(PlaygroundError, THIRD):
            await self.session.chat("Hello", self.ignore_text)
        self.assertFalse(self.fake.mutations)
        self.assertTrue(await self.session.unload(THIRD))
        self.assertEqual(self.fake.mutations[0][1]["model"], THIRD)
        await self.session.load()
        self.assertEqual(self.fake.resident, {SMALL})

    async def test_switch_verifies_unload_before_next_load_and_clears_history(self):
        await self.session.chat("Hello", self.ignore_text)
        self.assertEqual(await self.session.switch(SMALL), SUGGESTED_MODEL)
        self.assertEqual(self.session.history, [])
        self.assertEqual(self.session.stats.model, SUGGESTED_MODEL)
        self.assertEqual(self.fake.resident, set())
        await self.session.load()
        self.assertEqual([payload["model"] for _, payload in self.fake.mutations],
                         [SUGGESTED_MODEL, SUGGESTED_MODEL, SMALL])
        unload = next(i for i, (_, path, payload) in enumerate(self.fake.calls)
                      if path == "/api/generate" and payload["keep_alive"] == 0)
        self.assertEqual(self.fake.calls[unload + 1][1], "/api/ps")

    async def test_unverified_switch_preserves_selection_history_and_blocks_new_work(self):
        await self.session.chat("Hello", self.ignore_text)
        earlier = self.session.history.copy()
        self.fake.change_residency = False
        with self.assertRaisesRegex(OllamaError, "verify the unload"):
            await self.session.switch(SMALL)
        self.assertEqual(self.session.selected, SUGGESTED_MODEL)
        self.assertEqual(self.session.history, earlier)
        with self.assertRaisesRegex(PlaygroundError, "may still be working"):
            await self.session.load()
        self.assertEqual(len(self.fake.mutations), 2)

    async def test_success_status_alone_does_not_verify_load(self):
        self.fake.change_residency = False
        with self.assertRaisesRegex(OllamaError, "verify the load"):
            await self.session.load()
        self.assertTrue(self.session.uncertain)
        self.assertIsNone(self.session.started_model)

    async def test_existing_resident_model_is_not_claimed_for_exit(self):
        self.fake.resident.add(SUGGESTED_MODEL)
        await self.session.chat("Hello", self.ignore_text)
        self.assertEqual(self.session.used_model, SUGGESTED_MODEL)
        self.assertIsNone(self.session.started_model)

    async def test_catalog_revalidated_before_mutation(self):
        self.fake.installed.remove(SUGGESTED_MODEL)
        with self.assertRaisesRegex(PlaygroundError, "no longer installed"):
            await self.session.load()
        self.assertFalse(self.fake.mutations)

    async def test_cloud_catalog_entry_and_remote_alias_rejected(self):
        cloud = "example:cloud"
        self.fake.installed.append(cloud)
        with self.assertRaisesRegex(PlaygroundError, "Cloud model"):
            await self.session.switch(cloud)
        self.fake.details = {"remote_host": "https://example.invalid"}
        with self.assertRaisesRegex(PlaygroundError, "Cloud model"):
            await self.session.chat("Hello", self.ignore_text)
        self.assertFalse(self.fake.mutations)

    async def test_streaming_chunks_history_and_final_stats(self):
        pieces = []
        split = event("Café").replace(b"\\u00e9", "é".encode())
        split_at = split.index(b"\xc3") + 1
        stream = Chunks(
            b"\n" + event(thinking="Reasoning") + split[:split_at],
            split[split_at:],
            event("!", done=True, total_duration=3_000_000_000, load_duration=100,
                  eval_count=4, eval_duration=2_000_000_000, prompt_eval_count=2,
                  prompt_eval_duration=1_000_000_000).rstrip(b"\n"),
        )
        self.fake.output = httpx.Response(200, stream=stream)
        self.session.settings.apply("think", "on")
        self.session.settings.apply("output", "128")
        self.session.settings.apply("keep-alive", "1m")
        await self.session.chat("Hello", lambda *piece: pieces.append(piece))
        self.assertEqual(pieces, [("thinking", "Reasoning"), ("content", "Café"), ("content", "!")])
        self.assertTrue(stream.closed)
        self.assertEqual(self.session.history[-1], {"role": "assistant", "content": "Café!"})
        payload = self.fake.mutations[0][1]
        self.assertEqual(payload["options"], {"num_ctx": 4096, "num_predict": 128})
        self.assertEqual(payload["keep_alive"], "1m")
        self.assertIs(payload["think"], True)
        stats = self.session.stats
        self.assertEqual(stats.rate(stats.output_tokens, stats.generation_ns), 2)
        self.assertEqual(stats.rate(stats.input_tokens, stats.prompt_ns), 2)
        self.assertIsNotNone(stats.first_content_seconds)
        self.assertEqual(stats.total_ns, 3_000_000_000)
        self.fake.output = None
        await self.session.chat("Follow-up", self.ignore_text)
        self.assertEqual([item["content"] for item in self.fake.mutations[-1][1]["messages"]],
                         ["Hello", "Café!", "Follow-up"])
        self.session.clear()
        self.assertEqual(self.session.history, [])

    async def test_thinking_off_and_immediate_keep_alive(self):
        self.session.settings.apply("keep-alive", "0")
        with self.assertRaisesRegex(PlaygroundError, "Set keep-alive"):
            await self.session.load()
        sections = []
        self.fake.output = httpx.Response(200, stream=Chunks(event("yes", "hidden", done=True)))
        await self.session.chat("Hello", lambda *piece: sections.append(piece))
        self.assertEqual(sections, [("content", "yes")])
        self.assertEqual(self.fake.mutations[0][1]["keep_alive"], 0)
        self.assertIs(self.fake.mutations[0][1]["think"], False)
        self.assertIsNone(self.session.started_model)

    async def test_unsupported_thinking_stops_before_inference(self):
        self.fake.capabilities = ["completion"]
        self.session.settings.apply("think", "on")
        with self.assertRaisesRegex(PlaygroundError, "support"):
            await self.session.chat("Hello", self.ignore_text)
        self.assertFalse(self.fake.mutations)
        self.fake.details = {"thinking": {"values": ["low", "medium", "high"]}}
        self.session.settings.apply("think", "off")
        with self.assertRaisesRegex(PlaygroundError, "does not support"):
            await self.session.chat("Hello", self.ignore_text)
        self.fake.details = {"thinking": {"values": [False]}}
        await self.session.chat("Hello", self.ignore_text)
        self.assertIs(self.fake.mutations[-1][1]["think"], False)

    async def test_byte_and_message_budget_refuse_before_io(self):
        for prompt, error in (("🐍" * 1025, "4 KiB"), ("x" * 4000, "context budget")):
            with self.subTest(error=error):
                with self.assertRaisesRegex(PlaygroundError, error):
                    await self.session.chat(prompt, self.ignore_text)
        self.session.history = [
            {"role": role, "content": "x"} for _ in range(10) for role in ("user", "assistant")
        ]
        with self.assertRaisesRegex(PlaygroundError, "History is full"):
            await self.session.chat("Hello", self.ignore_text)
        self.assertFalse(self.fake.mutations)
        self.assertEqual(len(self.session.history), 20)

    async def test_oversized_completed_answer_does_not_remove_previous_history(self):
        await self.session.chat("Earlier", self.ignore_text)
        previous = self.session.history.copy()
        self.fake.output = httpx.Response(200, stream=Chunks(event("x" * 8192, done=True)))
        note = await self.session.chat("Hello", self.ignore_text)
        self.assertIn("exceeded the history limit", note)
        self.assertEqual(self.session.history, previous)
        self.assertIsNotNone(self.session.stats)

    async def test_malformed_or_truncated_stream_never_commits_partial_turn(self):
        for tail in (b"", b"not-json\n", b'{"done":false}\n', b'{"done":true,"message":[]}', b"x" * 262145):
            with self.subTest(tail=tail[:50]):
                session = Session(self.session.client)
                await session.refresh()
                chunks = Chunks(event("partial"), tail)
                self.fake.output = httpx.Response(200, stream=chunks)
                output = []
                with self.assertRaises(OllamaError):
                    await session.chat("Hello", lambda _, text: output.append(text))
                self.assertEqual(output, ["partial"])
                self.assertFalse(session.history)
                self.assertIsNone(session.stats)
                self.assertTrue(chunks.closed)
                self.assertTrue(session.uncertain)
                await session.refresh()
                with self.assertRaisesRegex(PlaygroundError, "may still be working"):
                    await session.chat("No overlap", self.ignore_text)

    async def test_http_and_stream_errors_are_redacted(self):
        self.fake.output = httpx.Response(404, json={"error": "secret content model not found"})
        with self.assertRaisesRegex(OllamaError, "HTTP 404") as caught:
            await self.session.chat("Hello", self.ignore_text)
        self.assertNotIn("secret content", str(caught.exception))
        self.assertFalse(self.session.uncertain)
        self.fake.output = httpx.Response(200, stream=Chunks(
            event("partial"), b'{"error":"secret content: context length exceeded"}\n',
        ))
        with self.assertRaisesRegex(OllamaError, "context rejected") as caught:
            await self.session.chat("Hello", self.ignore_text)
        self.assertNotIn("secret content", str(caught.exception))
        self.assertFalse(self.session.history)
        self.fake.output = httpx.Response(500, json={"error": "secret content: out of memory"})
        with self.assertRaisesRegex(OllamaError, "insufficient memory") as caught:
            await self.session.chat("Hello", self.ignore_text)
        self.assertNotIn("secret content", str(caught.exception))
        self.assertTrue(self.session.uncertain)

    async def test_total_deadline_covers_stream_and_closes_it(self):
        client = OllamaClient(transport=httpx.MockTransport(self.fake.handle), total_seconds=0.05)
        session = Session(client)
        await session.refresh()
        stream = Chunks(*[event("a") for _ in range(10)], delay=0.02)
        self.fake.output = httpx.Response(200, stream=stream)
        with self.assertRaisesRegex(OllamaError, "timed out"):
            await session.chat("Hello", self.ignore_text)
        self.assertTrue(stream.closed)
        self.assertTrue(session.uncertain)
        self.assertFalse(session.history)

    async def test_interrupt_during_inference_closes_stream_and_locks_session(self):
        stream = Chunks(event("never delivered"), delay=30)
        self.fake.output = httpx.Response(200, stream=stream)
        task = asyncio.create_task(self.session.chat("Hello", self.ignore_text))
        await asyncio.wait_for(stream.started.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stream.closed)
        self.assertTrue(self.session.uncertain)
        self.assertFalse(self.session.history)


class TransportAndTerminalTests(unittest.TestCase):
    def test_offline_terminal_retries_then_exits(self):
        attempts = []

        def offline(request):
            attempts.append(request.url.path)
            raise httpx.ConnectError("raw connection error", request=request)

        terminal = Terminal(Session(OllamaClient(transport=httpx.MockTransport(offline))))
        output = io.StringIO()
        with patch("builtins.input", side_effect=["/refresh", "/exit"]), redirect_stdout(output):
            terminal.run()
        self.assertEqual(attempts, ["/api/version", "/api/version"])
        self.assertIn("offline or unreachable", output.getvalue())
        self.assertNotIn("raw connection error", output.getvalue())
        self.assertIn("Ownio session ended", output.getvalue())

    def test_redirect_to_external_origin_is_blocked(self):
        requests = []

        def redirect(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={"Location": "https://example.invalid"})

        client = OllamaClient(transport=httpx.MockTransport(redirect))
        with self.assertRaisesRegex(OllamaError, "HTTP 302"):
            asyncio.run(client.version())
        self.assertEqual(requests, [f"{ORIGIN}/api/version"])

    def test_read_timeout_httpx(self):
        def timed_out(request):
            raise httpx.ReadTimeout("raw body", request=request)

        client = OllamaClient(transport=httpx.MockTransport(timed_out))
        with self.assertRaisesRegex(OllamaError, "timed out") as caught:
            asyncio.run(client.version())
        self.assertTrue(caught.exception.uncertain)
        self.assertNotIn("raw body", str(caught.exception))

    def test_invalid_metadata_json(self):
        def invalid(_request):
            return httpx.Response(200, content=b"<html>private content</html>")

        client = OllamaClient(transport=httpx.MockTransport(invalid))
        with self.assertRaisesRegex(OllamaError, "malformed JSON") as caught:
            asyncio.run(client.version())
        self.assertNotIn("private content", str(caught.exception))

    def test_invalid_choices_terminal_controls_and_missing_stats(self):
        self.assertEqual(choose_index("2", 4), 1)
        self.assertIsNone(choose_index("", 4))
        for number in ("-1", "9", "one", "²", "1" * 5000):
            with self.subTest(number=number[:15]), self.assertRaises(PlaygroundError):
                choose_index(number, 4)
        self.assertEqual(terminal_text("\x1b[31mHi\x00\n", multiline=True), "[31mHi\n")
        stats = Stats.from_done(SMALL, {"eval_count": 0, "eval_duration": 0}, 0.1, None)
        self.assertIsNone(stats.rate(stats.output_tokens, stats.generation_ns))
        self.assertIsNone(stats.input_tokens)
        output = io.StringIO()
        with redirect_stdout(output):
            Terminal(Session(OllamaClient())).show_stats(stats)
        self.assertIn("0 tokens", output.getvalue())
        self.assertIn("unavailable", output.getvalue())
        self.assertNotIn("\x1b", output.getvalue())

    def test_terminal_displays_partial_reply_and_blocks_followup(self):
        fake = FakeOllama()
        fake.output = httpx.Response(200, stream=Chunks(event("partial answer")))
        terminal = Terminal(Session(OllamaClient(transport=httpx.MockTransport(fake.handle))))
        output = io.StringIO()
        inputs = ["1", "Hello", "Another prompt", "/menu", "5", "6", "1", "y", "1", "/status", "/exit"]
        with patch("builtins.input", side_effect=inputs), redirect_stdout(output):
            terminal.run()
        self.assertIn("partial answer", output.getvalue())
        self.assertIn("[Incomplete response]", output.getvalue())
        self.assertIn("Inference is blocked", output.getvalue())
        self.assertEqual(len(fake.mutations), 1)

    def test_terminal_declines_unload_on_switch_without_mutating(self):
        fake = FakeOllama()
        session = Session(OllamaClient(transport=httpx.MockTransport(fake.handle)))
        asyncio.run(session.refresh())
        asyncio.run(session.load())
        terminal = Terminal(session)
        with patch("builtins.input", side_effect=["1", "n"]), redirect_stdout(io.StringIO()):
            terminal.choose_model()
        self.assertEqual(session.selected, SUGGESTED_MODEL)
        self.assertEqual(len(fake.mutations), 1)

    def test_eof_and_interrupt_at_prompt_exit(self):
        for interrupt in (EOFError, KeyboardInterrupt):
            with self.subTest(interrupt=interrupt):
                fake = FakeOllama()
                terminal = Terminal(Session(OllamaClient(transport=httpx.MockTransport(fake.handle))))
                output = io.StringIO()
                with patch("builtins.input", side_effect=interrupt), redirect_stdout(output):
                    terminal.run()
                self.assertIn("Ownio session ended", output.getvalue())
                self.assertFalse(fake.mutations)


class NavigationTests(unittest.TestCase):
    def run_terminal(self, inputs, fake=None, *, interactive=False):
        if fake is None:
            fake = FakeOllama()
        session = Session(OllamaClient(transport=httpx.MockTransport(fake.handle)))
        output = io.StringIO()
        with (
            patch("builtins.input", side_effect=inputs) as prompts,
            patch("sys.stdin.isatty", return_value=interactive),
            redirect_stdout(output),
        ):
            Terminal(session).run()
        return fake, session, output.getvalue(), [call.args[0] for call in prompts.call_args_list]

    def test_repeated_main_menu_actions_and_invalid_input_never_infer(self):
        inputs = ["3", "8", "3", "2", "99", "0", "9", "hello", "7", "4", "0", "0"]
        fake, _, output, prompts = self.run_terminal(inputs)
        self.assertFalse(fake.mutations)
        self.assertEqual(output.count("Connected to Ollama 0.99.1."), 2)
        self.assertIn("Numbers navigate the main menu", output)
        self.assertIn("Enter a number from 1 to 3", output)
        self.assertIn("Select a number from 0 to 8", output)
        self.assertIn("No completed chat request yet.", output)
        self.assertNotIn("You: ", prompts)
        self.assertEqual(prompts.count("Select an option: "), 9)
        self.assertIn("Ownio session ended.", output)

    def test_chat_numeric_prompts_and_resume_preserve_history_model_and_settings(self):
        inputs = [
            "2", "1", "4", "3", "256", "0", "1", "1", "/menu", "3", "1", "3", "0",
            "/not-a-command", "/menu", "0",
        ]
        fake, session, output, prompts = self.run_terminal(inputs)
        chats = [payload for path, payload in fake.mutations if path == "/api/chat"]
        self.assertEqual([item["messages"][-1]["content"] for item in chats], ["1", "3", "0"])
        self.assertEqual([item["content"] for item in chats[1]["messages"]], ["1", "Hello there.", "3"])
        self.assertTrue(all(item["model"] == SMALL and item["options"]["num_predict"] == 256
                            for item in chats))
        self.assertEqual(len(session.history), 6)
        self.assertEqual(output.count("OWNIO / CHAT"), 2)
        self.assertIn(SMALL + "\nHello there.", output)
        self.assertIn("Unknown command", output)
        self.assertEqual(prompts.count("You: "), 6)

    def test_interactive_settings_validate_and_return_to_caller(self):
        inputs = [
            "4", "4", "1", "2", "9", "1", "3", "1025", "text", "128", "3", "0",
            "2", "0", "0", "5", "1", "/settings", "2", "2", "2", "3", "3", "1024", "0",
            "/settings think off", "/settings output 375", "/settings keep-alive 1m", "Prompt", "/exit",
        ]
        fake, session, output, prompts = self.run_terminal(inputs)
        self.assertIn("Thinking mode: ON", output)
        self.assertIn("Keep-alive: 0", output)
        self.assertIn("Output limit: 128 tokens", output)
        self.assertIn("Output limit: 1024 tokens", output)
        self.assertIn("Output must be between 1 and 1024", output)
        self.assertIn("Set keep-alive to 1m or 5m before using /load", output)
        self.assertEqual(prompts[-2:], ["You: ", "You: "])
        self.assertEqual(len(fake.mutations), 1)
        path, payload = fake.mutations[0]
        self.assertEqual(path, "/api/chat")
        self.assertEqual(payload["keep_alive"], "1m")
        self.assertIs(payload["think"], False)
        self.assertEqual(payload["options"], {"num_ctx": 4096, "num_predict": 375})
        self.assertEqual(session.settings.output, 375)

    def test_switch_from_chat_can_cancel_then_verifies_unload_before_load(self):
        inputs = ["1", "Before", "/settings output 256", "/switch", "1", "n", "After cancel",
                  "/models", "1", "y", "/load", "After switch", "/exit"]
        fake, session, output, _ = self.run_terminal(inputs)
        self.assertIn("Switch cancelled.", output)
        self.assertIn("Unloaded " + SUGGESTED_MODEL + " (verified by /api/ps).", output)
        self.assertEqual([path for path, _ in fake.mutations],
                         ["/api/chat", "/api/chat", "/api/generate", "/api/generate", "/api/chat"])
        after_cancel = fake.mutations[1][1]["messages"]
        self.assertEqual([item["content"] for item in after_cancel], ["Before", "Hello there.", "After cancel"])
        unload = next(i for i, (_, path, data) in enumerate(fake.calls)
                      if path == "/api/generate" and data["keep_alive"] == 0)
        self.assertEqual(fake.calls[unload + 1][1], "/api/ps")
        self.assertEqual(fake.mutations[-1][1]["messages"], [{"role": "user", "content": "After switch"}])
        self.assertEqual(session.selected, SMALL)
        self.assertEqual(session.settings.output, 256)

    def test_menu_load_unload_back_and_exit_cleanup_use_confirmation(self):
        inputs = ["5", "6", "bad", "0", "6", "1", "n", "6", "1", "y", "5", "0", "y"]
        fake, _, output, _ = self.run_terminal(inputs, interactive=True)
        self.assertIn("Model status: Not resident (last verified)", output)
        self.assertIn("Model status: Resident (last verified)", output)
        self.assertIn("Unload cancelled.", output)
        self.assertEqual([payload["keep_alive"] for _, payload in fake.mutations], ["5m", 0, "5m", 0])
        self.assertFalse(fake.resident)
        self.assertIn("Ownio session ended.", output)

    def test_failed_residency_shows_unknown_even_with_selected_tag(self):
        fake = FakeOllama()
        original_handler = fake.handle

        async def fail_residency(request):
            if request.url.path == "/api/ps":
                return httpx.Response(503, json={"error": "busy"})
            return await original_handler(request)

        fake.handle = fail_residency
        _, _, output, _ = self.run_terminal(["3", "0"], fake)
        self.assertIn(f"Selected model: {SUGGESTED_MODEL}", output)
        self.assertIn("Model status: Unknown", output)
        self.assertNotIn("(last verified)", output)

    def test_chat_shortcuts_and_submenu_interrupt_use_existing_cleanup(self):
        inputs = ["1", "/load", "/unload", "0", "/help", "/stats", "/clear", "/settings",
                  KeyboardInterrupt, "y"]
        fake, session, output, _ = self.run_terminal(inputs, interactive=True)
        self.assertEqual([payload["keep_alive"] for _, payload in fake.mutations], ["5m", 0])
        self.assertFalse(fake.resident)
        self.assertFalse(session.history)
        self.assertIn("Chat history cleared.", output)
        self.assertIn("Ownio session ended.", output)


if __name__ == "__main__":
    unittest.main()
