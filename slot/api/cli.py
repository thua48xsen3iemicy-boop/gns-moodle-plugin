"""The console of an IOL node for its initial provisioning (`iol-cli`, `iol-console`; CONTRACTS.md 4.2).

The slot types the provisioning commands of an IOL node into its Telnet console once, when the project is created:

1. Wake the console: Enter (after a second of silence, then every WAKE_INTERVAL) until a prompt stays on the screen (SLOT_IOL_CLI_BOOT_TIMEOUT, 180 s by default). On the
   way the initial configuration dialog gets "no", "terminate autoinstall?" "yes", "Press RETURN to get started" an
   Enter. A user EXEC prompt (`>`) gets `enable`; a console that asks for a username or a password fails the lab: the
   steps need privileged EXEC without a login. `terminal length 0` and `terminal width 512`: no `--More--`, long
   lines are echoed as they are.
2. Each command (`ProvisionCommand.command`) starts in privileged EXEC (`end` if the one before left a configuration
   mode open) and is one or more lines, typed one by one, each after the prompt of the line before; `timeout_seconds`
   bounds the whole command. A line is done when the prompt follows its echo (or, when the
   echo cannot be found, for instance a syslog message cut it, when the prompt has stayed for QUIET seconds).
   Questions of IOS are answered (QUESTIONS): `[confirm]` and a default in brackets (`Destination filename
   [startup-config]?`) with Enter, `[yes/no]` with "no", `--More--` with a space. A line whose output has an IOS error
   (ERROR_RE: `% Invalid input`, `% Incomplete command`, `% Please define a domain-name first` …; syslog messages
   `%FACILITY-N-MNEMONIC:` are not errors) fails the lab.
3. After the last command: `end` if the console is in a configuration mode, `write memory` (what the commands changed is
   in the running configuration only, and a stopped project starts again from NVRAM), then the terminal is put back:
   `terminal no length`, `terminal no width`, the command history of the line is emptied (`terminal history size 0`,
   `terminal no history size`: a student must not find the typed lines, passwords among them, under the arrow key),
   and `disable` if the slot typed `enable`.

Failures are CliFailed with a stable code and `output` (the end of what the console printed): the manager finds the
step of the teacher by the number of the command (docs/lab-setup/README.md §14). Nothing of this exchange reaches the
console history of the slot (api/console.py): that records only what consoles opened through the slot's WebSocket
see, and none is open before the project is READY.
"""

import asyncio
import os
import re
import time

from api.console import TelnetStripper

POLL = 0.25  # s: how often a silent console is looked at again
QUIET = 1.0  # s a prompt must stay on the screen when its line's echo was not seen (and while waking the console)
WAKE_INTERVAL = 5.0  # s of silence after which a waking console gets another Enter
TERMINAL_TIMEOUT = 10  # s for each line the slot types itself (terminal settings, end, enable, disable)
SAVE_TIMEOUT = 60  # s for `write memory`
RESPONSE_LIMIT = 262144  # characters of the output of one line
TRANSCRIPT_LIMIT = 16384  # characters of the whole exchange kept for `output`
OUTPUT_LIMIT = 4000  # characters of `output.stdout` of the error, as PROVISION_OUTPUT_LIMIT of the lifecycle
LINE_LIMIT = 100  # characters of the IOS line in the error message

# A line of IOS that rejects what was typed. Informational lines (`% Generating 2048 bit RSA keys`, `% You already have
# RSA keys`) and warnings are not errors.
ERROR_RE = re.compile(
    r"^\s*%\s*(?:Invalid|Incomplete|Ambiguous|Unknown|Unrecognized|Error|Bad\b|Cannot|Can't|Please define)"
    r"|^\s*%.*\boverlaps with\b"
)
SYSLOG_RE = re.compile(r"^\s*%[A-Z0-9_]+-\d+-[A-Z0-9_]+:")  # %LINK-3-UPDOWN: …, a message of the device itself
LOGIN_RE = re.compile(r"(?:^|\s)(?:Username|Password|login):\s*$", re.I)
MORE_RE = re.compile(r"-+\s*More\s*-+")
# (pattern on the last line on the screen, what is typed): the first that matches answers.
QUESTIONS = (
    (re.compile(r"initial configuration dialog\?.*\[yes/no\]:?\s*$", re.I), "no\r"),
    (re.compile(r"terminate autoinstall\?.*\[yes\]:?\s*$", re.I), "yes\r"),
    (re.compile(r"\[confirm\]\s*$"), "\r"),
    (re.compile(r"\[(?:yes/no|no/yes)\]:?\s*$", re.I), "no\r"),
    (re.compile(r"[\[(]y/n[\])](?:\s*\[[yn]\])?:?\s*$", re.I), "n\r"),
    (re.compile(r"\[[^\]\r\n]*\]\?\s*$"), "\r"),  # Destination filename [startup-config]?
)
CONFIG_PROMPT_RE = re.compile(r"\([^)\r\n]*\)#\s*$")
PROMPT_HOST_RE = re.compile(r"^(.*?)(?:\([^)\r\n]*\))?[>#]\s*$")


