"""Worker files: one TOML file per worker in /srv/city/workers.

Every file must declare its cost class. A missing or unknown class is treated
as paid, and a paid worker stays locked unless all three locks are open:
allow_paid_workers = true in settings with the typed PAID confirmation, then
i_accept_charges = true and a monthly_cap_eur in the worker's own file. The
dispatcher also stops a paid worker once its tracked spend reaches the cap.

The website writes these files (render_worker_file, set_enabled,
save_worker_file); anyone can also edit them by hand. Either way the
dispatcher reloads them within seconds.
"""

from __future__ import annotations

import os
import re
import secrets
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

COST_CLASSES = ("free", "included", "paid")
CAPABILITIES = ("code", "research", "long_context", "hard", "cheap", "drill")
ADAPTERS = ("claude", "codex", "antigravity", "copilot", "aider", "command", "drill", "kiro", "grok")
NETWORKS = ("models", "egress", "none")
CODEX_SANDBOXES = ("container", "codex")
# The adapters that sign in reach their provider: they need network = "egress".
SERVERS = {"codex": "the ChatGPT", "claude": "Anthropic's", "grok": "xAI's", "kiro": "Kiro's", "copilot": "GitHub's",
           "antigravity": "Google's"}
# After a quota error: the time in the error, else a daily reset (reset_time, UTC) or a monthly one (the 1st), else back-off.
RESETS = ("from_error", "daily", "monthly", "backoff")
RESET_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}(:[A-Za-z0-9._-]{1,128})?$")
MAX_FILE_BYTES = 64 * 1024
WORKER_REBUILD_KEY = "worker_image_rebuilds"


def image_repo_name(image: str) -> str:
    """Image name without its tag, matching the security catalog's CityImage.name."""
    return image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image


@dataclass(frozen=True)
class AdapterSpec:
    image: str
    network: str          # default network of its job containers
    login: bool           # needs a login, kept in the worker's own Docker volume
    needs_model: bool     # the file must name a model
    about: str


# Adapters with a worker image. claude and command arrive in later phases.
ADAPTER_SPECS = {
    "aider": AdapterSpec("city-worker-aider:latest", "models", False, True,
                         "Aider with a model name and an endpoint: the local model, or a free API tier"),
    "codex": AdapterSpec("city-worker-codex:latest", "egress", True, False,
                         "Codex CLI, signed in with a free ChatGPT account (never an API key)"),
    "antigravity": AdapterSpec("city-worker-antigravity:latest", "egress", True, False,
                               "Google Antigravity CLI, signed in with a free Google account (never an API key)"),
    "claude": AdapterSpec("city-worker-claude:latest", "egress", True, False,
                          "Claude Code on your own Claude subscription (never an API key); for audit days"),
    "grok": AdapterSpec("city-worker-grok:latest", "egress", True, False,
                        "Grok CLI (Grok Build by xAI), signed in with a free Grok account (never an API key)"),
    "kiro": AdapterSpec("city-worker-kiro:latest", "egress", True, False,
                        "Kiro CLI (Amazon), signed in with a free AWS Builder ID (never an API key)"),
    "copilot": AdapterSpec("city-worker-copilot:latest", "egress", True, False,
                           "GitHub Copilot CLI, signed in with a GitHub account on Copilot Free (never a token)"),
    # The tester's crash drills: no model, a few committed steps, a fault on request.
    # On `egress` (always present) so a drill can cut a running job's network.
    "drill": AdapterSpec("city-worker-aider:latest", "egress", False, False,
                         "Crash drills only: no model; commits a few steps (the tester's drill-a and drill-b)"),
}
BUILT_ADAPTERS = tuple(ADAPTER_SPECS)
DEFAULT_IMAGES = {
    "claude": "city-worker-claude:latest",
    **{name: spec.image for name, spec in ADAPTER_SPECS.items()},
}


