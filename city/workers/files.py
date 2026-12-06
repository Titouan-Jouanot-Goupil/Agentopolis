"""Worker files: one TOML file per worker in /srv/city/workers.

Every file must declare its cost class. A missing or unknown class is treated
as paid, and a paid worker stays locked unless all three locks are open:
allow_paid_workers = true in settings with the typed PAID confirmation, then
i_accept_charges = true and a monthly_cap_eur in the worker's own file.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

COST_CLASSES = ("free", "included", "paid")
CAPABILITIES = ("code", "research", "long_context", "hard", "cheap")
ADAPTERS = ("claude", "codex", "aider", "command")
BUILT_ADAPTERS = ("aider",)   # the others arrive in later phases
NETWORKS = ("models", "egress", "none")
DEFAULT_IMAGES = {
    "claude": "city-worker-claude:latest",
    "codex": "city-worker-codex:latest",
    "aider": "city-worker-aider:latest",
}
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}(:[A-Za-z0-9._-]{1,128})?$")
MAX_FILE_BYTES = 64 * 1024


@dataclass
class WorkerFile:
    slug: str
    path: str
    mtime: float = 0.0
    name: str = ""
    adapter: str = ""
    image: str = ""
    capabilities: list[str] = field(default_factory=list)
    max_running: int = 1
    enabled: bool = False
    cost_class: str = "paid"
    cost_note: str = ""
    i_accept_charges: bool = False
    monthly_cap_eur: float | None = None
    model: dict = field(default_factory=dict)
    network: str = "models"
    limits: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def config(self) -> dict:
        """What the dispatcher needs to start a container, stored as jsonb."""
        return {
            "model": self.model,
            "network": self.network,
            "limits": self.limits,
            "cost": {"class": self.cost_class, "note": self.cost_note,
                     "i_accept_charges": self.i_accept_charges, "monthly_cap_eur": self.monthly_cap_eur},
            "enabled": self.enabled,
            "errors": self.errors,
        }


def load_worker_file(path: Path) -> WorkerFile:
    wf = WorkerFile(slug=path.stem, path=str(path))
    if not SLUG_RE.match(path.stem):
        wf.errors.append("file name: use 1 to 40 lowercase letters, digits or '-', then .toml")
    try:
        st = path.stat()
        wf.mtime = st.st_mtime
        if st.st_size > MAX_FILE_BYTES:
            wf.errors.append("file is larger than 64 KiB")
            return wf
        data = tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError) as exc:
        wf.errors.append(f"cannot read the file: {exc}")
        return wf
    except tomllib.TOMLDecodeError as exc:
        wf.errors.append(f"invalid TOML: {exc}")
        return wf
    _fill(wf, data)
    return wf


def _fill(wf: WorkerFile, data: dict) -> None:
    err = wf.errors.append

    # Cost first: whatever else is wrong, an unclear cost means paid.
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
    if isinstance(cap, (int, float)) and not isinstance(cap, bool) and cap > 0:
        wf.monthly_cap_eur = float(cap)

    wf.name = str(data.get("name") or wf.slug)[:80]
    adapter = data.get("adapter")
    if adapter not in ADAPTERS:
        err(f"adapter must be one of {', '.join(ADAPTERS)}")
        adapter = ""
    elif adapter not in BUILT_ADAPTERS:
        err(f"the {adapter} adapter is not built yet")
    wf.adapter = adapter or ""

    image = data.get("image") or DEFAULT_IMAGES.get(wf.adapter, "")
    if not image:
        err("this adapter needs an image")
    elif not isinstance(image, str) or not IMAGE_RE.match(image):
        err("invalid image name")
        image = ""
    wf.image = image

    caps = data.get("capabilities", [])
    if not isinstance(caps, list) or not caps or any(c not in CAPABILITIES for c in caps):
        err(f"capabilities: a list taken from {', '.join(CAPABILITIES)}")
        caps = [c for c in caps if c in CAPABILITIES] if isinstance(caps, list) else []
    wf.capabilities = list(dict.fromkeys(caps))

    mr = data.get("max_running", 1)
    if not isinstance(mr, int) or isinstance(mr, bool) or not 0 <= mr <= 8:
        err("max_running must be a whole number from 0 to 8")
        mr = 0
    wf.max_running = mr
    wf.enabled = data.get("enabled") is True

    model = data.get("model", {})
    if not isinstance(model, dict):
        err("[model] must be a table")
        model = {}
    wf.model = {k: str(v)[:200] for k, v in model.items() if k in ("name", "endpoint", "edit_format")}
    if wf.adapter == "aider" and not wf.model.get("name"):
        err("the aider adapter needs [model] name, for example ollama_chat/qwen2.5-coder:3b")

    network = data.get("network", "models" if wf.adapter == "aider" else "egress")
    if network not in NETWORKS:
        err(f"network must be one of {', '.join(NETWORKS)}")
        network = "none"
    wf.network = network

    limits = data.get("limits", {})
    if not isinstance(limits, dict):
        err("[limits] must be a table")
        limits = {}
    minutes = limits.get("job_minutes", 60)
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 24 * 60:
        err("job_minutes must be a whole number of minutes, at most 1440")
        minutes = 60
    wf.limits = {"reset": str(limits.get("reset", "backoff"))[:20], "job_minutes": minutes}


def paid_unlocked(wf: WorkerFile, allow_paid_workers: bool, paid_confirmed: bool) -> bool:
    """All three locks open: the setting with its typed confirmation, the file's own
    i_accept_charges, and a monthly cap."""
    return (allow_paid_workers is True and paid_confirmed is True
            and wf.i_accept_charges and wf.monthly_cap_eur is not None)


def file_status(wf: WorkerFile, allow_paid_workers: bool, paid_confirmed: bool = False) -> tuple[str, str | None]:
    """The status a worker gets from its file alone: error, locked, disabled or idle."""
    if wf.cost_class == "paid" and not paid_unlocked(wf, allow_paid_workers, paid_confirmed):
        return "locked", "Paid worker: locked until all three locks are open"
    if wf.errors:
        return "error", "; ".join(wf.errors)
    if not wf.enabled:
        return "disabled", None
    return "idle", None


def scan(directory: str | Path) -> list[WorkerFile]:
    d = Path(directory)
    if not d.is_dir():
        return []
    return [load_worker_file(p) for p in sorted(d.glob("*.toml")) if p.is_file() and not p.is_symlink()]
