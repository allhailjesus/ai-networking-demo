"""Operational intelligence client with configurable provider, model and budgets.

Providers:
  * codex_cli  - the Codex CLI running under the owner's own ChatGPT sign-in
                 (one-time `codex login --device-auth` on the server the owner
                 controls). Uses the existing subscription; no API key.
  * openai_api - the OpenAI Responses API with OPENAI_API_KEY (paid per token;
                 only used when the owner sets the key explicitly).
  * mock       - deterministic simulator. No network, no cost.

`auto` picks codex_cli, then openai_api, then mock. The chosen provider and
model are recorded on every call so nothing is a silent substitution.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any

from app import config
from app.codex import mock_brain
from app.codex.prompts import IDENTITY_RULES, TASK_INSTRUCTIONS
from app.db import Database
from app.store import get_settings, iso, record_usage, usage_summary, utcnow


@dataclass
class CodexResult:
    ok: bool
    data: dict = field(default_factory=dict)
    error: str | None = None
    provider: str = "mock"
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0

    def as_dict(self) -> dict:
        return {
            "ok": self.ok, "data": self.data, "error": self.error,
            "provider": self.provider, "model": self.model,
        }


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def extract_json(text: str) -> dict | None:
    """Pull the first valid JSON object from model output."""
    text = text.strip()
    if not text:
        return None
    candidates = [text]
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        candidates.append(fence.group(1))
    start = text.find("{")
    if start >= 0:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start:i + 1])
                    break
    for candidate in candidates:
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except (json.JSONDecodeError, TypeError):
            continue
    return None


class CodexClient:
    def __init__(self, db: Database, codex_bin: str | None = None, timeout: int = 240):
        self.db = db
        self.codex_bin = codex_bin or os.environ.get("NETWORK_CODEX_BIN", "codex")
        self.timeout = timeout

    # --- Provider selection -------------------------------------------------
    def _cli_available(self) -> bool:
        return shutil.which(self.codex_bin) is not None

    def _cli_authenticated(self) -> bool:
        codex_home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
        if os.environ.get("CODEX_ACCESS_TOKEN") or os.environ.get("CODEX_API_KEY"):
            return True
        auth_file = os.path.join(codex_home, "auth.json")
        try:
            with open(auth_file, encoding="utf-8") as fh:
                data = json.load(fh)
            return bool(data.get("tokens") or data.get("OPENAI_API_KEY"))
        except (OSError, ValueError):
            return False

    def _api_available(self) -> bool:
        return bool(os.environ.get("OPENAI_API_KEY"))

    def resolve_provider(self, requested: str | None = None) -> str:
        requested = (requested or get_settings(self.db).get("codex_provider") or "auto").lower()
        if requested in ("codex_cli", "openai_api", "mock"):
            return requested
        if self._cli_available() and self._cli_authenticated():
            return "codex_cli"
        if self._api_available():
            return "openai_api"
        return "mock"

    def budget_check(self) -> tuple[bool, str | None]:
        settings = get_settings(self.db)
        summary = usage_summary(self.db, utcnow())
        if summary["today"]["tokens"] >= int(settings["daily_token_budget"]):
            return False, "daily_token_budget_exceeded"
        if summary["month"]["tokens"] >= int(settings["monthly_token_budget"]):
            return False, "monthly_token_budget_exceeded"
        return True, None

    # --- Public entry point -------------------------------------------------
    def run_json(
        self,
        task: str,
        context: dict[str, Any],
        contact_id: int | None = None,
        provider: str | None = None,
        max_output_tokens: int | None = None,
    ) -> CodexResult:
        settings = get_settings(self.db)
        model = settings.get("codex_model") or "gpt-6.1-terra"
        chosen = self.resolve_provider(provider)

        if settings.get("emergency_stop"):
            return CodexResult(False, error="emergency_stop", provider=chosen, model=model)
        if not settings.get("codex_enabled", True):
            return CodexResult(False, error="codex_disabled", provider=chosen, model=model)
        if task not in TASK_INSTRUCTIONS:
            return CodexResult(False, error=f"unknown_task:{task}", provider=chosen, model=model)
        within, why = self.budget_check()
        if not within:
            record_usage(self.db, chosen, model, task, 0, 0, ok=False, error=why, contact_id=contact_id)
            return CodexResult(False, error=why, provider=chosen, model=model)

        if chosen == "mock":
            data = mock_brain.respond(task, context)
            prompt_text = json.dumps(context, default=str)
            out_text = json.dumps(data)
            in_tok, out_tok = estimate_tokens(prompt_text) + 200, estimate_tokens(out_text)
            if not data or "error" in data:
                record_usage(self.db, chosen, model, task, in_tok, out_tok, ok=False, error="mock_error", contact_id=contact_id)
                return CodexResult(False, error="mock_error", provider=chosen, model=model)
            record_usage(self.db, chosen, model, task, in_tok, out_tok, contact_id=contact_id)
            return CodexResult(True, data=data, provider=chosen, model=model, input_tokens=in_tok, output_tokens=out_tok)

        prompt = self._build_prompt(task, context)
        max_out = int(max_output_tokens or settings.get("codex_max_output_tokens") or 1200)
        try:
            if chosen == "codex_cli":
                text, in_tok, out_tok = self._call_cli(model, prompt)
            else:
                text, in_tok, out_tok = self._call_openai(model, prompt, max_out)
        except Exception as exc:  # provider failure: report, never crash the task loop
            err = f"{chosen}_error: {exc.__class__.__name__}: {exc}"[:500]
            record_usage(self.db, chosen, model, task, 0, 0, ok=False, error=err, contact_id=contact_id)
            return CodexResult(False, error=err, provider=chosen, model=model)

        data = extract_json(text)
        if data is None:
            err = "invalid_json_from_model"
            record_usage(self.db, chosen, model, task, in_tok, out_tok, ok=False, error=err, contact_id=contact_id)
            return CodexResult(False, error=err, provider=chosen, model=model)
        record_usage(self.db, chosen, model, task, in_tok, out_tok, contact_id=contact_id)
        return CodexResult(True, data=data, provider=chosen, model=model, input_tokens=in_tok, output_tokens=out_tok)

    def _build_prompt(self, task: str, context: dict) -> str:
        safe_context = {k: v for k, v in context.items() if "token" not in k.lower() and "secret" not in k.lower()}
        return (
            f"{IDENTITY_RULES}\n{TASK_INSTRUCTIONS[task]}\n\n"
            f"Context (JSON):\n{json.dumps(safe_context, default=str, indent=2)}\n\n"
            "Return only the JSON object."
        )

    # --- Provider implementations -------------------------------------------
    def _call_cli(self, model: str, prompt: str) -> tuple[str, int, int]:
        if not self._cli_available():
            raise RuntimeError("codex binary not found")
        cmd = [self.codex_bin, "exec", "--skip-git-repo-check", "--sandbox", "read-only",
               "--color", "never", "--model", model, "-"]
        proc = subprocess.run(
            cmd, input=prompt, capture_output=True, text=True, timeout=self.timeout, cwd=config.DATA_DIR
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "codex exec failed").strip()[:300])
        out = proc.stdout or ""
        return out, estimate_tokens(prompt), estimate_tokens(out)

    def _call_openai(self, model: str, prompt: str, max_out: int) -> tuple[str, int, int]:
        import httpx

        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        resp = httpx.post(
            f"{base}/responses",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": model, "input": prompt, "max_output_tokens": max_out},
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        payload = resp.json()
        text = payload.get("output_text")
        if not text:
            parts = []
            for item in payload.get("output", []) or []:
                for content in item.get("content", []) or []:
                    if content.get("type") in ("output_text", "text"):
                        parts.append(content.get("text", ""))
            text = "".join(parts)
        usage = payload.get("usage", {}) or {}
        in_tok = int(usage.get("input_tokens") or estimate_tokens(prompt))
        out_tok = int(usage.get("output_tokens") or estimate_tokens(text or ""))
        return text or "", in_tok, out_tok

    # --- Status for the dashboard -------------------------------------------
    def status(self) -> dict:
        settings = get_settings(self.db)
        summary = usage_summary(self.db, utcnow())
        provider = self.resolve_provider()
        return {
            "configured_provider": settings.get("codex_provider"),
            "resolved_provider": provider,
            "simulated": provider == "mock",
            "model": settings.get("codex_model"),
            "enabled": bool(settings.get("codex_enabled", True)),
            "cli_installed": self._cli_available(),
            "cli_authenticated": self._cli_authenticated(),
            "openai_api_key_set": self._api_available(),
            "emergency_stop": bool(settings.get("emergency_stop")),
            "usage": summary,
        }