class CliFailed(RuntimeError):
    """The provisioning of an IOL node failed: `code` for the manager, `output` with the end of the console."""

    def __init__(self, code, message, transcript=""):
        super().__init__(message)
        self.code = code
        self.output = {"stdout": transcript[-OUTPUT_LIMIT:], "stderr": ""}


class _Timeout(Exception):
    def __init__(self, data):
        super().__init__("timeout")
        self.data = data


class _Login(Exception):
    def __init__(self, line):
        super().__init__(line)
        self.line = line


def boot_timeout():
    try:
        value = int(os.getenv("SLOT_IOL_CLI_BOOT_TIMEOUT", "180"))
    except ValueError:
        value = 180
    return max(10, min(value, 600))


def last_line(text):
    """What is on the last line of the screen: after the last line feed and carriage return."""
    return text.rsplit("\n", 1)[-1].rsplit("\r", 1)[-1]


def ios_error(output):
    """The first line of `output` with which IOS rejected what was typed, or None."""
    for line in output.replace("\r", "\n").split("\n"):
        if ERROR_RE.match(line) and not SYSLOG_RE.match(line):
            return line.strip()
    return None


def tail_of(text):
    """The last non-empty line of `text`, short: what a timeout reports."""
    lines = [line.strip() for line in text.replace("\r", "\n").split("\n") if line.strip()]
    return lines[-1][:LINE_LIMIT] if lines else ""


class Console:
    """One Telnet connection to the console of an IOL node, driven line by line."""

    def __init__(self, reader, writer, prompt):
        self.reader, self.writer = reader, writer
        self.prompt = re.compile(prompt)
        self.parser = TelnetStripper()
        self.transcript = ""
        self.screen = ""  # The prompt the last exchange ended with

    def is_prompt(self, line):
        return bool(line.strip()) and bool(self.prompt.search(line))

    def host(self, line):
        found = PROMPT_HOST_RE.match(line.strip())
        return found[1] if found else None

    async def type(self, text):
        self.writer.write(text.encode("ascii").replace(b"\xff", b"\xff\xff"))
        await self.writer.drain()

    async def exchange(self, line, deadline):
        """Type `line` and Enter and return the output up to the prompt (None: wake the console until a prompt stays)."""
        known = self.host(self.screen) if self.screen else None
        if line is not None:
            await self.type(line + "\r")
        # Waking: what the console prints first may be a question; an Enter only after QUIET seconds of silence.
        wake = QUIET
        data, mark = "", 0  # What came after typing; questions before `mark` are answered
        last = time.monotonic()
        echo = (line or "").strip()
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise _Timeout(data)
            try:
                chunk = await asyncio.wait_for(self.reader.read(4096), min(POLL, deadline - now))
            except asyncio.TimeoutError:
                chunk = None
            if chunk == b"":
                raise ConnectionError("the console closed")
            if chunk:
                raw, reply = self.parser.feed(chunk)
                if reply:
                    self.writer.write(reply)
                    await self.writer.drain()
                text = raw.decode("latin-1")
                data += text
                self.transcript = (self.transcript + text)[-TRANSCRIPT_LIMIT:]
                last = time.monotonic()
                if len(data) > RESPONSE_LIMIT:
                    raise CliFailed("IOL_CLI_FAILED", "IOL console output limit exceeded", self.transcript)
            recent = data[mark:]
            screen = last_line(recent)
            answer = self.answer(recent, screen)
            if answer is not None:
                await self.type(answer)
                mark, last = len(data), time.monotonic()
                continue
            quiet = time.monotonic() - last >= QUIET
            if self.is_prompt(screen):
                if quiet:
                    break
                if echo:
                    at = data.find(echo)
                    if at >= 0 and "\n" in data[at:] and known is not None and self.host(screen) == known:
                        break
            elif line is None and time.monotonic() - last >= wake:
                await self.type("\r")  # A console that waits for it, is still booting, or lost an Enter
                last, wake = time.monotonic(), WAKE_INTERVAL
        self.screen = screen.strip()
        return data

    def answer(self, recent, screen):
        if "Press RETURN to get started" in recent:
            return "\r"
        if MORE_RE.search(screen):
            return " "
        line = screen.strip()
        if LOGIN_RE.search(line):
            raise _Login(line)
        for pattern, answer in QUESTIONS:
            if pattern.search(line):
                return answer
        return None

    def mode(self):
        if CONFIG_PROMPT_RE.search(self.screen):
            return "config"
        return "privileged" if self.screen.endswith("#") else "user"


