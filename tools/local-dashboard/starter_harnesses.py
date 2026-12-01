"""Bundled coding agents for problem authors; source stays visible and versioned."""
from pathlib import Path
import shutil
import tempfile

STARTERS = (
    {"id": "stock-codex", "name": "Codex Stock", "family": "OpenAI", "cli_version": "0.167.1"},
    {"id": "stock-claude-code", "name": "Claude Code Stock", "family": "Anthropic", "cli_version": "2.1.331"},
)
VERSION = "v2"


def available(workspace):
    workspace = Path(workspace).resolve()
    return [{**item, "version": VERSION, "path": str(Path(workspace) / "harness" / item["id"] / VERSION)}
            for item in STARTERS
            if (Path(workspace) / "harness" / item["id"] / VERSION / "harness.json").is_file()]


def prepare(workspace, registry):
    workspace = Path(workspace).resolve()
    templates = Path(__file__).resolve().parents[2] / "harness"
    for item in STARTERS:
        destination = Path(workspace) / "harness" / item["id"] / VERSION
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".starter-", dir=destination.parent) as temporary:
                staged = Path(temporary) / VERSION
                shutil.copytree(templates / item["id"], staged,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                shutil.copyfile(templates.parent / "src/openrsi_space/integrations/dungeness/stock_adapter.py",
                                staged / "dungeness_client.py")
                staged.rename(destination)
        if not any(v["path"] == str(destination) for h in registry.items() for v in h["versions"]):
            # Keep the original source snapshot and its saved runs. Group the
            # update with v1 unless that version label is already user-owned.
            previous = next((h for h in registry.items() if any(
                v["path"] == str(destination.parent / "v1") for v in h["versions"])
                and not any(v["version"] == VERSION for v in h["versions"])), None)
            registry.register({"name": item["name"], "path": str(destination), "version": VERSION,
                               **({"harness_id": previous["id"]} if previous else {})})


def validate_access(workspace, harness_path, config):
    selected = next((s for s in available(workspace) if s["path"] == harness_path), None)
    if selected:
        providers = ("openai", "openai-chatgpt") if selected["family"] == "OpenAI" else (
            "anthropic", "claude-subscription")
        if config["model"]["provider"] not in providers:
            raise ValueError(f"Choose {selected['family']} model access for {selected['name']}.")
