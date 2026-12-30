"""Terminal interaction and presentation for the Ownio playground."""

import argparse
import asyncio
import os
import sys
from enum import Enum, auto

from .ollama import OllamaClient, OllamaError
from .session import CONTEXT, SUGGESTED_MODEL, Model, PlaygroundError, Session, Stats

TEAL = "\x1b[38;2;20;184;166m"
AQUA = "\x1b[38;2;103;232;249m"
RESET = "\x1b[0m"

MAIN_OPTIONS = {
    "1": ("Start conversation", None),
    "2": ("Select model", "/models"),
    "3": ("Runtime status", "/status"),
    "4": ("Inference settings", "/settings"),
    "5": ("Load model", "/load"),
    "6": ("Unload model", "/unload"),
    "7": ("Performance statistics", "/stats"),
    "8": ("Help", "/help"),
    "0": ("Exit Ownio", "/exit"),
}

HELP = """Choose [1] Start conversation to chat. Numbers navigate the main menu.
  /menu               Return to the main menu and keep the current chat
  /models, /switch    List installed models and choose one
  /load, /unload      Load the selected model or choose a resident model to unload
  /clear              Start a fresh chat with the selected model
  /settings           Open the interactive settings menu
  /settings think on|off
  /settings output 1–1024
  /settings keep-alive 0|1m|5m
  /status, /refresh   View residency or retry connection and refresh models
  /stats              View the most recent completed chat request
  /help, /exit        Show this menu or quit Ownio
  0                   Go back in a submenu or exit from the main menu"""


class Mode(Enum):
    MENU = auto()
    CHAT = auto()
    EXIT = auto()


def read_input(prompt: str) -> str:
    # At a prompt, Ctrl+C and EOF both take the normal exit path.
    try:
        return input(prompt)
    except KeyboardInterrupt:
        raise EOFError from None


def terminal_text(text: str, *, multiline: bool = False) -> str:
    # Render model text literally without allowing terminal-control sequences.
    return "".join(
        char for char in text if char.isprintable() or (multiline and char in "\n\t")
    )


def choose_index(raw: str, count: int) -> int | None:
    value = raw.strip()
    if not value or value == "0":
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > len(str(count)):
        raise PlaygroundError(f"Enter a number from 1 to {count}, or 0 to go back.")
    index = int(value) - 1
    if not 0 <= index < count:
        raise PlaygroundError(f"Enter a number from 1 to {count}, or 0 to go back.")
    return index


def select_index(prompt: str, count: int) -> int | None:
    while True:
        try:
            return choose_index(read_input(prompt), count)
        except PlaygroundError as error:
            print(f"Error · {error}")


def size_text(size: int | None) -> str:
    return f"{size / 1024**3:.2f} GiB" if size is not None else "size unavailable"


def seconds(ns: int | None) -> float | None:
    return ns / 1e9 if ns is not None else None


def metric(value: float | int | None, unit: str = "", decimals: int = 0) -> str:
    return "unavailable" if value is None else f"{value:.{decimals}f}{unit}"


