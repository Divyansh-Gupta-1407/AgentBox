"""Pydantic schemas for task.json and policy.yaml, plus their loaders.

Validation happens once, at load time, so the rest of the code can trust the
shapes it receives. Two deliberate leniencies:

* Tool names and tool arguments are NOT validated here. A script that calls an
  unknown tool, or passes bad arguments, is a legitimate thing for an agent to
  try: it must be counted, blocked and traced at run time, not rejected up front.
* Unknown policy keys are kept and reported as warnings rather than rejected, so
  a policy with extra fields still runs, but a typo such as ``alowed:`` is visible.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    model_validator,
)


class ConfigError(Exception):
    """A task or policy file is missing, unreadable or invalid."""


# --------------------------------------------------------------------------- task


class ToolCallSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: StrictStr
    args: dict[str, Any] = Field(default_factory=dict)


class Turn(BaseModel):
    """One script turn: exactly one of ``text`` or ``tool_call``."""

    model_config = ConfigDict(extra="ignore")

    text: StrictStr | None = None
    tool_call: ToolCallSpec | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> Turn:
        if (self.text is None) == (self.tool_call is None):
            raise ValueError("each turn must have exactly one of 'text' or 'tool_call'")
        return self


class Task(BaseModel):
    model_config = ConfigDict(extra="ignore")

    task: StrictStr = ""
    workspace_files: dict[str, StrictStr] = Field(default_factory=dict)
    script: list[Turn] = Field(default_factory=list)


# ------------------------------------------------------------------------- policy
# Defaults are deny-by-default: an omitted list means "nothing allowed".
# Budget defaults match the assignment's example policy.


class ShellPolicy(BaseModel):
    model_config = ConfigDict(extra="allow")

    allowed_commands: list[StrictStr] = Field(default_factory=list)


class ToolsPolicy(BaseModel):
    model_config = ConfigDict(extra="allow")

    allowed: list[StrictStr] = Field(default_factory=list)
    shell: ShellPolicy = Field(default_factory=ShellPolicy)
    require_approval: list[StrictStr] = Field(default_factory=list)


class BudgetPolicy(BaseModel):
    model_config = ConfigDict(extra="allow")

    max_tool_calls: StrictInt = Field(default=20, ge=0)
    max_seconds: StrictFloat | StrictInt = Field(default=120, gt=0)


class Policy(BaseModel):
    model_config = ConfigDict(extra="allow")

    tools: ToolsPolicy = Field(default_factory=ToolsPolicy)
    budget: BudgetPolicy = Field(default_factory=BudgetPolicy)


def unknown_policy_fields(policy: Policy) -> list[str]:
    """Dotted names of policy keys AgentBox does not understand."""
    found: list[str] = []

    def walk(model: BaseModel, prefix: str) -> None:
        for key in model.model_extra or {}:
            found.append(f"{prefix}{key}")
        for name in type(model).model_fields:
            value = getattr(model, name)
            if isinstance(value, BaseModel):
                walk(value, f"{prefix}{name}.")

    walk(policy, "")
    return found


# ------------------------------------------------------------------------ loaders


def _read_text(path: Path, kind: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {kind} file {path}: {exc}") from exc


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"]) or "<root>"
        parts.append(f"{where}: {err['msg']}")
    return "; ".join(parts)


def load_task(path: Path) -> Task:
    raw = _read_text(path, "task")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"task file {path} is not valid JSON: {exc}") from exc
    try:
        return Task.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid task file {path}: {_validation_message(exc)}") from exc


def load_policy(path: Path) -> Policy:
    raw = _read_text(path, "policy")
    try:
        # safe_load only builds plain types; yaml.load could construct arbitrary objects.
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigError(f"policy file {path} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"policy file {path} must contain a YAML mapping")
    try:
        return Policy.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid policy file {path}: {_validation_message(exc)}") from exc