@dataclass
class WorkerFile:
    slug: str
    path: str
    mtime: float = 0.0
    name: str = ""
    adapter: str = ""
    image: str = ""
    capabilities: list[str] = field(default_factory=list)
    rank: int = 50
    save_for: list[str] = field(default_factory=list)
    only_during: str = ""            # "audit": claims jobs only while an audit day's window is open
    max_running: int = 1
    enabled: bool = False
    cost_class: str = "paid"
    cost_note: str = ""
    i_accept_charges: bool = False
    monthly_cap_eur: float | None = None
    equivalent_usd_per_million_tokens: float | None = None
    model: dict = field(default_factory=dict)
    network: str = "models"
    limits: dict = field(default_factory=dict)
    quota: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def login(self) -> bool:
        spec = ADAPTER_SPECS.get(self.adapter)
        return bool(spec and spec.login)

    @property
    def effective_max_running(self) -> int:
        """A paid worker runs one job at a time, so its spend is checked before each one."""
        return min(self.max_running, 1) if self.cost_class == "paid" else self.max_running

    @property
    def config(self) -> dict:
        """What the dispatcher needs to start a container, stored as jsonb."""
        return {
            "model": self.model,
            "network": self.network,
            "limits": self.limits,
            "quota": self.quota,
            "options": self.options,
            "login": self.login,
            "cost": {"class": self.cost_class, "note": self.cost_note,
                     "i_accept_charges": self.i_accept_charges, "monthly_cap_eur": self.monthly_cap_eur},
            "enabled": self.enabled,
            "rank": self.rank,
            "save_for": self.save_for,
            "only_during": self.only_during,
            "errors": self.errors,
        }


def load_worker_text(slug: str, text: str, path: str = "") -> WorkerFile:
    """Parse and check a worker file's text. Never raises: problems go to .errors."""
    wf = WorkerFile(slug=slug, path=path)
    if not SLUG_RE.match(slug):
        wf.errors.append("file name: use 1 to 40 lowercase letters, digits or '-', then .toml")
    if len(text.encode("utf-8", "replace")) > MAX_FILE_BYTES:
        wf.errors.append("file is larger than 64 KiB: treated as paid")
        return wf
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        wf.errors.append(f"invalid TOML: {exc}")
        return wf
    _fill(wf, data)
    return wf


def load_worker_file(path: Path) -> WorkerFile:
    wf = WorkerFile(slug=path.stem, path=str(path))
    try:
        st = path.stat()
        if st.st_size > MAX_FILE_BYTES:
            wf.mtime = st.st_mtime
            wf.errors.append("file is larger than 64 KiB: treated as paid")
            return wf
        text = path.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        wf.errors.append(f"cannot read the file: {exc}")
        return wf
    wf = load_worker_text(path.stem, text, str(path))
    wf.mtime = st.st_mtime
    return wf


