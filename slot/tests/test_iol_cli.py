"""The console of an IOL node for its initial provisioning (api/cli.py) against a fake IOS on a local Telnet port.

Real IOL cannot run here: FakeIos plays what the console of IOS does that matters to the slot — the boot, the initial
configuration dialog, "Press RETURN", user and privileged EXEC, configuration modes, echo, `--More--`, `[confirm]`,
questions, errors with `%`, slow commands, syslog messages that reprint the prompt (`logging synchronous`), the line
history. What the real console does differently is for the stand (docs/lab-setup/README.md §14).
"""

import asyncio

import pytest

from api import cli
from api.cli import CliFailed, run_commands

PROMPT = r"(?m)^[^\r\n]+[>#]\s*$"  # NodeSpec.cli_prompt by default


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(cli, "QUIET", 0.3)
    monkeypatch.setattr(cli, "WAKE_INTERVAL", 0.5)
    monkeypatch.setattr(cli, "POLL", 0.05)


class FakeIos:
    def __init__(self, *, dialog=False, press_return=True, enable_password=False, login=False, keys=False,
                 slow=0.0, syslog=False, mute_until_enter=0, paging=False, silent_boot=False, nvram_warning=True):
        self.dialog, self.press_return = dialog, press_return
        self.enable_password, self.login, self.keys = enable_password, login, keys
        self.slow, self.syslog, self.paging = slow, syslog, paging
        self.mute_until_enter = mute_until_enter  # Enters lost while booting
        self.silent_boot, self.nvram_warning = silent_boot, nvram_warning
        self.hostname, self.domain = "R1", None
        self.mode = "user"
        self.lines = []  # Every line typed, as IOS got it
        self.history = []  # The command history of the line
        self.history_on = True
        self.length = 24
        self.running, self.saved = [], None
        self.early = []  # Lines typed before IOS printed the prompt for them
        self.busy = False

    # ---------------------------------------------------------------- I/O

    async def char(self):
        while True:
            b = await self.reader.read(1)
            if not b:
                raise EOFError
            if b == b"\xff":  # Telnet answers of the client
                await self.reader.readexactly(2)
                continue
            if self.busy and b == b"\r":
                self.early.append(b)
            return b

    async def line(self, echo=True):
        chars = []
        while True:
            c = await self.char()
            if c == b"\r":
                self.out("\r\n")
                text = b"".join(chars).decode()
                self.lines.append(text)
                return text
            if c in (b"\n", b"\x00"):
                continue
            chars.append(c)
            if echo:
                self.w.write(c)

    async def ask(self, question, echo=True):
        """A question of a command: its answer is typed while the command waits for it."""
        self.out(question)
        self.busy = False
        answer = await self.line(echo=echo)
        self.busy = True
        return answer

    def out(self, text):
        self.w.write(text.encode())

    def prompt(self):
        suffix = {"user": ">", "priv": "#", "config": "(config)#", "if": "(config-if)#"}[self.mode]
        return self.hostname + suffix

    async def show_prompt(self):
        self.busy = False
        self.out(self.prompt())
        await self.w.drain()
        if self.syslog and self.mode != "user":
            await asyncio.sleep(0.05)  # A message of the device after the prompt, the prompt printed again
            self.out("\r\n*Nov 30 10:00:00.000: %LINK-3-UPDOWN: Interface Ethernet0/1, changed state to up\r\n")
            self.out(self.prompt())

    # ---------------------------------------------------------------- the device

    async def session(self, reader, writer):
        self.reader, self.w = reader, writer
        self.out("\xff\xfb\x01\xff\xfb\x03")  # WILL ECHO, WILL SUPPRESS-GO-AHEAD, as GNS3 does
        try:
            await self.boot()
            while True:
                text = await self.line(echo=True)
                self.busy = True
                await self.command(text.strip(), text)
                await self.show_prompt()
        except (EOFError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def boot(self):
        for _ in range(self.mute_until_enter):
            await self.line(echo=False)  # Still booting: the Enter is lost
        if self.silent_boot:
            await self.reader.read()  # No answer, until the slot gives up
        self.out("Copyright (c) 1986-2016 by Cisco Systems, Inc.\r\nCompiled Tue 22-Mar-16 > build #42\r\n")
        if self.dialog:
            self.out("\r\n         --- System Configuration Dialog ---\r\n\r\n")
            while True:
                self.out("Would you like to enter the initial configuration dialog? [yes/no]: ")
                if (await self.line()).strip() == "no":
                    break
                self.out("% Please answer 'yes' or 'no'.\r\n")
        if self.press_return:
            self.out("\r\n\r\nPress RETURN to get started!\r\n\r\n\r\n")
            await self.line()
        if self.login:
            self.out("\r\nUser Access Verification\r\n\r\nUsername: ")
            await self.line()
            self.out("Password: ")
            await self.line(echo=False)
            self.out("% Login invalid\r\n")
            raise EOFError
        await self.show_prompt()

    def remember(self, text):
        if self.history_on and text:
            self.history.append(text)

    async def command(self, cmd, raw):
        if not cmd:
            return
        if self.mode == "user":
            if cmd == "enable":
                if self.enable_password:
                    await self.ask("Password: ", echo=False)
                    self.out("% Bad secrets\r\n\r\n")
                    return
                self.mode = "priv"
            else:
                self.invalid(raw)
            return
        self.remember(cmd)
        if self.mode in ("config", "if"):
            await self.config(cmd, raw)
            return
        if cmd == "terminal length 0":
            self.length = 0
        elif cmd == "terminal no length":
            self.length = 24
        elif cmd in ("terminal width 512", "terminal no width", "terminal no history size"):
            pass
        elif cmd == "terminal history size 0":
            self.history = []
            self.history_on = False
        elif cmd == "disable":
            self.mode = "user"
        elif cmd in ("configure terminal", "conf t"):
            self.out("Enter configuration commands, one per line.  End with CNTL/Z.\r\n")
            self.mode = "config"
        elif cmd == "show running-config":
            for k, item in enumerate(["Building configuration...", "!", f"hostname {self.hostname}"] * 12):
                if (self.paging or self.length) and k and k % 23 == 0:
                    self.out(" --More-- ")
                    await self.w.drain()
                    await self.char()
                    self.out("\b" * 10 + " " * 10 + "\b" * 10)
                self.out(item + "\r\n")
        elif cmd == "write memory":
            await self.save()
        elif cmd == "copy running-config startup-config":
            await self.ask("Destination filename [startup-config]? ")
            await self.save()
        elif cmd == "clear counters":
            await self.ask("Clear \"show interface\" counters on all interfaces [confirm]", echo=False)
        elif cmd == "ask":
            self.running.append("answer " + (await self.ask("Proceed? (y/n) [n]: ")).strip())
        elif cmd == "sleepy":
            await asyncio.sleep(self.slow)
        elif cmd == "hang":
            await self.reader.read()  # No answer, until the slot gives up
        elif cmd == "ping 10.0.0.9":
            self.out("Type escape sequence to abort.\r\nSending 5, 100-byte ICMP Echos to 10.0.0.9, timeout is 2 seconds:\r\n")
            await asyncio.sleep(self.slow)
            self.out(".....\r\nSuccess rate is 0 percent (0/5)\r\n")
        elif cmd == "login":
            self.out("Password: ")
            await self.reader.read()  # No answer, until the slot gives up
        else:
            self.invalid(raw)

    async def config(self, cmd, raw):
        if cmd == "end":
            self.mode = "priv"
            self.out("\r\n*Nov 30 10:00:01.000: %SYS-5-CONFIG_I: Configured from console by console\r\n")
        elif cmd == "exit":
            self.mode = "config" if self.mode == "if" else "priv"
        elif cmd.startswith("interface "):
            self.mode = "if"
            self.running.append(cmd)
        elif cmd.startswith("hostname "):
            self.hostname = cmd.split()[1]
            self.running.append(cmd)
        elif cmd.startswith("ip domain-name ") or cmd.startswith("ip domain name "):
            self.domain = cmd.split()[-1]
            self.running.append(cmd)
        elif cmd.startswith("crypto key generate rsa"):
            if not self.domain:
                self.out("% Please define a domain-name first.\r\n")
                return
            if self.keys:
                self.out(f"% You already have RSA keys defined named {self.hostname}.{self.domain}.\r\n"
                         "% They will be replaced.\r\n\r\n")
                if (await self.ask("Do you really want to replace them? [yes/no]: ")).strip() != "yes":
                    return
            self.out(f"The name for the keys will be: {self.hostname}.{self.domain}\r\n\r\n"
                     "% The key modulus size is 2048 bits\r\n"
                     "% Generating 2048 bit RSA keys, keys will be non-exportable...\r\n")
            await self.w.drain()
            await asyncio.sleep(self.slow)
            self.out("[OK] (elapsed time was 1 seconds)\r\n")
            self.keys = True
            self.running.append("crypto key")
        elif cmd.startswith("ip address 10.0.0.300"):
            self.out("% Invalid input detected at '^' marker.\r\n")
        elif cmd.startswith("ip address 10.0.0.1 255.255.255.0") and "ip address 10.0.0.2 255.255.255.0" in self.running:
            self.out("% 10.0.0.0 overlaps with Ethernet0/0\r\n")
        elif cmd.startswith("router ospf"):
            self.out("% Incomplete command.\r\n\r\n" if cmd == "router ospf" else "")
            self.running.append(cmd)
        elif cmd.split()[0] in ("description", "ip", "no", "username", "line", "transport", "login", "network",
                                "switchport", "spanning-tree", "vlan", "name", "enable"):
            self.running.append(cmd)
        else:
            self.invalid(raw)

    async def save(self):
        if self.nvram_warning and self.saved is None:
            await self.ask("Warning: Attempting to overwrite an NVRAM configuration previously written\r\n"
                           "by a different version of the system image.\r\n"
                           "Overwrite the previous NVRAM configuration?[confirm]", echo=False)
        self.out("Building configuration...\r\n")
        await self.w.drain()
        await asyncio.sleep(self.slow / 2)
        self.out("[OK]\r\n")
        self.saved = list(self.running)

    def invalid(self, raw):
        self.out(" " * (len(self.prompt()) + len(raw) // 2) + "^\r\n% Invalid input detected at '^' marker.\r\n\r\n")


async def provision(ios, commands, node="R1"):
    server = await asyncio.start_server(ios.session, "127.0.0.1", 0)
    try:
        await run_commands(server.sockets[0].getsockname()[1], commands, PROMPT, node)
    finally:
        server.close()
        await server.wait_closed()


def run(ios, commands, node="R1"):
    asyncio.run(provision(ios, commands, node))


def failure(ios, commands, node="R1"):
    with pytest.raises(CliFailed) as exc:
        run(ios, commands, node)
    return exc.value


def cmd(text, timeout=5):
    return {"command": text, "timeout_seconds": timeout}


SSH = ("configure terminal\nhostname SW1\nip domain-name lab.local\n"
       "crypto key generate rsa general-keys modulus 2048\nusername admin secret Cisco123\nend")


def test_dialog_enable_commands_save_and_a_clean_terminal():
    ios = FakeIos(dialog=True, slow=0.5)
    run(ios, [cmd("configure terminal\ninterface Ethernet0/0\n description uplink\n\n ip address 10.0.0.2 255.255.255.0"),
              cmd(SSH)])
    typed = [line.strip() for line in ios.lines]
    assert typed[:2] == ["no", ""]  # The dialog, Press RETURN
    assert typed[typed.index("enable"):typed.index("enable") + 3] == ["enable", "terminal length 0", "terminal width 512"]
    # The commands as written (an empty line is not typed), then `end` from the open configuration, then saved
    start = typed.index("configure terminal")
    assert typed[start:start + 4] == ["configure terminal", "interface Ethernet0/0", "description uplink",
                                      "ip address 10.0.0.2 255.255.255.0"]
    assert typed[-8:] == ["end", "write memory", "", "terminal no length", "terminal no width",
                          "terminal history size 0", "terminal no history size", "disable"]
    assert ios.saved == ["interface Ethernet0/0", "description uplink", "ip address 10.0.0.2 255.255.255.0",
                         "hostname SW1", "ip domain-name lab.local", "crypto key", "username admin secret Cisco123"]
    # The student finds the console as IOS left it after boot: user EXEC, and no typed line in the history
    assert ios.mode == "user" and ios.length == 24
    assert not any("secret" in line or "description" in line for line in ios.history)
    assert ios.early == []  # Nothing was typed before the prompt of the line before


def test_a_rejected_line_names_its_command_line_and_the_ios_error():
    ios = FakeIos()
    error = failure(ios, [cmd("configure terminal\nip routing"),
                          cmd("configure terminal\ninterface Ethernet0/1\n ip address 10.0.0.300 255.255.255.0\nend")])
    assert error.code == "IOL_CLI_FAILED"
    assert str(error) == ("IOL console command 2 line 3 failed on node R1: "
                          "% Invalid input detected at '^' marker.")
    assert "ip address 10.0.0.300" in error.output["stdout"] and error.output["stderr"] == ""
    assert ios.saved is None and "end" not in [line.strip() for line in ios.lines[-1:]]  # Nothing saved after it


@pytest.mark.parametrize("text, message", [
    ("router ospf", "% Incomplete command."),
    ("crypto key generate rsa general-keys modulus 2048", "% Please define a domain-name first."),
    ("frobnicate", "% Invalid input detected at '^' marker."),
    ("interface Ethernet0/0\nip address 10.0.0.2 255.255.255.0\ninterface Ethernet0/1\nip address 10.0.0.1 255.255.255.0",
     "% 10.0.0.0 overlaps with Ethernet0/0"),
])
def test_ios_errors(text, message):
    error = failure(FakeIos(), [cmd("configure terminal\n" + text)])
    assert str(error).endswith(": " + message)


def test_questions_more_and_slow_commands():
    ios = FakeIos(paging=True, keys=True, slow=1.2)
    run(ios, [cmd("show running-config\ncopy running-config startup-config\nclear counters\nask\nping 10.0.0.9", 10),
              cmd("configure terminal\nip domain-name lab.local\ncrypto key generate rsa modulus 2048\nend")])
    typed = [line.strip() for line in ios.lines]
    assert "answer n" in ios.running  # (y/n): no
    # Replace the RSA keys? no: the step stays repeatable, the keys there are kept
    assert typed[typed.index("crypto key generate rsa modulus 2048") + 1] == "no" and "crypto key" not in ios.running
    assert ios.saved is not None


def test_a_slow_command_within_its_timeout_and_one_beyond_it():
    run(FakeIos(slow=1.5), [cmd("sleepy", 3)])
    error = failure(FakeIos(slow=5), [cmd("show running-config", 3), cmd("configure terminal\nip routing", 3),
                                        cmd("sleepy", 1)])
    assert error.code == "IOL_CLI_TIMEOUT"
    assert str(error).startswith("IOL console command 3 line 1 timed out on node R1 after 1 s")
    # The timeout is of the whole command, not of each of its lines
    error = failure(FakeIos(slow=0.6), [cmd("sleepy\nsleepy\nsleepy", 1)])
    assert str(error).startswith("IOL console command 1 line 2 timed out")


def test_syslog_messages_and_reprinted_prompts_do_not_run_ahead():
    ios = FakeIos(syslog=True)
    run(ios, [cmd("configure terminal\ninterface Ethernet0/0\n no shutdown\nexit\nhostname SW9\nip routing\nend")])
    assert ios.early == []
    assert ios.saved == ["interface Ethernet0/0", "no shutdown", "hostname SW9", "ip routing"]
    assert ios.hostname == "SW9" and ios.mode == "user"


def test_a_console_that_asks_for_a_password():
    error = failure(FakeIos(enable_password=True), [cmd("show running-config")])
    assert error.code == "IOL_CLI_FAILED"
    assert str(error) == "IOL console failed on node R1 before the first command: enable asks for a password"
    error = failure(FakeIos(login=True), [cmd("show running-config")])
    assert str(error) == "IOL console failed on node R1 before the first command: the console asks for a login (Username:)"
    error = failure(FakeIos(), [cmd("show running-config\nlogin")])
    assert str(error) == "IOL console command 1 line 2 failed on node R1: IOS asks for a password (Password:)"


def test_a_booting_console_gets_more_enters_and_a_dead_one_times_out(monkeypatch):
    ios = FakeIos(mute_until_enter=2, press_return=False)
    run(ios, [cmd("show running-config")])
    assert ios.saved is not None
    monkeypatch.setattr(cli, "boot_timeout", lambda: 1)
    error = failure(FakeIos(silent_boot=True), [cmd("show running-config")])
    assert error.code == "IOL_CLI_TIMEOUT" and str(error).startswith("IOL console showed no prompt on node R1 in 1 s")


def test_already_privileged_and_an_open_configuration_mode():
    ios = FakeIos(press_return=False)
    ios.mode = "config"
    run(ios, [cmd("configure terminal\nip routing")])
    typed = [line.strip() for line in ios.lines]
    assert typed[:2] == ["end", "terminal length 0"]  # The prompt was on the screen: no Enter needed and "enable" not in typed and "disable" not in typed
    assert ios.mode == "priv"  # As it was: the slot did not type `enable`


def test_the_error_text_is_short_and_the_output_is_the_end_of_the_console():
    ios = FakeIos()
    error = failure(ios, [cmd("configure terminal\n" + "description x\n" * 300 + "bogus " + "y" * 200)], node="N" * 80)
    assert len(str(error)) <= 200 and "N" * 65 not in str(error)
    assert len(error.output["stdout"]) == cli.OUTPUT_LIMIT and "bogus" in error.output["stdout"]


def test_errors_and_syslog_lines():
    assert cli.ios_error("R1(config)#x\r\n% Invalid input detected at '^' marker.\r\n") == \
        "% Invalid input detected at '^' marker."
    assert cli.ios_error("%LINK-3-UPDOWN: Interface Ethernet0/1, changed state to up\r\n") is None
    assert cli.ios_error("%Error opening tftp://x (Timed out)\r\n") == "%Error opening tftp://x (Timed out)"
    assert cli.ios_error("% The key modulus size is 2048 bits\r\n% Generating 2048 bit RSA keys\r\n") is None
    assert cli.ios_error("% Warning: this is a warning\r\n") is None


def test_an_iol_command_may_have_lines_of_printable_ascii():
    from pydantic import ValidationError

    from api.models import NodeSpec

    def node(command):
        return {"name": "R1", "kind": "iou", "image": "i86bi.bin",
                "provisioning": [{"command": command, "timeout_seconds": 60}]}

    spec = NodeSpec.model_validate(node("configure terminal\nhostname R1\nend"))
    assert spec.provisioning[0].command.count("\n") == 2
    for bad in ("conf t\r\nend", "description café", "a\tb"):
        with pytest.raises(ValidationError):
            NodeSpec.model_validate(node(bad))
