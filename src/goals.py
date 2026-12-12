"""Session-local schedules and optional roles. The desktop owns the clock and queue."""
from __future__ import annotations

import copy
import math
import re
import uuid


def _text(value, maximum, label):
    if not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > maximum:
        raise ValueError(f"{label}须为 1–{maximum} 个字符。")
    return value.strip()


def _time(value):
    if type(value) not in (int, float) or not 0 < value < 253402300800:
        raise ValueError("请提供有效的时间，单位为 Unix 秒。")
    return value


def _goal_fields(data):
    interval = data.get("interval_minutes", 0)
    maximum = data.get("max_runs", 1)
    mode = data.get("mode", "remind")
    if type(interval) is not int or not 0 <= interval <= 525600:
        raise ValueError("间隔须为 0（单次）或 1–525600 分钟。")
    if type(maximum) is not int or not 1 <= maximum <= 1000 or (not interval and maximum != 1):
        raise ValueError("单次目标只能触发一次，周期目标最多触发 1000 次。")
    if mode not in ("remind", "auto"):
        raise ValueError("无效的目标触发方式。")
    return dict(title=_text(data.get("title"), 500, "目标"),
                stop_condition=_text(data.get("stop_condition"), 500, "停止条件"),
                due_at=_time(data.get("due_at")), interval_minutes=interval, max_runs=maximum, mode=mode)


def _role_fields(data):
    return dict(name=_text(data.get("name"), 60, "角色名称"), prompt=_text(data.get("prompt"), 4000, "角色提示"))


def _find(items, identifier):
    for item in items:
        if item["id"] == identifier:
            return item
    raise ValueError("找不到该会话的目标或角色，请刷新。")


def _due(goal, now):
    return goal["status"] == "active" and goal["next_at"] is not None and goal["next_at"] <= now


def _advance(goal, now, command_id=""):
    if not _due(goal, now) or goal["runs"] >= goal["max_runs"]:
        raise ValueError("此目标未到期或已结束。")
    goal["runs"] += 1
    goal["last_command_id"] = command_id
    if goal["runs"] == goal["max_runs"]:
        goal["next_at"] = None
        if not command_id:
            goal.update(status="completed", stop_reason="limit")
    else:
        # Coalesce missed periods into one check, preserving the original cadence.
        interval = goal["interval_minutes"] * 60
        goal["next_at"] += (math.floor((now - goal["next_at"]) / interval) + 1) * interval