def _whole(value, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _table(wf: WorkerFile, data: dict, key: str) -> dict:
    value = data.get(key, {})
    if isinstance(value, dict):
        return value
    wf.errors.append(f"[{key}] must be a table")
    return {}


def _fill(wf: WorkerFile, data: dict) -> None:
    """Section by section. The cost comes first: whatever else is wrong, an unclear cost means paid."""
    for read in (_read_cost, _read_adapter, _read_capabilities, _read_claims, _read_model, _read_network,
                 _read_limits, _read_quota, _read_options):
        read(wf, data)


def _read_cost(wf: WorkerFile, data: dict) -> None:
    err = wf.errors.append
    cost = data.get("cost")
    if not isinstance(cost, dict):
        err("missing [cost] block: treated as paid")
        cost = {}
    cls = cost.get("class")
    if cls in COST_CLASSES:
        wf.cost_class = cls
    else:
        wf.cost_class = "paid"
        err("missing cost class: treated as paid" if cls is None else f"unknown cost class {cls!r}: treated as paid")
    wf.cost_note = str(cost.get("note", ""))[:200]
    wf.i_accept_charges = cost.get("i_accept_charges") is True
    cap = cost.get("monthly_cap_eur")
    if _number(cap) and 0 < cap <= 10_000:
        wf.monthly_cap_eur = float(cap)
    equiv = cost.get("equivalent_usd_per_million_tokens")
    if _number(equiv) and equiv >= 0:
        wf.equivalent_usd_per_million_tokens = float(equiv)
    elif equiv is not None:
        err("equivalent_usd_per_million_tokens must be a number >= 0")


def _read_adapter(wf: WorkerFile, data: dict) -> None:
    err = wf.errors.append
    wf.name = str(data.get("name") or wf.slug)[:80]
    adapter = data.get("adapter")
    if adapter not in ADAPTERS:
        err(f"adapter must be one of {', '.join(ADAPTERS)}")
        adapter = ""
    elif adapter not in BUILT_ADAPTERS:
        err(f"the {adapter} adapter is not built yet")
    wf.adapter = adapter
    image = data.get("image") or DEFAULT_IMAGES.get(wf.adapter, "")
    if not image:
        err("this adapter needs an image")
    elif not isinstance(image, str) or not IMAGE_RE.match(image):
        err("invalid image name")
        image = ""
    wf.image = image


def _read_capabilities(wf: WorkerFile, data: dict) -> None:
    err = wf.errors.append
    caps = data.get("capabilities", [])
    if not isinstance(caps, list) or not caps or any(c not in CAPABILITIES for c in caps):
        err(f"capabilities: a list taken from {', '.join(CAPABILITIES)}")
        caps = [c for c in caps if c in CAPABILITIES] if isinstance(caps, list) else []
    wf.capabilities = list(dict.fromkeys(caps))
    # Drill jobs are for drill workers only, and drill workers take nothing else.
    if wf.adapter == "drill" and wf.capabilities != ["drill"]:
        err('the drill adapter takes only capabilities = ["drill"]')
        wf.capabilities = ["drill"]
    elif wf.adapter != "drill" and "drill" in wf.capabilities:
        err("the drill capability is for the drill adapter only")
        wf.capabilities = [c for c in wf.capabilities if c != "drill"]
    if wf.adapter == "drill" and wf.cost_class != "free":
        err("a drill worker costs nothing: [cost] class must be free")


def _read_claims(wf: WorkerFile, data: dict) -> None:
    """Which jobs it takes before or after the others, and how many at once."""
    err = wf.errors.append
    rank = data.get("rank", 50)
    if _whole(rank, 1, 100):
        wf.rank = rank
    else:
        err("rank must be a whole number from 1 to 100")
    save_for = data.get("save_for", [])
    if not isinstance(save_for, list) or any(not isinstance(c, str) or c not in wf.capabilities for c in save_for):
        err("save_for must be a list of capabilities in capabilities")
        save_for = [c for c in save_for if isinstance(c, str) and c in wf.capabilities] if isinstance(save_for, list) else []
    wf.save_for = list(dict.fromkeys(save_for))
    wf.only_during = data.get("only_during", "")
    if wf.only_during not in ("", "audit"):
        err('only_during must be "audit" or absent')
        wf.only_during = "audit"
    wf.max_running = data.get("max_running", 1)
    if not _whole(wf.max_running, 0, 8):
        err("max_running must be a whole number from 0 to 8")
        wf.max_running = 0
    wf.enabled = data.get("enabled") is True


def _read_model(wf: WorkerFile, data: dict) -> None:
    model = _table(wf, data, "model")
    wf.model = {k: str(v)[:200] for k, v in model.items() if k in ("name", "endpoint", "edit_format")}
    spec = ADAPTER_SPECS.get(wf.adapter)
    if spec and spec.needs_model and not wf.model.get("name"):
        wf.errors.append(f"the {wf.adapter} adapter needs [model] name, for example ollama_chat/qwen2.5-coder:3b")


def _read_network(wf: WorkerFile, data: dict) -> None:
    err = wf.errors.append
    spec = ADAPTER_SPECS.get(wf.adapter)
    wf.network = data.get("network", spec.network if spec else "egress")
    if wf.network not in NETWORKS:
        err(f"network must be one of {', '.join(NETWORKS)}")
        wf.network = "none"
    if wf.adapter in SERVERS and wf.network != "egress":
        err(f"the {wf.adapter} adapter needs network = \"egress\": it reaches {SERVERS[wf.adapter]} servers")
    if wf.adapter == "claude" and wf.cost_class == "paid":
        err("the claude adapter runs on the admin's subscription: cost class included, never paid")


def _read_limits(wf: WorkerFile, data: dict) -> None:
    err = wf.errors.append
    limits = _table(wf, data, "limits")
    minutes = limits.get("job_minutes", 60)
    if not _whole(minutes, 1, 24 * 60):
        err("job_minutes must be a whole number of minutes, at most 1440")
        minutes = 60
    reset = limits.get("reset", "backoff")
    if reset not in RESETS:
        err(f"[limits] reset must be one of {', '.join(RESETS)}")
        reset = "backoff"
    wf.limits = {"reset": reset, "job_minutes": minutes}
    reset_time = limits.get("reset_time")
    if isinstance(reset_time, str) and RESET_TIME_RE.match(reset_time):
        wf.limits["reset_time"] = reset_time
    elif reset_time is not None:
        err('[limits] reset_time must be "HH:MM" in UTC, for example "07:00"')


def _read_quota(wf: WorkerFile, data: dict) -> None:
    quota = data.get("quota", {})
    quota = {"window_hours": 24, **(quota if isinstance(quota, dict) else {})}
    wf.quota = {key: quota[key] for key in ("tokens", "window_hours")
                if isinstance(quota.get(key), int) and not isinstance(quota[key], bool) and quota[key] > 0}


def _read_options(wf: WorkerFile, data: dict) -> None:
    if wf.adapter != "codex":
        return
    sandbox = _table(wf, data, "codex").get("sandbox", "container")
    if sandbox not in CODEX_SANDBOXES:
        wf.errors.append(f"[codex] sandbox must be one of {', '.join(CODEX_SANDBOXES)}")
        sandbox = "codex"
    wf.options = {"sandbox": sandbox}


# ---------- the locks ----------

def paid_unlocked(wf: WorkerFile, allow_paid_workers: bool, paid_confirmed: bool) -> bool:
    """All three locks open: the setting with its typed confirmation, the file's own
    i_accept_charges, and a monthly cap."""
    return (allow_paid_workers is True and paid_confirmed is True
            and wf.i_accept_charges and wf.monthly_cap_eur is not None)


def file_status(wf: WorkerFile, allow_paid_workers: bool, paid_confirmed: bool = False) -> tuple[str, str | None]:
    """The status a worker gets from its file alone: error, locked, disabled or idle."""
    if wf.cost_class == "paid" and not paid_unlocked(wf, allow_paid_workers, paid_confirmed):
        return "locked", paid_lock_reason(wf, allow_paid_workers, paid_confirmed)
    if wf.errors:
        return "error", "; ".join(wf.errors)
    if not wf.enabled:
        return "disabled", None
    return "idle", None


def paid_lock_reason(wf: WorkerFile, allow_paid_workers: bool, paid_confirmed: bool) -> str:
    closed = []
    if not allow_paid_workers:
        closed.append("allow_paid_workers is false in settings.toml")
    elif not paid_confirmed:
        closed.append("PAID not typed on the Settings page")
    if not wf.i_accept_charges:
        closed.append("no i_accept_charges = true in its file")
    if wf.monthly_cap_eur is None:
        closed.append("no monthly_cap_eur in its file")
    if wf.errors:
        closed.append("; ".join(wf.errors))
    return "Paid worker, locked: " + "; ".join(closed)


def cap_status(monthly_cap_eur: float | None, spent_eur: float) -> tuple[bool, str | None]:
    """(may run, reason) for a paid worker given this month's tracked spend."""
    if monthly_cap_eur is None:
        return False, "Paid worker, locked: no monthly_cap_eur in its file"
    if spent_eur >= monthly_cap_eur:
        return False, f"Paid worker, locked: monthly cap reached ({spent_eur:.2f} of {monthly_cap_eur:.2f} EUR)"
    return True, None


def scan(directory: str | Path) -> list[WorkerFile]:
    d = Path(directory)
    if not d.is_dir():
        return []
    return [load_worker_file(p) for p in sorted(d.glob("*.toml"))
            if not p.name.startswith(".") and p.is_file() and not p.is_symlink()]


# ---------- writing files (the website) ----------

def toml_str(value: str) -> str:
    """A TOML basic string. Control characters and DEL are escaped, as TOML requires."""
    out = ['"']
    for ch in value:
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def render_worker_file(v: dict) -> str:
    """The text of a worker file from the Add worker form's values (already trimmed).
    The result is checked again with load_worker_text before it is saved."""
    caps = ", ".join(toml_str(c) for c in v.get("capabilities", []))
    lines = [
        "# Written by the Add worker form. Edit it here or on the Workers page;",
        "# the dispatcher reloads it within seconds.",
        f"name         = {toml_str(v.get('name', ''))}",
        f"adapter      = {toml_str(v.get('adapter', ''))}",
        f"capabilities = [{caps}]",
        f"rank         = {int(v.get('rank', 50))}",
        f"save_for     = [{', '.join(toml_str(c) for c in v.get('save_for', []))}]",
        f"max_running  = {int(v.get('max_running', 1))}",
        f"enabled      = {'true' if v.get('enabled') else 'false'}",
    ]
    if v.get("only_during"):
        lines.append(f"only_during  = {toml_str(v['only_during'])}                  # it works only on audit days")
    if v.get("network"):
        lines.append(f"network      = {toml_str(v['network'])}")
    lines += ["", "[cost]", f"class = {toml_str(v.get('cost_class', ''))}                     # free | included | paid"]
    if v.get("cost_note"):
        lines.append(f"note  = {toml_str(v['cost_note'])}")
    if v.get("cost_class") == "paid":
        lines.append(f"i_accept_charges = {'true' if v.get('i_accept_charges') else 'false'}")
        if v.get("monthly_cap_eur") is not None:
            lines.append(f"monthly_cap_eur  = {float(v['monthly_cap_eur']):g}")
    model = {k: v.get(f"model_{k}", "") for k in ("name", "endpoint", "edit_format")}
    if any(model.values()):
        lines += ["", "[model]"]
        lines += [f"{k:<11} = {toml_str(val)}" for k, val in model.items() if val]
    lines += ["", "[limits]", f"reset       = {toml_str(v.get('reset') or 'backoff')}", f"job_minutes = {int(v.get('job_minutes', 60))}"]
    if v.get("adapter") == "codex":
        lines += ["", "[codex]", f"sandbox = {toml_str(v.get('codex_sandbox') or 'container')}"
                  "   # container: the job container is the sandbox | codex: Codex's own sandbox"]
    return "\n".join(lines) + "\n"


_TABLE_RE = re.compile(r"^\s*\[", re.M)
_ENABLED_RE = re.compile(r"^(\s*enabled\s*=\s*)(true|false)(.*)$", re.M)


def set_enabled(text: str, enabled: bool) -> str:
    """Flip the top-level enabled key, keeping comments and everything else.
    Raises ValueError if the result does not say what was asked."""
    value = "true" if enabled else "false"
    first_table = _TABLE_RE.search(text)
    head_end = first_table.start() if first_table else len(text)
    head, rest = text[:head_end], text[head_end:]
    if _ENABLED_RE.search(head):
        head = _ENABLED_RE.sub(lambda m: m.group(1) + value + m.group(3), head, count=1)
    else:
        if head and not head.endswith("\n"):
            head += "\n"
        head += f"enabled      = {value}\n"
        if rest:
            head += "\n"
    new = head + rest
    try:
        data = tomllib.loads(new)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"the file would not be valid TOML: {exc}") from None
    if data.get("enabled") is not enabled:
        raise ValueError("could not change the enabled line: edit the file by hand")
    return new


