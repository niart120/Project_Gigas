"""Stateless conversation request construction and response decoding."""

import json
from typing import TYPE_CHECKING, Literal

from gigas.runtime.codex._execution_settings import config_overrides
from gigas.runtime.codex.connection import CodexConnectionError, read_play_instructions
from gigas.runtime.codex.models import GoalState

if TYPE_CHECKING:
    from gigas.runtime.codex.models import ExecutionSettings, ModelSelection, ThreadConfiguration
    from gigas.runtime.codex.transport import JsonObject, JsonValue


def _object(value: "JsonValue") -> "JsonObject":
    if isinstance(value, dict):
        return value
    raise CodexConnectionError("Codexの応答形式が不正")


def _text(value: "JsonValue") -> str:
    if isinstance(value, str) and value:
        return value
    raise CodexConnectionError("Codexの応答形式が不正")


def thread_start_params(
    configuration: "ThreadConfiguration",
    selection: "ModelSelection",
    server_config: "JsonValue",
    *,
    settings: "ExecutionSettings",
    service_tier: str | None = None,
) -> "JsonObject":
    """Build one thread request using the prepared workspace and runtime configuration.

    Args:
        configuration: Prepared workspace, Project assignment, and Gigas-owned MCP overrides.
        selection: Confirmed model selection from the connection's catalog.
        server_config: Complete config/read response for the workspace.
        settings: Execution options captured before preparation began.
        service_tier: Selected speed's wire value, if explicitly supplied.

    Returns:
        Parameters for thread/start with an explicit Project assignment. The workspace
        is writable; inherited MCP servers are disabled before applying the application's
        endpoint overrides. Packaged instructions contain no conversation-specific path.

    Raises:
        CodexConnectionError: Runtime configuration or packaged instructions are invalid.
        OSError: Packaged play instructions cannot be read.
        UnicodeError: Packaged play instructions are not UTF-8.
    """
    return {
        **_thread_params(configuration, selection, server_config, settings),
        **service_tier_params(service_tier),
        "projectId": configuration.project_id,
        "ephemeral": False,
    }


def thread_resume_params(
    thread_id: str,
    configuration: "ThreadConfiguration",
    selection: "ModelSelection",
    server_config: "JsonValue",
    *,
    settings: "ExecutionSettings",
    service_tier: str | None = None,
) -> "JsonObject":
    """Build an ID-based resume request with current settings and no history hydration.

    Args:
        thread_id: Saved server identity; no rollout path or reconstructed history is used.
        configuration: Existing workspace and current application-owned MCP endpoint.
            Project assignment is checked in the response, not changed by this request.
        selection: Confirmed model and effort captured for this preparation.
        server_config: Complete config/read response for the existing workspace.
        settings: Execution options captured before preparation began.
        service_tier: Selected speed's wire value, if explicitly supplied.

    Returns:
        Parameters for thread/resume with excludeTurns enabled. The caller owns
        prior subscription cleanup, resource binding and response validation.

    Raises:
        CodexConnectionError: The identity, runtime config or packaged instructions are invalid.
        OSError: Packaged play instructions cannot be read.
        UnicodeError: Packaged play instructions are not UTF-8.
    """
    return {
        **_thread_params(configuration, selection, server_config, settings),
        **service_tier_params(service_tier),
        "threadId": _text(thread_id),
        "excludeTurns": True,
    }


