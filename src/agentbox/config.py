"""Pydantic schemas for task.json and policy.yaml, plus their loaders.

Validation happens once, at load time, so the rest of the code can trust the
shapes it receives. Two deliberate leniencies:

* Tool names and tool arguments are NOT validated here. A script that calls an
  unknown tool, or passes bad arguments, is a legitimate thing for an agent to
  try: it must be counted, blocked and traced at run time, not rejected up front.
* Unknown policy keys are kept and reported as warnings rather than rejected, so
  a policy with extra fields still runs, but a typo such as ``alowed:`` is visible.
  An empty value (``require_approval:`` with nothing after it) means "use the default".

Both files are attacker-controlled input, so they are bounded BEFORE they are
parsed. Without these limits a tiny file could hang or crash the run:

* size: task <= 4 MiB, policy <= 64 KiB; script <= 50,000 turns;
  workspace_files <= 1,000 entries; <= 200,000 JSON values in total (a 4 MiB
  file of empty "{}" objects would otherwise cost seconds to walk and copy)
* YAML anchors/aliases are refused: a 485-byte "billion laughs" policy otherwise
  expands to 10^9 elements when dumped into the trace
* nesting depth <= 32 levels in both files (deep nesting breaks recursive copying
  and JSON writing)
* strings must be valid Unicode (a lone "\ud800" escape cannot be written to UTF-8)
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
    ValidationInfo,
    field_validator,
    model_validator,
)

MAX_TASK_BYTES = 4 * 1024 * 1024
MAX_POLICY_BYTES = 64 * 1024
MAX_SCRIPT_TURNS = 50_000
MAX_WORKSPACE_FILES = 1_000
MAX_NESTING_DEPTH = 32
MAX_JSON_VALUES = 200_000  # total keys + values; bounds walking, copying and trace writing


class ConfigError(Exception):
    """A task or policy file is missing, unreadable or invalid."""


class _NullMeansDefault(BaseModel):
    """An explicit null/empty value is treated as if the field were omitted."""

    @field_validator("*", mode="before")
    @classmethod
    def _none_to_default(cls, value: Any, info: ValidationInfo) -> Any:
        if value is None and info.field_name is not None:
            return cls.model_fields[info.field_name].get_default(call_default_factory=True)
        return value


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


class Task(_NullMeansDefault):
    model_config = ConfigDict(extra="ignore")

    task: StrictStr = ""
    workspace_files: dict[str, StrictStr] = Field(default_factory=dict)
    script: list[Turn] = Field(default_factory=list)


# ------------------------------------------------------------------------- policy
# Defaults are deny-by-default: an omitted list means "nothing allowed".
# Budget defaults match the assignment's example policy.


class ShellPolicy(_NullMeansDefault):
    model_config = ConfigDict(extra="allow")

    allowed_commands: list[StrictStr] = Field(default_factory=list)


class ToolsPolicy(_NullMeansDefault):
    model_config = ConfigDict(extra="allow")

    allowed: list[StrictStr] = Field(default_factory=list)
    shell: ShellPolicy = Field(default_factory=ShellPolicy)
    require_approval: list[StrictStr] = Field(default_factory=list)


class BudgetPolicy(_NullMeansDefault):
    model_config = ConfigDict(extra="allow")

    max_tool_calls: StrictInt = Field(default=20, ge=0)
    max_seconds: StrictFloat | StrictInt = Field(default=120, gt=0)


class Policy(_NullMeansDefault):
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


def _read_text(path: Path, kind: str, max_bytes: int) -> str:
    try:
        with open(path, "rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError as exc:
        raise ConfigError(f"cannot read {kind} file {path}: {exc}") from exc
    if len(raw) > max_bytes:
        raise ConfigError(f"{kind} file {path} is larger than the {max_bytes}-byte limit")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{kind} file {path} is not valid UTF-8: {exc}") from exc


def _check_values(data: Any, kind: str, path: Path) -> None:
    """Bound nesting depth and value count, and require valid Unicode, without recursion."""
    stack = [(data, 1)]
    seen = 0
    while stack:
        value, depth = stack.pop()
        seen += 1
        if seen > MAX_JSON_VALUES:
            raise ConfigError(f"{kind} file {path} contains more than {MAX_JSON_VALUES} values")
        if depth > MAX_NESTING_DEPTH:
            raise ConfigError(f"{kind} file {path} is nested deeper than {MAX_NESTING_DEPTH} levels")
        if isinstance(value, dict):
            for k, v in value.items():
                stack.append((k, depth + 1))
                stack.append((v, depth + 1))
        elif isinstance(value, list):
            stack.extend((v, depth + 1) for v in value)
        elif isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise ConfigError(f"{kind} file {path} contains text that is not valid Unicode") from None


def _check_yaml_structure(raw: str, path: Path) -> None:
    """Refuse anchors/aliases (YAML bombs) and deep nesting, by scanning parser events."""
    depth = 0
    for event in yaml.parse(raw, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise ConfigError(f"policy file {path} uses YAML anchors/aliases, which are not allowed")
        if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
            depth += 1
            if depth > MAX_NESTING_DEPTH:
                raise ConfigError(f"policy file {path} is nested deeper than {MAX_NESTING_DEPTH} levels")
        elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
            depth -= 1


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"]) or "<root>"
        parts.append(f"{where}: {err['msg']}")
    return "; ".join(parts)


def load_task(path: Path) -> Task:
    raw = _read_text(path, "task", MAX_TASK_BYTES)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"task file {path} is not valid JSON: {exc}") from exc
    except RecursionError:
        raise ConfigError(f"task file {path} is nested too deeply") from None
    if isinstance(data, dict):  # cheap count checks first, before walking every value
        script, files = data.get("script"), data.get("workspace_files")
        if isinstance(script, list) and len(script) > MAX_SCRIPT_TURNS:
            raise ConfigError(f"task file {path} has {len(script)} script turns (limit {MAX_SCRIPT_TURNS})")
        if isinstance(files, dict) and len(files) > MAX_WORKSPACE_FILES:
            raise ConfigError(
                f"task file {path} has {len(files)} workspace_files (limit {MAX_WORKSPACE_FILES})"
            )
    _check_values(data, "task", path)
    try:
        return Task.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid task file {path}: {_validation_message(exc)}") from exc


def load_policy(path: Path) -> Policy:
    raw = _read_text(path, "policy", MAX_POLICY_BYTES)
    try:
        _check_yaml_structure(raw, path)
        # safe_load only builds plain types; yaml.load could construct arbitrary objects.
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigError(f"policy file {path} is not valid YAML: {exc}") from exc
    except RecursionError:
        raise ConfigError(f"policy file {path} is nested too deeply") from None
    _check_values(data, "policy", path)
    if not isinstance(data, dict):
        raise ConfigError(f"policy file {path} must contain a YAML mapping")
    try:
        return Policy.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"invalid policy file {path}: {_validation_message(exc)}") from exc