def set_capabilities(text: str, capabilities: list[str]) -> str:
    """Replace only the top-level capability array, keeping other file text and comments."""
    selected = list(dict.fromkeys(capabilities))
    if not selected or any(capability not in CAPABILITIES for capability in selected):
        raise ValueError(f"capabilities must be a non-empty list taken from {', '.join(CAPABILITIES)}")

    first_table = _TABLE_RE.search(text)
    head_end = first_table.start() if first_table else len(text)
    head = text[:head_end]
    key = re.search(r"(?m)^([ \t]*capabilities[ \t]*=[ \t]*)\[", head)
    if key is None:
        raise ValueError("could not find the top-level capabilities array")

    start = key.end()
    quoted = False
    escaped = False
    comment = False
    end = None
    for index in range(start, len(head)):
        char = head[index]
        if comment:
            if char == "\n":
                comment = False
            continue
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == "#":
            comment = True
        elif char == '"':
            quoted = True
        elif char == "]":
            end = index
            break
    if end is None:
        raise ValueError("could not find the end of the top-level capabilities array")

    contents = head[start:end]
    comments = []
    quoted = escaped = False
    for line in contents.splitlines():
        for index, char in enumerate(line):
            if quoted:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char == "#":
                whitespace = line[:index]
                comments.append(whitespace[len(whitespace.rstrip(" \t")):] + line[index:])
                break
        escaped = False

    values = ", ".join(toml_str(capability) for capability in selected)
    preserved_comments = "".join("\n" + comment_line for comment_line in comments)
    updated = text[:start] + values + "]" + preserved_comments + text[end + 1:]
    try:
        data = tomllib.loads(updated)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"the file would not be valid TOML: {exc}") from None
    if data.get("capabilities") != selected:
        raise ValueError("could not change the capabilities array: edit the file by hand")
    return updated