def _thread_params(
    configuration: "ThreadConfiguration",
    selection: "ModelSelection",
    server_config: "JsonValue",
    settings: "ExecutionSettings",
) -> "JsonObject":
    servers = _object(_object(_object(server_config).get("config")).get("mcp_servers", {}))
    config: JsonObject = {}
    for name in servers:
        key = name if name.replace("_", "").isalnum() else json.dumps(name)
        config[f"mcp_servers.{key}.enabled"] = False
    config.update(configuration.mcp_config)
    config.update(config_overrides(settings))
    config["model_reasoning_effort"] = selection.effort
    config["model_reasoning_summary"] = "detailed"
    instructions = read_play_instructions()
    if not instructions.strip():
        raise CodexConnectionError("共通指示が空")
    if configuration.macro_skill is not None:
        path = str(configuration.macro_skill)
        skills = _object(server_config).get("config")
        existing = skills.get("skills") if isinstance(skills, dict) else None
        entries = existing.get("config") if isinstance(existing, dict) else None
        kept: list[JsonValue] = []
        if isinstance(entries, list):
            kept.extend(
                item for item in entries if not isinstance(item, dict) or item.get("path") != path
            )
        kept.append({"path": path, "enabled": configuration.macros})
        config["skills.config"] = kept
    if configuration.macros:
        instructions += (
            "\n\n## Pythonマクロ\n"
            "Pythonマクロの作成・修正時は `gigas-macro` スキルを参照する。"
            "作業フォルダーに保存し、ゲームでの実行には `run_macro` を使う。\n"
            "- 同じ判断や入力を繰り返すときは、今後の利用頻度と作成・検証の手間を考えて"
            "マクロ化を検討する。画面に応じた分岐や精密な入力にも使える。\n"
            "- 既存のマクロを再利用し、実行条件が変わったときや同じ手動対応が続くときは"
            "修正や組み合わせを検討する。\n"
            "- 画面から確実に判断できる一連の処理をまとめ、未知の状態や依頼の範囲を"
            "超える操作の前で止めて判断をエージェントに戻す。\n"
        )
    cwd = str(configuration.cwd)
    return {
        "cwd": cwd,
        "model": selection.model,
        "developerInstructions": instructions,
        "sandbox": "workspace-write",
        "approvalPolicy": "on-request",
        "approvalsReviewer": settings.approvals_reviewer,
        "config": config,
        "runtimeWorkspaceRoots": [cwd],
    }


def validate_thread(
    result: "JsonValue",
    configuration: "ThreadConfiguration",
    selection: "ModelSelection",
    *,
    settings: "ExecutionSettings",
    expected_thread_id: str | None = None,
    service_tier: str | None = None,
    server_config: "JsonValue" = None,
) -> str:
    """Return the thread ID after confirming the requested execution boundaries.

    Args:
        result: Complete thread/start or thread/resume response.
        configuration: Workspace and Project assignment used to construct the request.
        selection: Model selection submitted with the request.
        settings: The same immutable options used to construct the request.
        expected_thread_id: Required identity for resume; None accepts the new ID from start.
        service_tier: Explicit speed to verify in the response.
        server_config: Workspace config/read response used for preparation, if available.

    Returns:
        Confirmed thread identity, without adopting execution state.

    Raises:
        CodexConnectionError: The response omits or changes the requested settings.
    """
    response = _object(result)
    if service_tier is not None:
        reported_tier = response.get("serviceTier")
        if reported_tier != service_tier and not (
            service_tier == "default"
            and "serviceTier" in response
            and reported_tier is None
            and _fast_mode_disabled(server_config)
        ):
            raise CodexConnectionError(
                "Codexの実行速度が要求と一致しません。速度を選び直してください"
            )
    thread = _object(response.get("thread"))
    sandbox = _object(response.get("sandbox"))
    expected_sandbox: JsonObject = {
        "type": "workspaceWrite",
        "writableRoots": [],
        "networkAccess": False,
        "excludeTmpdirEnvVar": True,
        "excludeSlashTmp": True,
    }
    if (
        "projectId" not in thread
        or thread.get("projectId") != configuration.project_id
        or (expected_thread_id is not None and thread.get("id") != expected_thread_id)
        or response.get("approvalPolicy") != "on-request"
        or response.get("approvalsReviewer") != settings.approvals_reviewer
        or response.get("model") != selection.model
        or response.get("reasoningEffort") != selection.effort
        or response.get("cwd") != str(configuration.cwd)
        or response.get("runtimeWorkspaceRoots") != [str(configuration.cwd)]
        or any(sandbox.get(key) != value for key, value in expected_sandbox.items())
    ):
        raise CodexConnectionError("Codexの実行設定が要求と不一致")
    return _text(thread.get("id"))


