"""API Key 热更新策略（对齐 PPT-Agent 的 apikey_updater）。

主节点定时从内网服务拉取 Key，成功后：
1. 更新 backend 进程内 MODELS 注册表（下一次激活的会话使用新 Key）；
2. 写 backend 自身凭据/settings 文件（CLI 注入路径）；
3. 经池容器控制端点 ``/apikey`` 推送到所有预暖容器，容器内 oh 进程不重启，
   由 OpenHarness 客户端的 ``api_key_resolver`` 在每次请求前重读凭据文件。

失败时按 base_retry → 2× → 4× … 指数退避，封顶为成功刷新间隔，成功后重置。
每轮直接覆盖写盘，不做内存缓存比对（与 PPT-Agent 行为一致）。

与 PPT-Agent 的差异：本项目是预暖池架构，凭据文件不共享宿主机目录，
因此改为 backend 统一拉取并推送，而不是各容器共享 bind mount。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

# 内网服务的报文格式（沿用 PPT-Agent 抓包约定）
_BOUNDARY = "--0110000010111000001101001"
_FIELD_NAME = "_REQ_MESSAGE_LINE"
_REQ_HEAD = {"TRANS_PROCESS": "1", "_TRAN_ID": "1"}
_REQ_BODY = {"param": {"sceneCode": "P2024146"}}

_STATUS: dict[str, Any] = {
    "enabled": False,
    "primary": False,
    "service_url": "",
    "last_success_at": None,
    "last_error": None,
    "consecutive_failures": 0,
    "last_key_prefix": "",
    "last_models": [],
    "last_pushed_slots": [],
}


def _mask(key: str) -> str:
    """日志/状态接口用的 Key 展示：只保留前缀，空 Key 显示 (empty)。"""
    return f"{key[:8]}..." if key else "(empty)"


def _build_payload() -> str:
    message = json.dumps(
        {"REQ_HEAD": _REQ_HEAD, "REQ_BODY": _REQ_BODY},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return (
        f"{_BOUNDARY}\r\n"
        f'Content-Disposition: form-data; name="{_FIELD_NAME}"\r\n\r\n'
        f"{message}\r\n"
        f"{_BOUNDARY}--\r\n"
    )


def _headers() -> dict[str, str]:
    headers = {
        "Accept": "*/*",
        "User-Agent": "PostmanRuntime/7.0.0",
        "content-type": f"multipart/form-data; boundary={_BOUNDARY}",
    }
    token = settings.apikey_auth_token
    if token:
        headers["Authorization"] = f"Bearer {token.get_secret_value()}"
    return headers


async def fetch_api_key() -> str | None:
    """从内网服务拉取 Key；成功返回字符串，失败返回 None（永不抛异常）。"""
    url = settings.apikey_service_url.strip()
    if not url:
        logger.error("API_KEY_SERVICE_URL 未配置，无法拉取 API Key")
        return None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                url, content=_build_payload().encode("utf-8"), headers=_headers()
            )
            response.raise_for_status()
            data = response.json()
        rsp_head = data.get("RSP_HEAD") or {}
        if str(rsp_head.get("TRAN_SUCCESS", "1")) != "1":
            logger.error("API Key 服务返回失败: %s", rsp_head)
            return None
        key = ((data.get("RSP_BODY") or {}).get("result") or {}).get("apikey")
        if not key:
            logger.error("API Key 服务响应缺少 apikey 字段")
            return None
        return str(key)
    except Exception as exc:
        logger.error("拉取 API Key 失败: %s", exc)
        return None


def _write_atomic(path: Path, text: str) -> None:
    """同目录临时文件 + fsync + os.replace，避免读者看到半截 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _write_credentials(path: Path, api_key: str) -> bool:
    """更新凭据文件中的全部 api_key 条目，保留其它字段。"""
    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError):
            logger.warning("凭据文件不可读，将重建: %s", path)
    for name, entry in data.items():
        if isinstance(entry, dict) and "api_key" in entry:
            entry["api_key"] = api_key
    data.setdefault("openai", {})["api_key"] = api_key
    try:
        _write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return True
    except Exception as exc:
        logger.error("写入凭据文件失败 %s: %s", path, exc)
        return False


