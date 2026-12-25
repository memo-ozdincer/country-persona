"""One isolated, structured decision through the user's Claude.ai subscription CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


CLAUDE_MODELS = {
    "claude-sonnet": "sonnet",
    "claude-opus": "opus",
    "claude-haiku": "haiku",
}


def subscription_env():
    # Strip API keys so Claude Code strictly uses the saved claude.ai subscription login.
    names = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "USER",
             "SystemRoot", "LOCALAPPDATA", "APPDATA")
    return {name: os.environ[name] for name in names if name in os.environ}


class ClaudeRunner:
    def __init__(self, model, executable=None, timeout=360):
        if model not in CLAUDE_MODELS:
            raise ValueError(f"Unsupported Claude model: {model}")
        self.model = model
        self.cli_model = CLAUDE_MODELS[model]
        self.timeout = timeout
        default_bin = Path.home() / ".local" / "bin" / "claude"
        self.executable = executable or (str(default_bin) if default_bin.is_file() else shutil.which("claude"))
        if not self.executable:
            raise RuntimeError("Install the Claude Code CLI or pass --codex /path/to/claude.")
        self.executable = str(Path(self.executable).resolve())
        self.env = subscription_env()
        status = subprocess.run([self.executable, "auth", "status"], env=self.env, timeout=20,
                                capture_output=True, text=True)
        if status.returncode:
            raise RuntimeError("Run 'claude login' and sign in with your Claude.ai subscription.")
        try:
            info = json.loads(status.stdout)
        except json.JSONDecodeError as err:
            raise RuntimeError("Unable to verify Claude CLI login status.") from err
        if not info.get("loggedIn") or info.get("authMethod") != "claude.ai":
            raise RuntimeError("Claude CLI must be signed in via claude.ai subscription (not an API key).")

    def __call__(self, prompt, schema):
        with tempfile.TemporaryDirectory(prefix="council-claude-") as directory:
            root = Path(directory)
            command = [
                self.executable, "-p",
                "--model", self.cli_model,
                "--effort", "low",
                "--tools", "",
                "--no-session-persistence",
                "--output-format", "json",
                "--json-schema", json.dumps(schema),
            ]
            try:
                result = subprocess.run(
                    command, cwd=root, env=self.env, input=prompt, text=True,
                    capture_output=True, timeout=self.timeout,
                )
            except subprocess.TimeoutExpired as error:
                raise RuntimeError(f"{self.model} timed out after {self.timeout} seconds.") from error
            if result.returncode:
                detail = (result.stderr or result.stdout or f"exit code {result.returncode}").strip()[:400]
                raise RuntimeError(f"Claude failed for {self.model}: {detail}")
            try:
                payload = json.loads(result.stdout)
            except json.JSONDecodeError as err:
                raise RuntimeError(f"Invalid JSON from {self.model}: {result.stdout[:200]}") from err
            if payload.get("is_error"):
                raise RuntimeError(f"Claude error for {self.model}: {payload.get('result', 'unknown error')}")
            if isinstance(payload.get("structured_output"), dict):
                return payload["structured_output"]
            if isinstance(payload.get("result"), str) and payload["result"].strip():
                return json.loads(payload["result"])
            raise RuntimeError(f"No structured_output returned by {self.model}")
