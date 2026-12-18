"""The Playwright browser driver. It only prepares a job for the runner and
turns the runner's answer into what the workflow needs."""
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from app.automation.policy import AutomationPolicy
from app.automation.runner import RESULT_MARKER
from app.core.exceptions import AppError

logger = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parents[2]


class PlaywrightDriver:
    name = "playwright"

    def __init__(self, policy: AutomationPolicy, *, page_timeout: int = 20, run_timeout: int = 120,
                 browsers_path: str | None = None, python: str = sys.executable,
                 env: dict | None = None, local_hosts: list[str] | None = None):
        self.policy, self.page_timeout, self.run_timeout = policy, page_timeout, run_timeout
        self.browsers_path, self.python, self.extra_env, self.local_hosts = browsers_path, python, env or {}, local_hosts

    def _payload(self, mode: str, spec: dict, **extra) -> dict:
        return {
            "mode": mode, "url": spec["url"], "timeout_ms": self.page_timeout * 1000,
            "allowed_hosts": sorted(self.policy.allowed), "allow_local": self.policy.allow_local,
            "local_hosts": self.local_hosts, "candidate": spec["candidate"],
            "documents": spec["documents"], "answers": spec["answers"],
            "screenshot_path": spec.get("screenshot_path"), **extra,
        }

    def _run(self, payload: dict) -> dict | None:
        """Runs the helper process. Returns None if it hung or crashed."""
        env = {**os.environ, **self.extra_env}
        if self.browsers_path:
            env["PLAYWRIGHT_BROWSERS_PATH"] = str(self.browsers_path)
        try:
            done = subprocess.run(
                [self.python, "-m", "app.automation.runner"], input=json.dumps(payload),
                capture_output=True, text=True, timeout=self.run_timeout, cwd=BACKEND_DIR, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired:
            logger.error("Browser helper timed out and was stopped")
            return None
        lines = [ln for ln in done.stdout.splitlines() if ln.startswith(RESULT_MARKER)]
        if not lines:
            logger.error("Browser helper ended without a result (exit code %s)", done.returncode)
            return None
        return json.loads(lines[-1][len(RESULT_MARKER):])

    # ---- called by the Browser Agent ----
    def prepare(self, spec: dict) -> dict:
        decision = self.policy.check(spec["url"])
        if not decision.supported:
            return self._manual("unsupported_site", decision.reason)
        result = self._run(self._payload("prepare", spec))
        if result is None:
            raise AppError(502, "browser_timeout", "The browser stopped responding.")
        if not result.get("ok"):
            error = result["error"]
            raise AppError(502, error["code"], error["message"])
        if result["mode"] == "manual":
            return self._manual(result["manual"]["code"], result["manual"]["reason"],
                                fill_plan=result.get("fill_plan"))
        return {"mode": "automatic", "automation_supported": True, "fill_plan": result["fill_plan"],
                "signature": result["signature"], "screenshot": result.get("screenshot"),
                "notes": result.get("notes", [])}

    def submit(self, plan: dict, spec: dict) -> dict:
        decision = self.policy.check(spec["url"])
        if not decision.supported or plan.get("mode") != "automatic":
            return {"success": False, "simulated": False, "verified": True, "clicked": False,
                    "code": "unsupported_site", "message": "This site is not approved for automation."}
        result = self._run(self._payload("submit", spec, plan={
            "fill_plan": plan["fill_plan"], "signature": plan["signature"]}))
        if result is None or not result.get("ok"):
            # We cannot know whether the click happened, so never claim a failure
            return {"success": True, "simulated": False, "verified": False, "clicked": None,
                    "code": "browser_lost",
                    "message": "The browser stopped responding. Check the employer site before applying again."}
        return result["submission"]

    @staticmethod
    def _manual(code: str, reason: str, fill_plan=None) -> dict:
        return {"mode": "manual", "automation_supported": False, "manual": {"code": code, "reason": reason},
                "fill_plan": fill_plan,
                "notes": ["This application must be completed by you on the employer's site. "
                          "Use the link and the prepared documents."]}