import asyncio

import httpx

from intel.config import Notifications


async def send_notifications(http: httpx.AsyncClient, config: Notifications, message: str,
                             *, test: bool = False) -> dict:
    channels = {}
    if config.telegram_bot_token and config.telegram_chat_id:
        channels["telegram"] = (f"https://api.telegram.org/bot{config.telegram_bot_token}/sendMessage",
                                {"chat_id": config.telegram_chat_id, "text": message})
    if config.feishu_webhook_url:
        channels["feishu"] = (config.feishu_webhook_url, {"msg_type": "text", "content": {"text": message}})
    if config.dingtalk_webhook_url:
        channels["dingtalk"] = (config.dingtalk_webhook_url, {"msgtype": "text", "text": {"content": message}})
    if config.generic_webhook_url:
        channels["generic"] = (config.generic_webhook_url, {"text": message})

    async def send(channel: str, url: str, body: dict) -> dict:
        try:
            response = await http.post(url, json=body, follow_redirects=False)
            response.raise_for_status()
            payload = response.json() if channel != "generic" else None
            ok = channel == "generic" or isinstance(payload, dict) and (
                (channel == "telegram" and payload.get("ok") is True)
                or (channel == "feishu" and payload.get("code", payload.get("StatusCode")) == 0)
                or (channel == "dingtalk" and payload.get("errcode") == 0)
            )
            detail = "发送成功" if ok else "渠道拒绝消息，请检查配置"
        except httpx.HTTPStatusError as exc:
            ok, detail = False, f"渠道返回 HTTP {exc.response.status_code}"
        except (httpx.RequestError, httpx.InvalidURL, ValueError):
            ok, detail = False, "无法连接渠道或解析响应"
        return {"channel": channel, "ok": ok, "detail": detail}

    if not channels or (not test and not config.enabled):
        return {"ok": False, "results": []}
    results = await asyncio.gather(*(send(channel, *args) for channel, args in channels.items()))
    return {"ok": all(row["ok"] for row in results), "results": results}
