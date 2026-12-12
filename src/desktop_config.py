"""Desktop-only limits and profile overrides. CLI configuration keeps its own precedence."""
from dataclasses import asdict
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from .compaction import CompactionConfig
from .interfaces import CustomToolConfig, ImageGenerationConfig, WebInterfaceConfig
from .memory_inject import MemoryConfig
from .security import DEFAULT_ENV_PASSTHROUGH
from .skills import SkillConfig
from .tool_registry import BUILTIN_TOOL_SPECS


def _text(value):
    return isinstance(value, str) and "\x00" not in value


def _strings(value):
    return isinstance(value, list) and all(_text(v) and v.strip() for v in value)


def _number(value, minimum=0):
    return type(value) in (int, float) and minimum <= value <= 2**53 - 1 and math.isfinite(value)


def _check_section(name, data, defaults, *, positive=(), extra=()):
    """Reject unconsumed fields and coercions such as the string 'false' becoming True."""
    if not isinstance(data, dict):
        raise ValueError(f"{name} 须为配置对象。")
    if data.keys() - defaults.keys() - set(extra):
        raise ValueError(f"{name} 包含不支持的设置。")
    for key, value in data.items():
        if key in extra:
            continue
        default = defaults[key]
        if isinstance(default, list):
            valid = _strings(value)
        elif type(default) is float:
            valid = _number(value) and (value > 0 or key not in positive)
        elif type(default) is int:
            valid = type(value) is int and _number(value, int(key in positive))
        elif isinstance(default, str):
            valid = _text(value)
        else:
            valid = type(value) is type(default)
        if not valid:
            raise ValueError(f"{name}.{key} 的类型或数值范围不正确。")


def _check_url(value, label):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme in ("https", "http") and parsed.hostname and parsed.port != 0
                and parsed.username is None and parsed.password is None and not parsed.fragment
                and not parsed.query and "\\" not in value and not re.search(r"\s", value)):
            return
    except ValueError:
        pass
    raise ValueError(f"{label} 须为不含凭据、查询参数或片段的 HTTP(S) 地址。")


def _validate_interfaces(data):
    _check_section("interfaces", data, {"plugins": []}, extra=("web", "skills", "image_generation", "custom_tools"))
    web = data.get("web", {})
    _check_section("interfaces.web", web, asdict(WebInterfaceConfig()), positive=("timeout_seconds",))
    if not 1000 <= web.get("max_chars", 12000) <= 50000 or not 1 <= web.get("search_max_results", 6) <= 10:
        raise ValueError("网页读取须为 1000–50000 字符，搜索结果须为 1–10 条。")
    if web.get("search_provider", "auto") not in ("auto", "bing", "deepseek", "duckduckgo"):
        raise ValueError("搜索来源无效。")
    if not web.get("allowed_domains", ["*"]):
        raise ValueError("域名列表不可为空，允许所有域名请使用 *。")
    if "deepseek_base_url" in web:
        _check_url(web["deepseek_base_url"], "DeepSeek 搜索端点")
    _check_section("interfaces.skills", data.get("skills", {}), asdict(SkillConfig()),
                   positive=("max_list_chars", "max_body_chars"))
    image = data.get("image_generation", {})
    _check_section("interfaces.image_generation", image, asdict(ImageGenerationConfig()), positive=("timeout_seconds",))
    provider = image.get("provider", "disabled")
    if provider not in ("disabled", "command", "webhook"):
        raise ValueError("图像接口类型无效。")
    if image.get("webhook_url"):
        _check_url(image["webhook_url"], "图像 webhook")
    if image.get("bearer_token_env") and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", image["bearer_token_env"]):
        raise ValueError("图像认证请填写环境变量名称。")
    if image.get("enabled") and not ImageGenerationConfig.from_config({"interfaces": data}).available():
        raise ValueError("启用图像生成需设置命令参数或 webhook 地址。")

    tools = data.get("custom_tools", [])
    if not isinstance(tools, list):
        raise ValueError("interfaces.custom_tools 须为数组。")
    names = {spec.name for spec in BUILTIN_TOOL_SPECS} | {
        "web_search", "fetch_url", "image_generate", "list_skills", "read_skill", "load_tools", "update_plan"}
    for item in tools:
        _check_section("interfaces.custom_tools", item, {"name": "", "command": [], "description": "",
                       "enabled": True, "timeout_seconds": 120.0}, positive=("timeout_seconds",), extra=("parameters",))
        tool = CustomToolConfig.from_config(item)
        schema = item.get("parameters", {})
        if (not tool.valid_name() or tool.name in names or not tool.command or not isinstance(schema, dict)
                or schema.get("type", "object") != "object" or not isinstance(schema.get("properties", {}), dict)):
            raise ValueError("自定义工具需唯一有效名称、非空命令和对象参数定义。")
        names.add(tool.name)


