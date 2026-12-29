"""配置导入导出：场景预设、定时任务与偏好设置（不包含显示器配对凭据）。

导出文件为 JSON，可跨机器迁移或备份；导入时校验字段合法性，
恢复预设与定时任务并合并白名单内的偏好设置，不触碰设备加密凭据。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import automation as AUTO
from .credentials import load_settings, save_settings

CONFIG_KIND = "gpro-copilot-config"
CONFIG_VERSION = 1

# 允许导入/导出的偏好设置键（不含凭据、运行时会话与日志）
EXPORT_SETTING_KEYS = (
    "theme", "minimize_to_tray", "autostart", "restore_on_connect",
    "display_mode", "auto_switch_windows_hdr", "hdr_dimming_link",
    "hdr_dimming_level", "sdr_dimming_level", "sync_displays",
    "sync_vrr_switches", "active_profile_name",
    "screen_off_auto_wake", "screen_off_auto_minutes",
)
_INT_SETTING_KEYS = {"hdr_dimming_level", "sdr_dimming_level"}
_BOOL_SETTING_KEYS = {
    "minimize_to_tray", "autostart", "restore_on_connect",
    "auto_switch_windows_hdr", "hdr_dimming_link", "sync_displays",
    "sync_vrr_switches", "screen_off_auto_wake",
}
_ENUM_SETTING_KEYS = {
    "theme": {"system", "light", "dark"},
    "display_mode": {"auto", "laptop", "desktop"},
}


def build_export() -> dict[str, Any]:
    """组装当前配置快照。"""
    settings = load_settings()
    exported_settings = {k: settings[k] for k in EXPORT_SETTING_KEYS if k in settings}
    return {
        "kind": CONFIG_KIND,
        "version": CONFIG_VERSION,
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "profiles": [asdict(p) for p in AUTO.load_profiles()],
        "rules": [asdict(r) for r in AUTO.load_rules()],
        "settings": exported_settings,
    }


def export_to_file(path: str | Path) -> dict[str, Any]:
    data = build_export()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return data


def read_config(path: str | Path) -> dict[str, Any]:
    """读取并校验配置文件，非法时抛出 ValueError（中文原因）。"""
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"无法读取配置文件：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"配置文件不是有效的 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("配置文件格式不正确：顶层应为 JSON 对象")
    if raw.get("kind") != CONFIG_KIND:
        raise ValueError("不是 GPro Copilot 的配置文件（缺少标识）")
    version = raw.get("version", 0)
    if not isinstance(version, int) or version > CONFIG_VERSION:
        raise ValueError(f"配置文件版本过新（{version}），当前程序仅支持版本 {CONFIG_VERSION}")
    if not isinstance(raw.get("profiles", []), list) or not isinstance(raw.get("rules", []), list):
        raise ValueError("配置文件损坏：profiles / rules 应为数组")
    if not isinstance(raw.get("settings", {}), dict):
        raise ValueError("配置文件损坏：settings 应为对象")
    return raw


def _clean_profiles(items: list[Any]) -> tuple[list[AUTO.Profile], list[str]]:
    out: list[AUTO.Profile] = []
    by_name: dict[str, AUTO.Profile] = {}
    skipped: list[str] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            skipped.append(f"第 {i + 1} 个预设格式无效")
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            skipped.append(f"第 {i + 1} 个预设缺少名称")
            continue
        values = item.get("values")
        if not isinstance(values, dict):
            values = {}
        cleaned_values: dict[str, Any] = {}
        for k, v in values.items():
            if not isinstance(k, str) or v is None:
                continue
            if isinstance(v, bool) or isinstance(v, (int, float)):
                cleaned_values[k] = v if isinstance(v, bool) else int(v)
        schedule = item.get("schedule")
        if schedule is not None and not AUTO.valid_hhmm(str(schedule)):
            schedule = None
        prof = AUTO.Profile(
            name=name,
            schedule=str(schedule) if schedule else None,
            enabled=bool(item.get("enabled", True)),
            values=cleaned_values,
            apply_audio=bool(item.get("apply_audio", False)),
            apply_light=bool(item.get("apply_light", False)),
        )
        by_name[name] = prof
    out = list(by_name.values())
    return out, skipped


def _clean_rules(items: list[Any]) -> tuple[list[AUTO.ScheduleRule], list[str]]:
    out: list[AUTO.ScheduleRule] = []
    seen_ids: set[str] = set()
    skipped: list[str] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            skipped.append(f"第 {i + 1} 条定时任务格式无效")
            continue
        start, end = str(item.get("start", "")), str(item.get("end", ""))
        if not AUTO.valid_hhmm(start) or not AUTO.valid_hhmm(end) or start == end:
            skipped.append(f"定时任务「{item.get('profile_name', '')}」时间段无效（{start}–{end}）")
            continue
        rid = str(item.get("id") or "").strip() or f"imp{i}"
        while rid in seen_ids:
            rid += "x"
        seen_ids.add(rid)
        out.append(AUTO.ScheduleRule(
            id=rid,
            profile_name=str(item.get("profile_name", "")),
            start=start,
            end=end,
            enabled=bool(item.get("enabled", True)),
        ))
    return AUTO.sort_rules(out), skipped


def _clean_settings(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in EXPORT_SETTING_KEYS:
        if key not in raw:
            continue
        val = raw[key]
        if key in _BOOL_SETTING_KEYS:
            if isinstance(val, bool):
                out[key] = val
        elif key in _INT_SETTING_KEYS:
            if isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= 4:
                out[key] = val
        elif key == "screen_off_auto_minutes":
            if isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= 1440:
                out[key] = val
        elif key in _ENUM_SETTING_KEYS:
            if isinstance(val, str) and val in _ENUM_SETTING_KEYS[key]:
                out[key] = val
        elif key == "active_profile_name":
            if isinstance(val, str):
                out[key] = val
        else:
            out[key] = val
    return out


def apply_import(raw: dict[str, Any]) -> dict[str, Any]:
    """导入配置：替换预设与定时任务，合并偏好设置，并重置调度会话。

    不触碰显示器配对凭据；返回导入摘要供界面提示。
    """
    profiles, skipped_p = _clean_profiles(raw.get("profiles", []))
    rules, skipped_r = _clean_rules(raw.get("rules", []))
    settings_in = _clean_settings(raw.get("settings", {}) or {})

    # 定时任务引用了不存在的预设时保留但在摘要中提示
    names = {p.name for p in profiles}
    dangling = [f"{r.start}–{r.end} → {r.profile_name or '未选择预设'}"
                for r in rules if r.profile_name and r.profile_name not in names]

    AUTO.save_profiles(profiles)
    AUTO.save_rules(rules, None)  # 重置会话，下一轮 tick 按新规则重新判断
    if settings_in:
        current = load_settings()
        current.update(settings_in)
        save_settings(current)
    return {
        "profiles": len(profiles),
        "rules": len(rules),
        "settings": len(settings_in),
        "skipped": skipped_p + skipped_r,
        "dangling_rules": dangling,
        "profile_names": [p.name for p in profiles],
    }