def apply_local(api_key: str) -> dict[str, bool]:
    """写 backend 自身配置（CLI spawn 路径）；失败只告警，不影响容器推送。"""
    config_dir = settings.global_settings_path.parent
    cred_path = config_dir / "credentials.json"
    result = {
        "credentials": _write_credentials(cred_path, api_key),
        "settings": False,
    }
    try:
        cfg: dict[str, Any] = {}
        if settings.global_settings_path.exists():
            loaded = json.loads(settings.global_settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = loaded
        cfg["api_key"] = api_key
        _write_atomic(settings.global_settings_path, json.dumps(cfg, ensure_ascii=False, indent=2))
        result["settings"] = True
    except Exception as exc:
        logger.warning("更新 backend 全局 settings.json 失败: %s", exc)
    return result


def _safe_service_url() -> str:
    """状态接口只回传端点主干，去掉可能携带令牌的 query/userinfo。"""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(settings.apikey_service_url)
    host = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def get_status() -> dict[str, Any]:
    """只读状态视图：Key 只暴露前缀，绝不回传明文。"""
    return {
        **_STATUS,
        "enabled": settings.apikey_hot_update_enabled,
        "primary": settings.apikey_primary,
        "service_url": _safe_service_url(),
        "update_interval": settings.apikey_update_interval,
        "retry_interval": settings.apikey_retry_interval,
        "models": settings.apikey_target_names(),
    }


async def apply_api_key(api_key: str) -> bool:
    """应用已拉到的 Key：进程内注册表 → 本地文件 → 全部池容器。"""
    if not api_key:
        return False
    models = settings.apikey_target_names()
    changed = settings.apply_api_key(api_key, models)

    await asyncio.to_thread(apply_local, api_key)

    pushed: dict[str, Any] = {"succeeded": [], "failed": []}
    try:
        from app.pool.manager import get_warm_pool

        pool = await get_warm_pool()
        pushed = await pool.push_api_key(api_key, models)
    except Exception as exc:
        logger.error("推送 API Key 到池容器失败: %s", exc)

    ok = not pushed["failed"] and (bool(changed) or not models)
    if ok:
        _STATUS.update(
            last_success_at=time.time(),
            last_error=None,
            consecutive_failures=0,
            last_key_prefix=_mask(api_key),
            last_models=models,
            last_pushed_slots=pushed["succeeded"],
        )
        logger.info(
            "API Key 已热更新：%s → %s，推送槽位 %d 个",
            _mask(api_key), ",".join(models) or "(未配置模型)",
            len(pushed["succeeded"]),
        )
    else:
        _STATUS["consecutive_failures"] += 1
        _STATUS["last_error"] = (
            f"部分槽位推送失败: {', '.join(pushed['failed'])}"
            if pushed["failed"]
            else "进程内注册表未更新"
        )
    return ok


async def update_apikey() -> bool:
    """拉取 Key 并应用；供定时任务与手动刷新接口共用。"""
    api_key = await fetch_api_key()
    if not api_key:
        _STATUS["consecutive_failures"] += 1
        _STATUS["last_error"] = "拉取 API Key 失败"
        return False
    return await apply_api_key(api_key)


async def periodic_apikey_updater() -> None:
    """主节点后台循环：成功按固定间隔，失败指数退避（封顶为成功间隔）。"""
    if not settings.apikey_primary:
        logger.info("当前实例非 API Key 主节点，跳过拉取任务")
        return
    interval = max(60, settings.apikey_update_interval)
    base_retry = min(max(5, settings.apikey_retry_interval), interval)
    logger.info(
        "API Key 热更新已启动：间隔=%ds，失败重试=%ds（指数退避，封顶 %ds）",
        interval, base_retry, interval,
    )
    retry_delay = base_retry
    while True:
        try:
            ok = await update_apikey()
        except asyncio.CancelledError:
            logger.info("API Key 热更新任务已取消")
            return
        except Exception as exc:
            logger.error("API Key 热更新异常: %s", exc)
            ok = False
        if ok:
            delay, retry_delay = interval, base_retry
        else:
            delay, retry_delay = retry_delay, min(retry_delay * 2, interval)
            logger.warning("API Key 更新失败，%ds 后重试（退避上限 %ds）", delay, retry_delay)
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            logger.info("API Key 热更新任务已取消")
            return