def validate_desktop_runtime(config):
    profiles = config.get("providers", {})
    if not isinstance(profiles, dict) or not isinstance(config.get("active_provider", ""), str):
        raise ValueError("模型预设设置格式不正确。")
    if config.get("active_provider") and config["active_provider"] not in profiles:
        raise ValueError("所选模型预设不存在。")
    for profile in profiles.values():
        if not isinstance(profile, dict) or "api_key" in profile:
            raise ValueError("桌面模型预设不可包含密钥。")
        if profile.get("base_url"):
            if not _text(profile["base_url"]):
                raise ValueError("模型预设端点须为文本。")
            _check_url(profile["base_url"], "模型预设端点")
    if config.get("base_url"):
        if not _text(config["base_url"]):
            raise ValueError("模型端点须为文本。")
        _check_url(config["base_url"], "模型端点")
    for key in ("max_retries", "max_auto_continues", "max_consecutive_failures", "max_delivery_fix_attempts",
                "max_read_chars"):
        if key not in config or (config[key] is None and key in ("max_auto_continues", "max_consecutive_failures")):
            continue
        if type(config[key]) is not int or not _number(config[key]):
            raise ValueError(f"{key} 须为非负整数。")
    if not _number(config.get("retry_backoff_seconds", 1)):
        raise ValueError("retry_backoff_seconds 须为非负秒数。")
    for key in ("models", "model_preference", "native_tools", "disabled_native_tools"):
        if key in config and not _strings(config[key]):
            raise ValueError(f"{key} 须为非空名称组成的数组。")
    discovery = config.get("model_discovery", {})
    _check_section("model_discovery", discovery, {"enabled": True, "path": "", "timeout_seconds": 20.0},
                   positive=("timeout_seconds",))
    for path in (discovery.get("path"), config.get("api_path")):
        if path and (not _text(path) or not re.fullmatch(r"/(?!/)[^?#\\\s]*", path)):
            raise ValueError("接口路径须以单个 / 开头，不可包含查询参数或片段。")
    _check_section("compaction", config.get("compaction", {}), asdict(CompactionConfig()),
                   positive=("max_item_chars", "max_summary_chars"))
    _check_section("context", config.get("context", {}), {"enabled": True, "files": [], "max_chars": 80000})
    _check_section("memory", config.get("memory", {}), asdict(MemoryConfig()))
    _check_section("tool_protocol", config.get("tool_protocol", {}),
                   {"allow_legacy_tags": False, "require_final_response": True})
    _validate_interfaces(config.get("interfaces", {}))
    security = config.get("security", {})
    _check_section("security", security, {"allow_sensitive_paths": False, "bash_policy": "safe",
                   "approval_mode": "request_all", "bash_timeout_seconds": 120.0,
                   "max_bash_output_chars": 80000, "env_passthrough": []},
                   positive=("bash_timeout_seconds", "max_bash_output_chars"), extra=("allowed_roots",))
    if security.get("allowed_roots") is not None and not _strings(security["allowed_roots"]):
        raise ValueError("security.allowed_roots 须为路径数组或 null。")
    if security.get("bash_policy", "safe") not in ("safe", "off", "unrestricted"):
        raise ValueError("security.bash_policy 无效。")
    if security.get("approval_mode", "request_all") not in ("auto", "request_all", "approve_all"):
        raise ValueError("security.approval_mode 无效。")
    if security.get("max_bash_output_chars", 80000) > 1_000_000:
        raise ValueError("命令输出预览最多 1000000 字符。")
    if any("=" in key for key in security.get("env_passthrough", [])):
        raise ValueError("请填写环境变量名称，不要填写变量值。")


def desktop_security(config, cwd, *, scheduled=False):
    """A switch to read-only or balanced always drops unrestricted overrides."""
    profile = config["security_profile"]
    policy = dict(config.get("security", {}))
    if scheduled and profile == "open":
        profile = "balanced"
    policy["profile"] = profile
    if profile == "open":
        return policy
    policy.update(approval_mode="request_all", allow_sensitive_paths=False)
    policy["bash_policy"] = "off" if profile == "read-only" or policy.get("bash_policy") == "off" else "safe"
    env = policy.get("env_passthrough", ["*"])
    policy["env_passthrough"] = [name for name in DEFAULT_ENV_PASSTHROUGH if "*" in env or name in env]
    roots = policy.pop("allowed_roots", None)
    if scheduled and config["security_profile"] == "open" and roots is not None:
        # Intersect a deliberately narrowed open profile with the current workspace.
        workspace = Path(cwd).resolve()
        allowed = [(workspace / Path(item).expanduser()).resolve() for item in roots]
        policy["allowed_roots"] = [str(workspace)] if any(workspace.is_relative_to(p) for p in allowed) else [
            str(p) for p in allowed if p.is_relative_to(workspace)]
    return policy