def _fast_mode_disabled(server_config: "JsonValue") -> bool:
    # App Server reports a null effective tier for Standard when Fast mode is disabled.
    config = server_config.get("config") if isinstance(server_config, dict) else None
    features = config.get("features") if isinstance(config, dict) else None
    return isinstance(features, dict) and features.get("fast_mode") is False


def service_tier_params(service_tier: str | None) -> "JsonObject":
    """Omit the speed override when the caller has no explicit choice."""
    return {} if service_tier is None else {"serviceTier": service_tier}


def turn_start_params(
    thread_id: str, prompt: str, selection: "ModelSelection", *, service_tier: str | None = None
) -> "JsonObject":
    """Build turn/start input for both ordinary and additional messages.

    The server chooses whether to start a turn or intervene in the current one.
    The caller owns admission and validates nonempty user input before preparation.
    """
    return {
        **service_tier_params(service_tier),
        "threadId": thread_id,
        "input": [{"type": "text", "text": prompt}],
        "model": selection.model,
        "effort": selection.effort,
        "summary": "detailed",
    }


def turn_id(result: "JsonValue") -> str:
    """Return the accepted turn ID without adopting the response's execution status.

    Raises:
        CodexConnectionError: The turn/start response does not contain a turn ID.
    """
    return _text(_object(_object(result).get("turn")).get("id"))


def turn_notification(params: "JsonObject") -> "tuple[str, JsonValue]":
    """Return a turn notification's identity and reported status for display.

    Raises:
        CodexConnectionError: The notification does not contain a turn ID.
    """
    turn = _object(params.get("turn"))
    return _text(turn.get("id")), turn.get("status")


def goal_params(
    thread_id: str,
    *,
    objective: str | None = None,
    status: Literal["active", "paused"] | None = None,
) -> "JsonObject":
    """Build a user Goal mutation without rewriting omitted objective or budget.

    Creation supplies objective and active status; editing supplies only objective.
    Resume and explicit stop supply active and paused respectively. Goal removal
    uses the same thread/origin parameters without objective or status.
    """
    params: JsonObject = {"threadId": thread_id, "origin": "user"}
    if objective is not None:
        params["objective"] = objective
    if status is not None:
        params["status"] = status
    return params


def goal_state(value: "JsonValue") -> GoalState | None:
    """Decode the server's Goal without deriving limits or changing execution.

    Args:
        value: A public Goal object, or None for a missing or removed Goal.

    Returns:
        Immutable objective, status, usage and nullable budget exactly as reported.

    Raises:
        CodexConnectionError: The Goal has invalid public fields.
    """
    if value is None:
        return None
    data = _object(value)
    reported_status = data.get("status")
    if not isinstance(reported_status, str):
        raise CodexConnectionError("目標の応答形式が不正")
    match reported_status:
        case (
            "active" | "paused" | "blocked" | "usageLimited" | "budgetLimited" | "complete"
        ) as status:
            pass
        case _:
            raise CodexConnectionError("目標の応答形式が不正")
    tokens, seconds, budget = (
        data.get("tokensUsed"),
        data.get("timeUsedSeconds"),
        data.get("tokenBudget"),
    )
    if (
        type(tokens) is not int
        or type(seconds) is not int
        or (budget is not None and type(budget) is not int)
    ):
        raise CodexConnectionError("目標の利用量・予算が不正")
    return GoalState(_text(data.get("objective")), status, tokens, seconds, budget)


def goal_set_result(result: "JsonValue") -> GoalState:
    """Return the set response's reported Goal without changing a local snapshot.

    Raises:
        CodexConnectionError: The response does not contain a valid Goal.
    """
    goal = goal_state(_object(result).get("goal"))
    if goal is None:
        raise CodexConnectionError("目標の変更結果にGoalがありません")
    return goal


def goal_clear_result(result: "JsonValue") -> bool:
    """Return whether clear deleted a Goal; false does not promise a notification.

    Raises:
        CodexConnectionError: The response omits the boolean deletion result.
    """
    cleared = _object(result).get("cleared")
    if not isinstance(cleared, bool):
        raise CodexConnectionError("目標の削除結果の形式が不正")
    return cleared
