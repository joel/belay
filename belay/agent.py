"""The optional reader: Claude Code, asked for judgement and nothing else.

It gets a folder with the release notes and a description of the service, without any value of any setting. It has no
commands, no network tools and cannot write. It answers with a form; the steps it proposes come from a short fixed
list, are checked here, and are tried on a copy before they touch anything live."""

import json
import os
import pathlib
import re
import shutil

from .util import Fail, redact, sh

STEP = {
    "type": "object",
    "additionalProperties": False,
    "required": ["do", "service", "why"],
    "properties": {
        "do": {"enum": ["set_env", "rename_env", "remove_env", "run"]},
        "service": {"type": "string"},
        "name": {"type": "string"},
        "to": {"type": "string"},
        "value": {"type": "string"},
        "command": {"type": "string"},
        "why": {"type": "string"},
    },
}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["decision", "summary", "steps"],
    "properties": {
        "decision": {"enum": ["go", "hold"]},
        "summary": {"type": "string", "description": "2 to 4 short plain sentences for the owner"},
        "changes": {
            "type": "array",
            "items": {"type": "string"},
            "description": "what changes for this service, one plain line each, at most 6",
        },
        "steps": {"type": "array", "items": STEP},
    },
}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,80}")
# variables that change which code runs, not how the app behaves
FORBIDDEN = re.compile(
    r"^(LD_|DYLD_|PYTHON|NODE_OPTIONS|NODE_PATH|PERL5|RUBY|BASH_ENV|ENV$|PATH$|HOME$|SHELL$|JAVA_TOOL|GIT_|.*_PROXY$|.*(PASSWORD|SECRET|TOKEN|KEY)$)",
    re.I,
)


def check_steps(steps, conf, env):
    """Returns the problems. env: {service: names of its variables}. Nothing outside this list can happen."""
    bad = []
    for s in steps:
        what, service = s.get("do"), s.get("service")
        if service not in conf["update"]:
            bad.append(f"{service} is not a service that is being updated")
            continue
        if what == "run":
            if s.get("command") not in conf["commands"]:
                bad.append(f"the command '{s.get('command')}' is not declared under commands")
            continue
        names = [s.get("name") or ""] + ([s.get("to") or ""] if what == "rename_env" else [])
        if what not in ("set_env", "rename_env", "remove_env") or not all(NAME.fullmatch(n) for n in names):
            bad.append(f"malformed step {what}")
            continue
        if (
            what in ("set_env", "remove_env")
            and FORBIDDEN.match(names[0])
            or what == "rename_env"
            and re.match(r"(LD_|DYLD_|NODE_OPTIONS|PATH$|BASH_ENV)", names[1], re.I)
        ):
            bad.append(f"{names[-1]} may only be changed by hand")
        if what == "set_env" and (not isinstance(s.get("value"), str) or len(s["value"]) > 300 or "\n" in s["value"]):
            bad.append(f"{names[0]} needs a short value")
        if what in ("rename_env", "remove_env") and names[0] not in env.get(service, ()):
            bad.append(f"{service} has no variable {names[0]}")
        if what == "rename_env" and names[1] in env.get(service, ()):
            bad.append(f"{service} already has a variable {names[1]}")
    return bad


class Agent:
    def __init__(self, conf, state):
        self.conf, self.folder = conf, pathlib.Path(state) / "agent"
        self.on = bool(conf) and conf.get("enabled", True)
        # the engine must not hand the token to anything else it starts
        self.env = {k: os.environ.pop(k) for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY") if k in os.environ}
        if conf.get("env_file") and pathlib.Path(conf["env_file"]).is_file():
            for text in pathlib.Path(conf["env_file"]).read_text().splitlines():
                k, eq, v = text.strip().partition("=")
                if eq and not k.startswith("#"):
                    self.env[k] = v.strip("'\"")

    def ask(self, kind, name, files, say):
        """Returns the form, or None when it could not be asked. Never raises."""
        if not self.on:
            return None
        work = self.folder / f"{name}-{kind}"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, mode=0o700)
        try:
            for f, text in files.items():
                (work / f).write_text(redact(text)[-150000:])
            prompt = (pathlib.Path(__file__).parent / "prompts" / f"{kind}.md").read_text()
            p = sh(
                [
                    self.conf.get("command", "claude"),
                    "-p",
                    prompt,
                    "--restricted",
                    "--strict-mcp-config",
                    "--tools",
                    "Read,Grep,Glob",
                    "--no-session-persistence",
                    "--model",
                    self.conf.get("model", "sonnet"),
                    "--max-budget-usd",
                    str(self.conf.get("max_usd", 1)),
                    "--output-format",
                    "json",
                    "--json-schema",
                    json.dumps(SCHEMA),
                ],
                check=False,
                timeout=self.conf.get("timeout", 900),
                cwd=str(work),
                env={**os.environ, **self.env},
            )
            out = json.loads(p.stdout)
            form = out.get("structured_output")
            if p.returncode or not isinstance(form, dict) or form.get("decision") not in ("go", "hold"):
                raise Fail(f"no usable answer (exit {p.returncode})")
            say(
                f"release notes read by {self.conf.get('model', 'sonnet')} for ${out.get('total_cost_usd', 0):.2f}: {form['decision']}"
            )
            return {
                "decision": form["decision"],
                "summary": str(form["summary"])[:1500],
                "changes": [str(c)[:300] for c in form.get("changes") or []][:6],
                "steps": form.get("steps") or [],
            }
        except Exception as e:
            say(f"the release notes could not be read by the agent: {type(e).__name__}: {redact(str(e))[:200]}")
            return None
        finally:
            shutil.rmtree(work, ignore_errors=True)
