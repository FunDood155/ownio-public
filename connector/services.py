"""Explicit same-user native Connector management; never invoked on import."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from dataclasses import asdict, dataclass

from gateway.state import atomic, lock, private, read_private
from .management import canonical, require, Denied, decode
from .config import load, approved_models

UNIT = "ownio-connector.service"
NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def safe_arg(value):
    require(
        isinstance(value, str)
        and 0 < len(value) <= 4096
        and all(32 <= ord(c) != 127 for c in value)
    )
    return value


def systemd_arg(value, *, exec_arg=True):
    # Quoting and specifier/variable escaping are distinct in systemd.
    escaped = (
        safe_arg(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    )
    return '"' + (escaped.replace("$", "$$") if exec_arg else escaped) + '"'


def systemd_path(value):
    # WorkingDirectory is a literal path directive, unlike ExecStart's argv
    # syntax. Quoting makes the path non-absolute on systemd. Spaces inside
    # the value are supported; reject ambiguous trailing whitespace/backslash.
    require(value == value.strip() and "\\" not in value and value.startswith("/"))
    return safe_arg(value).replace("%", "%%")


@dataclass(frozen=True)
class Spec:
    python: str
    cwd: str
    root: str
    identity: str
    platform: str

    def __post_init__(self):
        require(self.platform in ("ubuntu", "windows"))
        for value in (self.python, self.cwd, self.root, self.identity):
            safe_arg(value)
        path_cls = (
            __import__("pathlib").PureWindowsPath
            if self.platform == "windows"
            else Path
        )
        require(
            all(path_cls(p).is_absolute() for p in (self.python, self.cwd, self.root))
        )

    @property
    def args(self):
        return [self.python, "-m", "connector", "service-run"]

    def unit(self):
        require(self.platform == "ubuntu")
        return (
            "[Unit]\nDescription=Ownio Connector (same user)\n"
            "[Service]\nType=simple\n"
            f"WorkingDirectory={systemd_path(self.cwd)}\n"
            f"ExecStart={' '.join(systemd_arg(a) for a in self.args)}\n"
            "Restart=no\nKillMode=process\nTimeoutStopSec=300\n"
            "UMask=0077\nNoNewPrivileges=true\n"
            "[Install]\nWantedBy=default.target\n"
        )

    def xml(self, enabled=False):
        require(self.platform == "windows")
        root = ET.Element("Task", xmlns=NS, version="1.2")
        triggers = ET.SubElement(root, "Triggers")
        logon = ET.SubElement(triggers, "LogonTrigger")
        ET.SubElement(logon, "Enabled").text = str(enabled).lower()
        ET.SubElement(logon, "UserId").text = self.identity
        principal = ET.SubElement(
            ET.SubElement(root, "Principals"), "Principal", id="Owner"
        )
        ET.SubElement(principal, "UserId").text = self.identity
        ET.SubElement(principal, "LogonType").text = "InteractiveToken"
        ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"
        settings = ET.SubElement(root, "Settings")
        for k, v in {
            "MultipleInstancesPolicy": "IgnoreNew",
            "DisallowStartIfOnBatteries": "false",
            "StopIfGoingOnBatteries": "false",
            "AllowHardTerminate": "false",
            "StartWhenAvailable": "false",
            "AllowStartOnDemand": "true",
            "Enabled": "true",
            "ExecutionTimeLimit": "PT0S",
        }.items():
            ET.SubElement(settings, k).text = v
        action = ET.SubElement(ET.SubElement(root, "Actions", Context="Owner"), "Exec")
        ET.SubElement(action, "Command").text = self.python
        ET.SubElement(action, "Arguments").text = subprocess.list2cmdline(self.args[1:])
        ET.SubElement(action, "WorkingDirectory").text = self.cwd
        return ET.tostring(root, encoding="utf-16", xml_declaration=True)


def current_spec(root):
    require(Path(root) == Path.home() / ".ownio-connector", "invalid_target")
    python = Path(sys.executable).absolute()
    cwd = Path(__file__).resolve().parents[1]
    require(python.is_file() and (cwd / "connector" / "__main__.py").is_file())
    if os.name == "nt":
        python = python.with_name("pythonw.exe")
        require(python.is_file(), "not_ready")
        from gateway.windows_state import user_sid
        import win32security

        identity = win32security.ConvertSidToStringSid(user_sid())
        platform = "windows"
    elif sys.platform.startswith("linux"):
        identity, platform = str(os.getuid()), "ubuntu"
    else:
        raise Denied("policy_denied")
    return Spec(str(python), str(cwd), str(root), identity, platform)


class Runner:
    def __call__(self, args, *, missing=False):
        try:
            result = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                shell=False,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise Denied("not_ready") from None
        if result.returncode:
            if missing:
                return None
            raise Denied("runtime_error")
        require(len(result.stdout) <= 65536, "verification_failed")
        return result.stdout


class LinuxService:
    def __init__(self, spec, path, runner=None):
        self.spec, self.path, self.run = spec, path, runner or Runner()
        self.systemctl = "/usr/bin/systemctl"

    def ctl(self, *args):
        return self.run([self.systemctl, "--user", *args])

    def verify(self):
        require(self.path.parent.resolve() == self.path.parent, "fenced")
        private(self.path)
        require(self.path.read_bytes() == self.spec.unit().encode(), "fenced")
        require(
            self.ctl("show", "--property=FragmentPath", "--value", UNIT)
            .decode()
            .strip()
            == str(self.path),
            "fenced",
        )

    def enabled(self):
        self.verify()
        state = (
            self.ctl("show", "--property=UnitFileState", "--value", UNIT)
            .decode()
            .strip()
        )
        require(state in ("enabled", "disabled"), "verification_failed")
        return state == "enabled"

    def install(self):
        require(self.path.parent.resolve() == self.path.parent, "fenced")
        # Detect manager dependency before changing any files.
        self.ctl("show", "--property=Version", "--value")
        if os.path.lexists(self.path):
            self.verify()
            return
        require(
            not self.ctl("show", "--property=FragmentPath", "--value", UNIT).strip(),
            "fenced",
        )
        # Paths are fixed under the owning account. Do not follow symlinks.
        for parent in reversed(self.path.parents):
            if parent == Path.home() or Path.home() in parent.parents:
                if not os.path.lexists(parent):
                    parent.mkdir(mode=0o700)
                require(
                    parent.is_dir()
                    and not parent.is_symlink()
                    and parent.stat().st_uid == os.getuid(),
                    "fenced",
                )
        fd = os.open(
            self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(self.spec.unit().encode())
                stream.flush()
                os.fsync(stream.fileno())
            self.ctl("daemon-reload")
            self.verify()
        except BaseException:
            self.path.unlink(missing_ok=True)
            try:
                self.ctl("daemon-reload")
            except Exception:
                pass
            raise

    def enable(self, enabled):
        self.verify()
        self.ctl("enable" if enabled else "disable", UNIT)
        require(self.enabled() == enabled, "verification_failed")

    def start(self):
        self.verify()
        self.ctl("start", UNIT)

    def uninstall(self):
        if not os.path.lexists(self.path):
            return
        self.verify()
        self.ctl("disable", UNIT)
        self.path.unlink()
        self.ctl("daemon-reload")


class WindowsService:
    """Same-account interactive-token scheduled task, starts at logon (not boot)."""

    def __init__(self, spec, root, runner=None, executable=None):
        self.spec, self.root, self.run = spec, root, runner or Runner()
        self.executable = executable or str(
            Path(os.environ["SYSTEMROOT"]) / "System32" / "schtasks.exe"
        )
        self.name = "OwnioConnector-" + spec.identity

    def cmd(self, *args, missing=False):
        return self.run([self.executable, *args], missing=missing)

    def query(self, *, missing=False):
        raw = self.cmd("/Query", "/TN", self.name, "/XML", missing=missing)
        if raw is None:
            return None
        try:
            return ET.fromstring(raw)
        except ET.ParseError:
            raise Denied("verification_failed") from None

    def verify(self, root=None):
        root = self.query() if root is None else root
        ns = {"t": NS}
        actions = root.findall("t:Actions/*", ns)
        principal = root.findall("t:Principals/t:Principal", ns)
        triggers = root.findall("t:Triggers/*", ns)
        require(len(actions) == len(principal) == len(triggers) == 1, "fenced")
        a, p, t = actions[0], principal[0], triggers[0]

        def get(node, field):
            return node.findtext("t:" + field, namespaces=ns)

        require(
            a.tag == "{" + NS + "}Exec"
            and t.tag == "{" + NS + "}LogonTrigger"
            and get(a, "Command") == self.spec.python
            and get(a, "WorkingDirectory") == self.spec.cwd
            and get(a, "Arguments") == subprocess.list2cmdline(self.spec.args[1:])
            and get(p, "UserId") == get(t, "UserId") == self.spec.identity
            and get(p, "LogonType") == "InteractiveToken"
            and get(p, "RunLevel") == "LeastPrivilege",
            "fenced",
        )
        require(
            root.findtext("t:Settings/t:MultipleInstancesPolicy", namespaces=ns)
            == "IgnoreNew"
            and root.find("t:Settings/t:RestartOnFailure", namespaces=ns) is None
            and root.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=ns)
            == "PT0S"
            and root.findtext("t:Settings/t:AllowHardTerminate", namespaces=ns)
            == "false",
            "fenced",
        )
        require(get(t, "Enabled") in ("true", "false"), "fenced")
        return get(t, "Enabled") == "true"

    def enabled(self):
        return self.verify()

    def register(self, enabled, exists):
        path = self.root / "service-task.xml"
        atomic(path, self.spec.xml(enabled))
        try:
            args = ["/Create", "/TN", self.name, "/XML", str(path)]
            if exists:
                args.append("/F")
            self.cmd(*args)
            require(self.verify() == enabled, "verification_failed")
        finally:
            path.unlink(missing_ok=True)

    def install(self):
        existing = self.query(missing=True)
        if existing is not None:
            self.verify(existing)
            return
        self.register(False, False)

    def enable(self, enabled):
        self.verify()
        self.register(enabled, True)

    def start(self):
        self.verify()
        self.cmd("/Run", "/TN", self.name)

    def uninstall(self):
        existing = self.query(missing=True)
        if existing is None:
            return
        self.verify(existing)
        self.cmd("/Delete", "/TN", self.name, "/F")


class Services:
    def __init__(
        self, state, spec=None, manager=None, *, sleeper=time.sleep, clock=time.time
    ):
        self.state, self.spec = state, spec or current_spec(state.root)
        self.path = state.root / "service-spec.json"
        self.ticket = state.root / "service-ticket.json"
        self.sleep, self.clock = sleeper, clock
        self.manager = manager or (
            LinuxService(self.spec, Path.home() / ".config/systemd/user" / UNIT)
            if self.spec.platform == "ubuntu"
            else WindowsService(self.spec, state.root)
        )

    def read(self):
        d = decode(read_private(self.path, 16384))
        require(Spec(**d) == self.spec, "fenced")
        return d

    def running(self):
        try:
            with lock(self.state.root, "instance"):
                return False
        except BlockingIOError:
            return True

    def install(self):
        load(self.state.root)  # exact same-account enrollment must be readable
        approved_models(self.state.root)
        from .policy import hardware

        hardware(self.state.root)
        require(not self.running(), "busy")
        if os.path.lexists(self.path):
            self.read()
        else:
            atomic(self.path, canonical(asdict(self.spec)))
        # Preserve safe configuration for retry if native installation fails.
        self.manager.install()

    def enable(self, enabled):
        self.read()
        if not enabled:
            self.state.change(startup=False)
            self.manager.enable(False)
        else:
            self.manager.enable(True)
            self.state.change(startup=True, service_stop=False)

    def start(self):
        self.read()
        load(self.state.root)
        approved_models(self.state.root)
        from .policy import hardware

        hardware(self.state.root)
        if self.running():
            # A foreground instance is not proof that native service is active.
            raise Denied("busy")
        atomic(self.ticket, canonical({"expires": self.clock() + 60}))
        self.state.change(service_stop=False)
        try:
            self.manager.start()
        except BaseException:
            self.state.change(service_stop=True)
            self.ticket.unlink(missing_ok=True)
            raise

    def enter(self):
        self.read()
        load(self.state.root)
        approved_models(self.state.root)
        from .policy import hardware

        hardware(self.state.root)
        p = self.state.read()
        require(not p["service_stop"], "policy_denied")
        if not p["startup"]:
            t = decode(read_private(self.ticket, 1024))
            require(
                set(t) == {"expires"}
                and self.clock() < t["expires"] <= self.clock() + 60,
                "policy_denied",
            )
        if os.path.lexists(self.ticket):
            private(self.ticket)
            self.ticket.unlink()

    def stop(self):
        self.read()
        self.state.change(service_stop=True)
        for _ in range(300):
            if not self.running():
                return
            self.sleep(0.2)
        raise Denied("busy")  # never force kill

    def status(self):
        self.read()
        self.manager.verify()
        p = self.state.read()
        return {
            "native_autostart_enabled": self.manager.enabled(),
            "instance_lease_held": self.running(),
            "startup_consent": p["startup"],
            "stop_requested": p["service_stop"],
            "platform": self.spec.platform,
        }

    def uninstall(self):
        if not os.path.lexists(self.path):
            return
        self.read()
        self.state.change(startup=False, service_stop=True)
        self.stop()
        self.manager.uninstall()
        self.path.unlink()
        if os.path.lexists(self.ticket):
            private(self.ticket)
            self.ticket.unlink()