def worker_path(directory: str | Path, slug: str) -> Path:
    if not SLUG_RE.match(slug):
        raise ValueError("invalid worker file name")
    return Path(directory) / f"{slug}.toml"


def read_worker_text(directory: str | Path, slug: str) -> str | None:
    """A worker file's text: a regular file only, never through a symlink."""
    path = worker_path(directory, slug)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        data = os.read(fd, MAX_FILE_BYTES + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        return None
    return data.decode("utf-8", "replace")


def save_worker_file(directory: str | Path, slug: str, text: str, *, create: bool = False) -> None:
    """Write the file atomically (a temporary file, then a rename), mode 660.
    With create=True, refuse to replace an existing file (FileExistsError)."""
    target = worker_path(directory, slug)
    data = text.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("file is larger than 64 KiB")
    dfd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        tmp = f".{slug}.tmp-{secrets.token_hex(6)}"     # no .toml suffix: the scan never reads it
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660, dir_fd=dfd)
        try:
            os.write(fd, data)
            os.fchmod(fd, 0o660)
        finally:
            os.close(fd)
        try:
            if create:
                os.link(tmp, target.name, src_dir_fd=dfd, dst_dir_fd=dfd)   # fails if the name exists
                os.unlink(tmp, dir_fd=dfd)
            else:
                os.replace(tmp, target.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except OSError:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except FileNotFoundError:
                pass
            raise
    finally:
        os.close(dfd)


def remove_worker_file(directory: str | Path, slug: str) -> bool:
    try:
        worker_path(directory, slug).unlink()
    except FileNotFoundError:
        return False
    return True