class Terminal:
    def __init__(self, session: Session):
        self.session = session
        self.color = (
            sys.stdin.isatty()
            and sys.stdout.isatty()
            and "NO_COLOR" not in os.environ
            and os.environ.get("TERM") != "dumb"
        )
        self.last_section: str | None = None
        self.runtime_version: str | None = None
        self.selected_resident: bool | None = None

    def accent(self, label: str, color: str = TEAL) -> str:
        return f"{color}{label}{RESET}" if self.color else label

    def show_menu(self) -> None:
        print()
        print(self.accent("OWNIO"))
        print("Your models. Your infrastructure.")
        if self.runtime_version is None:
            print("Ollama: Offline or unavailable")
        else:
            print(f"Ollama: Connected · {terminal_text(self.runtime_version)} (last check)")
        print(f"Selected model: {self.session.selected or 'none'}")
        residency = "Unknown · use Runtime status"
        if self.session.selected is None:
            residency = "No model selected"
        elif self.selected_resident is not None:
            state = "Resident" if self.selected_resident else "Not resident"
            residency = f"{state} (last verified)"
        print(f"Model status: {residency}")
        if self.session.uncertain:
            print("Runtime completion is uncertain. Check status and exit before starting another request.")
        print()
        print(self.accent("MAIN MENU", AQUA))
        for key, (label, _) in MAIN_OPTIONS.items():
            print(f"  [{key}] {label}")
        print("  /refresh  Retry connection and refresh the model catalog")

    def show_chat(self) -> None:
        thinking = "ON" if self.session.settings.thinking else "OFF"
        print()
        print(self.accent("OWNIO / CHAT", AQUA))
        print(f"Model: {self.session.selected or 'none'} · Thinking: {thinking} · Context: {CONTEXT} tokens")
        print("Type a message. /menu returns to the menu · /clear starts fresh · /help shows commands")

    def refresh(self) -> None:
        self.runtime_version = None
        self.selected_resident = None
        try:
            asyncio.run(self.session.refresh())
        except OllamaError as error:
            if self.session.version is None:
                print(f"Connection unavailable. {error} Use /refresh to retry.")
                return
            print(f"Connected to Ollama {terminal_text(self.session.version)}. Catalog unavailable.")
            print(f"{error} Use /refresh to retry.")
        finally:
            self.runtime_version = self.session.version
        if self.session.installed is not None:
            print(f"Installed model entries: {len(self.session.installed)}.")
            if not self.session.installed:
                print("No models were found. Use /refresh to check the catalog again.")
        try:
            self.show_residents(self.read_residents())
        except OllamaError as error:
            print(f"Residency unavailable. {error}")

    def read_residents(self) -> list[Model]:
        self.selected_resident = None
        residents = asyncio.run(self.session.residents())
        if self.session.selected is not None:
            self.selected_resident = any(model.name == self.session.selected for model in residents)
        return residents

    def show_residents(self, models: list[Model]) -> None:
        print(self.accent("Resident models"))
        if not models:
            print("  None reported by Ollama.")
        for model in models:
            context = f"{model.context} tokens" if model.context else "unavailable"
            expiry = terminal_text(model.expires_at or "") or "unavailable"
            print(f"  {model.name}  ·  {size_text(model.size)}  ·  context {context}  ·  expires {expiry}")

    def choose_model(self) -> None:
        if self.session.installed is None:
            raise PlaygroundError("The installed model list is unavailable. Use /refresh.")
        models = self.session.installed
        if not models:
            print("No installed models. Use /refresh to check again.")
            return
        print(self.accent("SELECT MODEL", AQUA))
        for index, model in enumerate(models, start=1):
            notes = []
            if model.name == self.session.selected:
                notes.append("selected")
            if model.name == SUGGESTED_MODEL:
                notes.append("suggested")
            if model.remote:
                notes.append("cloud entry")
            suffix = f"  ({', '.join(notes)})" if notes else ""
            print(f"  [{index}] {model.name}  ·  {size_text(model.size)}{suffix}")
        print("  [0] Back")
        choice = select_index("Select a model: ", len(models))
        if choice is None:
            return
        target = models[choice].name
        if target == self.session.selected:
            print(f"{target} is already selected.")
            return
        if self.session.used_model:
            description = f"Switch to {target}, clear chat, and unload {self.session.used_model} if resident?"
            if read_input(f"{description} [y/N] ").strip().lower() != "y":
                print("Switch cancelled.")
                return
        self.selected_resident = None
        previous = asyncio.run(self.session.switch(target))
        if previous:
            print(f"Unloaded {previous} (verified by /api/ps).")
        print(f"Selected {target}. History cleared.")

    def load(self) -> None:
        self.selected_resident = None
        model = asyncio.run(self.session.load())
        self.selected_resident = True
        print(f"Loaded {model.name} (verified by /api/ps).")

    def unload(self) -> None:
        if self.session.installed is None:
            raise PlaygroundError("The installed model list is unavailable. Use /refresh.")
        installed = {model.name for model in self.session.installed if not model.remote}
        models = [
            model for model in self.read_residents() if model.name in installed and not model.remote
        ]
        if not models:
            print("No installed resident model is available to unload.")
            return
        print(self.accent("UNLOAD MODEL", AQUA))
        for index, model in enumerate(models, start=1):
            print(f"  [{index}] {model.name}")
        print("  [0] Back")
        choice = select_index("Select a resident model: ", len(models))
        if choice is not None:
            self.confirm_unload(models[choice].name)

    def confirm_unload(self, name: str) -> None:
        if read_input(f"Unload {name}? [y/N] ").strip().lower() != "y":
            print("Unload cancelled.")
            return
        self.selected_resident = None
        unloaded = asyncio.run(self.session.unload(name))
        if name == self.session.selected:
            self.selected_resident = False
        if unloaded:
            print(f"Unloaded {name} (verified by /api/ps).")
        else:
            print(f"{name} is already absent from /api/ps.")

    def show_stats(self, stats: Stats | None) -> None:
        if stats is None:
            print("No completed chat request yet.")
            return
        print(self.accent(f"Last completed chat · {stats.model}", AQUA))
        print(
            f"  Ollama · total {metric(seconds(stats.total_ns), ' s', 2)}"
            f"  ·  load {metric(seconds(stats.load_ns), ' s', 2)}"
        )
        print(
            f"  Input  · {metric(stats.input_tokens, ' tokens')}"
            f"  ·  {metric(stats.rate(stats.input_tokens, stats.prompt_ns), ' t/s', 2)}"
        )
        print(
            f"  Output · {metric(stats.output_tokens, ' tokens')}"
            f"  ·  {metric(stats.rate(stats.output_tokens, stats.generation_ns), ' t/s', 2)}"
        )
        print(
            f"  Client · wall {metric(stats.wall_seconds, ' s', 2)}"
            f"  ·  first answer text {metric(stats.first_content_seconds, ' s', 2)}"
        )
        if stats.reason == "length":
            print("  Ollama reported that generation reached its length limit.")

    def change_settings(self, argument: str) -> None:
        if not argument:
            self.settings_menu()
            return
        parts = argument.split()
        if len(parts) != 2:
            raise PlaygroundError("Use /help for the available settings.")
        self.session.settings.apply(*parts)
        print("Settings updated for subsequent requests.")

    def settings_menu(self) -> None:
        settings = self.session.settings
        while True:
            thinking = "ON" if settings.thinking else "OFF"
            print()
            print(self.accent("INFERENCE SETTINGS", AQUA))
            print(f"  [1] Thinking mode: {thinking} (toggle)")
            print(f"  [2] Keep-alive: {settings.keep_alive}")
            print(f"  [3] Output limit: {settings.output} tokens")
            print(f"      Context: {CONTEXT} tokens (fixed)")
            print("  [0] Back")
            choice = select_index("Select a setting: ", 3)
            if choice is None:
                return
            if choice == 0:
                settings.apply("think", "off" if settings.thinking else "on")
                print("Thinking updated for subsequent requests.")
            elif choice == 1:
                self.choose_keep_alive()
            else:
                self.choose_output_limit()

    def choose_keep_alive(self) -> None:
        print("  [1] Immediate release after chat (0)")
        print("  [2] 1m")
        print("  [3] 5m")
        print("  [0] Back")
        choice = select_index("Select a keep-alive duration: ", 3)
        if choice is not None:
            self.session.settings.apply("keep-alive", ("0", "1m", "5m")[choice])
            print("Keep-alive updated for subsequent requests.")

    def choose_output_limit(self) -> None:
        while True:
            value = read_input("Output limit in tokens (1–1024, or 0 to go back): ").strip()
            if value in ("", "0"):
                return
            try:
                self.session.settings.apply("output", value)
            except PlaygroundError as error:
                print(f"Error · {error}")
            else:
                print("Output limit updated for subsequent requests.")
                return

    def show_text(self, kind: str, piece: str) -> None:
        if kind != self.last_section:
            if self.last_section is not None:
                print()
            if kind == "thinking":
                label = "Thinking from Ollama"
            else:
                label = self.session.selected or "Assistant"
            print(self.accent(label, AQUA))
            self.last_section = kind
        print(terminal_text(piece, multiline=True), end="", flush=True)

    def send_prompt(self, prompt: str) -> None:
        self.last_section = None
        self.selected_resident = None
        try:
            note = asyncio.run(self.session.chat(prompt, self.show_text))
        except (OllamaError, KeyboardInterrupt):
            if self.last_section is not None:
                print("\n[Incomplete response]")
            raise
        if self.last_section is not None:
            print()
        if note:
            print(note)
        self.show_stats(self.session.stats)

    def command(self, line: str, mode: Mode) -> Mode:
        command, *rest = line.split(maxsplit=1)
        argument = rest[0] if rest else ""
        if command != "/settings" and argument:
            raise PlaygroundError("Use /help for command syntax.")
        match command:
            case "/exit":
                return Mode.EXIT
            case "/menu":
                return Mode.MENU
            case "/models" | "/switch":
                self.choose_model()
            case "/load":
                self.load()
            case "/unload":
                self.unload()
            case "/clear":
                self.session.clear()
                print("Chat history cleared.")
            case "/settings":
                self.change_settings(argument)
            case "/status":
                self.status()
            case "/refresh":
                self.refresh()
            case "/stats":
                self.show_stats(self.session.stats)
            case "/help":
                print(HELP)
            case _:
                raise PlaygroundError("Unknown command. Use /help.")
        if mode is Mode.CHAT and command in ("/models", "/switch", "/settings", "/refresh"):
            self.show_chat()
        return mode

    def menu_choice(self, choice: str) -> Mode:
        if choice.startswith("/"):
            return self.command(choice, Mode.MENU)
        if choice not in MAIN_OPTIONS:
            raise PlaygroundError("Select a number from 0 to 8, or use /refresh.")
        _, command = MAIN_OPTIONS[choice]
        if command is None:
            self.show_chat()
            return Mode.CHAT
        return self.command(command, Mode.MENU)

    def status(self) -> None:
        self.runtime_version = None
        self.selected_resident = None
        self.runtime_version = asyncio.run(self.session.client.version())
        print(f"Connected to Ollama {terminal_text(self.runtime_version)}.")
        print(f"Selected model: {self.session.selected or 'none'}.")
        if self.session.installed is not None:
            print(f"Installed entries at last catalog check: {len(self.session.installed)}.")
        self.show_residents(self.read_residents())
        if self.session.uncertain:
            print("A previous operation may still be running. Inference is blocked in this session.")

    def exit(self) -> None:
        if self.session.uncertain:
            print("Ollama may still be working. Inspect it locally before starting another request.")
        elif self.session.started_model and sys.stdin.isatty():
            try:
                self.confirm_unload(self.session.started_model)
            except (KeyboardInterrupt, EOFError, OllamaError, PlaygroundError):
                print("Exit unload was not verified. Check residency with Ollama.")
        print("Ownio session ended.")

    def run(self) -> None:
        try:
            self.refresh()
        except KeyboardInterrupt:
            print("\nStartup check cancelled. Use /refresh to retry.")
        mode = Mode.MENU
        while mode is not Mode.EXIT:
            try:
                if mode is Mode.MENU:
                    self.show_menu()
                    mode = self.menu_choice(read_input("Select an option: ").strip())
                else:
                    line = read_input("You: ")
                    if line.lstrip().startswith("/"):
                        mode = self.command(line.strip(), Mode.CHAT)
                    elif line.strip():
                        self.send_prompt(line)
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print("\nOperation cancelled locally.")
                if self.session.uncertain:
                    print("Ollama may still be working. Use /status and /exit.")
            except (OllamaError, PlaygroundError) as error:
                print(f"Error · {error}")
                if self.session.uncertain:
                    print("Runtime completion is uncertain. Use /status and /exit.")
        self.exit()


def main(prog: str = "python -m playgrounds.terminal") -> None:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Ownio's local Ollama terminal playground.",
        epilog="Select a numbered menu option or type /help. Ollama: http://127.0.0.1:11434",
    )
    parser.parse_args()
    Terminal(Session(OllamaClient())).run()