class SessionAssistant:
    def __init__(self):
        self.goals = []
        self.roles = []
        self.role_id = ""

    def snapshot(self):
        return {"goals": self.goals, "roles": self.roles, "role_id": self.role_id}

    @classmethod
    def load(cls, data, inputs):
        result = cls()
        if not isinstance(data, dict):
            raise ValueError("会话目标或角色记录损坏。")
        receipts = {item["id"]: item for item in inputs}
        for name, target in (("goals", result.goals), ("roles", result.roles)):
            rows = data.get(name, [])
            if not isinstance(rows, list):
                raise ValueError("会话目标或角色列表损坏。")
            seen = set()
            for row in rows:
                if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                        or not re.fullmatch("[0-9a-f]{32}", row["id"]) or row["id"] in seen):
                    raise ValueError("会话目标或角色编号损坏。")
                identifier = row["id"]
                seen.add(identifier)
                if name == "roles":
                    target.append(dict(id=identifier, **_role_fields(row)))
                    continue
                goal = dict(id=identifier, **_goal_fields(row))
                count, status, last = row.get("runs"), row.get("status"), row.get("last_command_id")
                if (type(count) is not int or not 0 <= count <= goal["max_runs"]
                        or status not in ("active", "paused", "completed") or not isinstance(last, str)
                        or (last and (last != f"goal_{identifier}_{count}"
                                      or receipts.get(last, {}).get("goal_id") != identifier))):
                    raise ValueError("目标排期与执行回执不符。")
                next_at = None if status == "completed" or count == goal["max_runs"] else _time(row.get("next_at"))
                if ((goal["mode"] == "auto" and count and not last)
                        or (next_at is not None and next_at < goal["due_at"] + count * goal["interval_minutes"] * 60)):
                    raise ValueError("目标排期与已触发次数不符。")
                target.append(dict(goal, runs=count, status=status, last_command_id=last,
                                   next_at=next_at, stop_reason=row.get("stop_reason", "")))
        if data.get("role_id"):
            result.role_id = _find(result.roles, data["role_id"])["id"]
        for item in inputs:
            if "goal_id" in item and item["status"] in ("received", "queued", "running"):
                parent = _find(result.goals, item["goal_id"])
                if parent["last_command_id"] != item["id"] or item.get("delivery") == "steer":
                    raise ValueError("目标与待执行输入不一致。")
        return result

    def role_prompt(self, config):
        if not self.role_id or not config.get("roles_enabled"):
            return ""
        role = _find(self.roles, self.role_id)
        return f"{role['name']}\n{role['prompt']}"

    def view(self, config, inputs, now, *, changed=False):
        enabled = bool(config.get("goals_enabled"))
        roles = bool(config.get("roles_enabled"))
        result = dict(goals_enabled=enabled, roles_enabled=roles, changed=changed,
                      roles=copy.deepcopy(self.roles) if roles else [], role_id=self.role_id if roles else "", goals=[])
        if enabled and self.goals:
            statuses = {item["id"]: item["status"] for item in inputs}
            for goal in self.goals:
                status = statuses.get(goal["last_command_id"], "acknowledged" if goal["runs"] else "")
                due = _due(goal, now) and status not in ("queued", "received", "running")
                result["goals"].append(dict(goal, due=due, last_status=status))
        return result

    def change(self, method, params, now):
        fields = {
            "goals_create": {"title", "stop_condition", "due_at", "interval_minutes", "max_runs", "mode"},
            "goals_update": {"id", "action"}, "roles_save": {"id", "name", "prompt"},
            "roles_select": {"id"}, "roles_delete": {"id"},
        }
        if method not in fields or set(params) - fields[method] - {"session_id"}:
            raise ValueError("不支持的目标或角色操作。")
        identifier = params.get("id")
        if method == "goals_create":
            goal = _goal_fields(params)
            self.goals.append(dict(goal, id=uuid.uuid4().hex, status="active", runs=0,
                                   next_at=goal["due_at"], last_command_id="", stop_reason=""))
        elif method == "goals_update":
            goal = _find(self.goals, identifier)
            action = params.get("action")
            if action == "delete":
                self.goals.remove(goal)
            elif action == "ack" and goal["mode"] == "remind":
                _advance(goal, now)
            elif action == "pause" and goal["status"] == "active":
                goal.update(status="paused", stop_reason="manual")
            elif action == "resume" and goal["status"] == "paused":
                goal.update(status="active", stop_reason="")
            elif action == "complete" and goal["status"] != "completed":
                goal.update(status="completed", stop_reason="manual", next_at=None)
            else:
                raise ValueError("当前目标状态不支持此操作。")
        elif method == "roles_save":
            fields = _role_fields(params)
            if "id" in params:
                _find(self.roles, identifier).update(fields)
            else:
                identifier = uuid.uuid4().hex
                self.roles.append(dict(fields, id=identifier))
            self.role_id = identifier
        elif method == "roles_select":
            self.role_id = "" if identifier == "" else _find(self.roles, identifier)["id"]
        else:
            self.roles.remove(_find(self.roles, identifier))
            if identifier == self.role_id:
                self.role_id = ""

    def due_goal(self, now, identifier=None):
        if identifier is not None:
            goal = _find(self.goals, identifier)
            if not _due(goal, now):
                raise ValueError("目标尚未到期。")
            return goal
        return min((g for g in self.goals if g["mode"] == "auto" and _due(g, now)),
                   key=lambda g: g["next_at"], default=None)

    def admit(self, identifier, now):
        goal = _find(self.goals, identifier)
        command_id = f"goal_{identifier}_{goal['runs'] + 1}"
        _advance(goal, now, command_id)
        prompt = (f"会话目标（第 {goal['runs']}/{goal['max_runs']} 次）\n{goal['title']}\n"
                  f"停止条件\n{goal['stop_condition']}\n"
                  "先核验停止条件，满足后停止工作。只在本次请求范围内处理，不得对外发送消息、发布或支付。"
                  "需要额外授权时请等待用户确认。\n"
                  f"仅当已验证停止条件成立时，用 update_plan 将步骤 {command_id} 标为 completed，"
                  "evidence 必须引用本次检查的成功工具回执。")
        return {"command_id": command_id, "prompt": prompt}

    def may_run(self, item, config):
        if not item.get("goal_id"):
            return True
        return config.get("goals_enabled") and any(
            goal["status"] == "active" and goal["last_command_id"] == item["id"]
            and goal["id"] == item["goal_id"] for goal in self.goals)

    def settle(self, item, confirmed=False):
        if not item.get("goal_id"):
            return
        goal = _find(self.goals, item["goal_id"])
        if confirmed and item["status"] == "completed":
            goal.update(status="completed", stop_reason="condition", next_at=None)
        elif goal["runs"] == goal["max_runs"]:
            goal.update(status="completed", stop_reason="limit")
        elif item["status"] != "completed":
            goal.update(status="paused", stop_reason=item["status"])