async def run_commands(port, commands, prompt, node="?"):
    """Type `commands` (ProvisionCommand dicts) into the console of the IOL node on local `port` and save them."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 3)
    console = Console(reader, writer, prompt)
    node = str(node)[:64]

    def failed(code, text):
        return CliFailed(code, text, console.transcript)

    try:
        # 1. A prompt, privileged EXEC, a terminal without pages.
        try:
            await console.exchange(None, time.monotonic() + boot_timeout())
        except _Timeout as exc:
            raise failed("IOL_CLI_TIMEOUT", f"IOL console showed no prompt on node {node} in {boot_timeout()} s: "
                         f"{tail_of(exc.data)}") from None
        except _Login as exc:
            raise failed("IOL_CLI_FAILED", f"IOL console failed on node {node} before the first command: "
                         f"the console asks for a login ({exc.line[:40]})") from None
        enabled = False
        try:
            if console.mode() == "config":
                await console.exchange("end", time.monotonic() + TERMINAL_TIMEOUT)
            if console.mode() == "user":
                await console.exchange("enable", time.monotonic() + TERMINAL_TIMEOUT)
                enabled = True
        except _Login:
            raise failed("IOL_CLI_FAILED", f"IOL console failed on node {node} before the first command: "
                         "enable asks for a password") from None
        except _Timeout as exc:
            raise failed("IOL_CLI_TIMEOUT", f"IOL console did not reach privileged EXEC on node {node}: "
                         f"{tail_of(exc.data)}") from None
        if console.mode() != "privileged":
            raise failed("IOL_CLI_FAILED", f"IOL console failed on node {node} before the first command: "
                         f"no privileged EXEC prompt ({console.screen[:40]})")
        await settings(console, ("terminal length 0", "terminal width 512"), failed, node)

        # 2. The commands, line by line.
        for n, cmd in enumerate(commands, 1):
            timeout = cmd["timeout_seconds"]
            deadline = time.monotonic() + timeout
            if console.mode() == "config":
                # Every command starts in privileged EXEC, whatever mode the one before left open.
                await settings(console, ("end",), failed, node)
            for m, line in enumerate(cmd["command"].split("\n"), 1):
                if not line.strip():
                    continue
                where = f"IOL console command {n} line {m}"
                try:
                    output = await console.exchange(line, deadline)
                except _Timeout as exc:
                    raise failed("IOL_CLI_TIMEOUT", f"{where} timed out on node {node} after {timeout} s: "
                                 f"{tail_of(exc.data)}") from None
                except _Login as exc:
                    raise failed("IOL_CLI_FAILED", f"{where} failed on node {node}: IOS asks for a password "
                                 f"({exc.line[:40]})") from None
                error = ios_error(output)
                if error is not None:
                    raise failed("IOL_CLI_FAILED", f"{where} failed on node {node}: {error[:LINE_LIMIT]}")

        # 3. Saved, the terminal as it was.
        try:
            if console.mode() == "config":
                await console.exchange("end", time.monotonic() + TERMINAL_TIMEOUT)
            output = await console.exchange("write memory", time.monotonic() + SAVE_TIMEOUT)
        except (_Timeout, _Login) as exc:
            data = exc.data if isinstance(exc, _Timeout) else exc.line
            raise failed("IOL_CLI_SAVE_FAILED", f"IOL console could not save the configuration on node {node}: "
                         f"{tail_of(data)}") from None
        error = ios_error(output)
        if error is not None or console.mode() != "privileged":
            raise failed("IOL_CLI_SAVE_FAILED", f"IOL console could not save the configuration on node {node}: "
                         f"{(error or console.screen)[:LINE_LIMIT]}")
        restore = ["terminal no length", "terminal no width", "terminal history size 0", "terminal no history size"]
        await settings(console, restore + (["disable"] if enabled else []), failed, node)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def settings(console, lines, failed, node):
    """Lines the slot types itself: an error of IOS is not fatal (an image may lack one), a lost prompt is."""
    for line in lines:
        try:
            await console.exchange(line, time.monotonic() + TERMINAL_TIMEOUT)
        except (_Timeout, _Login):
            raise failed("IOL_CLI_TIMEOUT", f"IOL console did not answer `{line}` on node {node}") from None
