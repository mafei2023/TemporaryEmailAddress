"""临时邮箱 API 的 Tkinter 桌面客户端。"""

from __future__ import annotations

import base64
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from urllib.parse import quote


BASE_URL = os.environ.get("TEMP_MAIL_API_URL", "https://yx.chybenzun.top")
AUTH_SECRET = os.environ.get("TEMP_MAIL_X_AUTH", "Gx7Km9PqR2vT4wZ6")
HTTP_TIMEOUT = 30
DEFAULT_PROXY_ADDRESS = "127.0.0.1:7897"
DEFAULT_AUTO_REFRESH_SECONDS = 10
SETTINGS_PATH = Path(__file__).with_name("mail_api_settings.json")
GENERICAGENT_ROOT = Path(
    os.environ.get("GENERICAGENT_ROOT", r"D:\Test\GenericAgent")
).resolve()
EMAILNATOR_URL = os.environ.get("EMAILNATOR_URL", "https://www.emailnator.com/")
PROVIDER_SELF = "self"
PROVIDER_EMAILNATOR = "emailnator"
EMAILNATOR_OPTIONS = (
    ("plusGmail", "+Gmail（user+tag@gmail.com）"),
    ("dotGmail", ".Gmail（u.s.e.r@gmail.com）"),
    ("googleMail", "GoogleMail（@googlemail.com）"),
    ("domain", "临时域名（非 Gmail）"),
)
# 站点前端把 ADSVPN 等 messageID 渲染成外链广告，不是真实邮件正文。
EMAILNATOR_AD_MESSAGES = {
    "ADSVPN": "https://tools-ai.online",
}

BG = "#F4F3EE"
SURFACE = "#FAFAF7"
SIDEBAR = "#E9EAE4"
TEXT = "#292824"
MUTED = "#706F68"
BORDER = "#D4D5CD"
ACCENT = "#A85036"
ACCENT_HOVER = "#8E422D"
ACCENT_SOFT = "#F1E2DB"
SUCCESS = "#39705A"
DANGER = "#9E403C"


class ApiError(RuntimeError):
    """适合直接展示给用户的 API 错误。"""


def load_settings(path: Path = SETTINGS_PATH) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def save_settings(value: dict[str, object], path: Path = SETTINGS_PATH) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def normalize_proxy_address(value: str) -> str:
    """把 host:port 或带协议的地址转换成 curl 可用的代理 URL。"""
    match = re.fullmatch(
        r"(?:(https?|socks5h?)://)?([^:/\s]+):(\d{1,5})",
        value.strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        raise ApiError("代理地址格式应为 127.0.0.1:7897。")
    scheme, host, raw_port = match.groups()
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise ApiError("代理端口需要在 1 到 65535 之间。")
    return f"{(scheme or 'http').lower()}://{host}:{port}"


class _HTMLTextExtractor(HTMLParser):
    BLOCK_TAGS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        value = html.unescape("".join(self.parts))
        value = re.sub(r"[ \t]+", " ", value)
        value = re.sub(r"\n\s*\n\s*\n+", "\n\n", value)
        return value.strip()


class MailApi:
    def __init__(self, base_url: str = BASE_URL, secret: str = AUTH_SECRET) -> None:
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        self.xor_key = (digest * 4)[:64]
        self.proxy_url: str | None = None
        self.curl = shutil.which("curl.exe") or shutil.which("curl")
        if not self.curl:
            raise ApiError("未找到 curl。请确认 Windows 自带的 curl.exe 可以使用。")

    def _xor(self, data: bytes) -> bytes:
        key = self.xor_key
        return bytes(value ^ key[index % len(key)] for index, value in enumerate(data))

    def _encrypt_json(self, value: dict[str, object]) -> bytes:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return base64.b64encode(self._xor(raw))

    def set_proxy(self, enabled: bool, address: str) -> None:
        self.proxy_url = normalize_proxy_address(address) if enabled else None

    def _decode_envelope(self, body: bytes, http_status: int) -> dict[str, object]:
        text = body.decode("utf-8-sig", errors="replace").strip()
        if text.startswith("<"):
            is_challenge = any(
                marker in text
                for marker in ("Just a moment", "_cf_chl_opt", "Enable JavaScript and cookies")
            )
            if is_challenge:
                if self.proxy_url:
                    raise ApiError("代理出口仍被 Cloudflare 拦截，请切换代理节点后重试。")
                raise ApiError("请求被 Cloudflare 拦截，请开启代理或稍后重试。")
            if http_status == 404:
                raise ApiError("服务器未找到这封邮件，消息 ID 可能已经失效。")
            raise ApiError(f"服务器返回了网页而不是 API 数据（HTTP {http_status}）。")

        try:
            envelope = json.loads(text)
            encrypted = base64.b64decode(envelope["p"], validate=True)
            payload = json.loads(self._xor(encrypted).decode("utf-8"))
        except (KeyError, ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(f"服务器返回了无法识别的数据（HTTP {http_status}）。") from exc

        code = int(envelope.get("c", http_status))
        if code >= 400 or payload.get("success") is False:
            reason = payload.get("error") or payload.get("message") or f"请求失败（{code}）"
            raise ApiError(str(reason))
        return payload

    def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        encrypted_body: bytes | None = None,
    ) -> dict[str, object]:
        marker = b"\n__MAIL_API_STATUS__:"
        args = [
            self.curl,
            "--silent",
            "--show-error",
            "--max-time",
            str(HTTP_TIMEOUT),
            "--request",
            method,
            "--header",
            f"X-Auth: {self.secret}",
            "--header",
            "Accept: application/json",
            "--header",
            "User-Agent: Mozilla/5.0",
            "--write-out",
            "\n__MAIL_API_STATUS__:%{http_code}",
        ]
        if token:
            args.extend(["--header", f"x-inbox-token: {token}"])
        if encrypted_body is not None:
            args.extend(
                [
                    "--header",
                    "Content-Type: application/octet-stream",
                    "--data-binary",
                    "@-",
                ]
            )
        if self.proxy_url:
            args.extend(["--proxy", self.proxy_url])
        args.append(f"{self.base_url}{path}")

        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                args,
                input=encrypted_body,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=HTTP_TIMEOUT + 5,
                creationflags=creationflags,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ApiError("连接超时，请检查网络后重试。") from exc
        except OSError as exc:
            raise ApiError(f"无法启动 curl：{exc}") from exc

        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            if self.proxy_url:
                raise ApiError(
                    f"无法通过代理 {self.proxy_url} 连接，请确认代理软件和端口已启动。"
                    + (f"\n{detail}" if detail else "")
                )
            raise ApiError(detail or f"网络请求失败（curl {result.returncode}）。")

        try:
            body, raw_status = result.stdout.rsplit(marker, 1)
            status = int(raw_status.strip())
        except (ValueError, TypeError) as exc:
            raise ApiError("没有收到完整的服务器响应。") from exc
        return self._decode_envelope(body, status)

    def get_domains(self) -> list[str]:
        payload = self._request("GET", "/g/init")
        data = payload.get("data", {})
        rows = data.get("domains", []) if isinstance(data, dict) else []
        domains = {
            str(row.get("domain_name", "")).strip()
            for row in rows
            if isinstance(row, dict) and row.get("is_active") == 1
        }
        domains.discard("")
        if not domains:
            raise ApiError("服务器没有返回可用域名。")
        return sorted(domains, key=str.casefold)

    def create_session(self, email_address: str) -> dict[str, object]:
        payload = self._request(
            "POST",
            "/g/session",
            encrypted_body=self._encrypt_json({"email": email_address}),
        )
        auth = payload.get("auth", {})
        if not isinstance(auth, dict) or not auth.get("token"):
            raise ApiError("邮箱已创建，但服务器没有返回会话 token。")
        return {
            "email": str(auth.get("email") or email_address),
            "token": str(auth["token"]),
            "expires_at": int(auth.get("expires_at") or 0),
        }

    def get_messages(self, email_address: str, token: str) -> list[dict[str, object]]:
        path = f"/g/messages?email={quote(email_address, safe='')}"
        payload = self._request("GET", path, token=token)
        data = payload.get("data", {})
        rows = data.get("emails", []) if isinstance(data, dict) else []
        return [row for row in rows if isinstance(row, dict)]

    def get_message(self, message_id: str, token: str) -> dict[str, object]:
        payload = self._request("GET", f"/g/content/{quote(message_id, safe='')}", token=token)
        data = payload.get("data", {})
        if not isinstance(data, dict):
            raise ApiError("邮件详情格式不正确。")
        nested = data.get("email") or data.get("message")
        return nested if isinstance(nested, dict) else data


class EmailnatorApi:
    """通过 GenericAgent 的 TMWebDriver 操作真实 Chrome 调用 Emailnator。"""

    def __init__(self, base_url: str = EMAILNATOR_URL) -> None:
        self.base_url = base_url.rstrip("/") + "/"
        self.proxy_url: str | None = None
        self._driver = None
        self._session_id: str | None = None

    def set_proxy(self, enabled: bool, address: str) -> None:
        # Emailnator 走本机已打开的 Chrome，代理由浏览器自身决定。
        self.proxy_url = normalize_proxy_address(address) if enabled else None

    def _import_driver(self):
        if str(GENERICAGENT_ROOT) not in sys.path:
            sys.path.insert(0, str(GENERICAGENT_ROOT))
        try:
            from TMWebDriver import TMWebDriver  # type: ignore
        except ImportError as exc:
            raise ApiError(
                f"无法导入 TMWebDriver。请确认 GenericAgent 路径可用：{GENERICAGENT_ROOT}"
            ) from exc
        return TMWebDriver

    def _ensure_driver(self):
        if self._driver is not None:
            return self._driver
        TMWebDriver = self._import_driver()
        try:
            driver = TMWebDriver()
        except Exception as exc:
            raise ApiError(f"无法连接 TMWebDriver：{exc}") from exc
        sessions = driver.get_all_sessions()
        if not sessions:
            raise ApiError(
                "没有可用的 Chrome 标签页。请先启动 TMWebDriver 主进程，"
                "并确认 Chrome 已安装 tmwd_cdp_bridge 扩展且至少打开一个普通网页。"
            )
        self._driver = driver
        return driver

    def _pick_session(self, driver) -> str:
        sessions = driver.get_all_sessions() or []
        if not sessions:
            raise ApiError("没有可用的 Chrome 标签页，请先打开 Chrome。")

        def score(session: dict[str, object]) -> tuple[int, str]:
            url = str(session.get("url") or "").lower()
            if "emailnator.com/mailbox" in url:
                return (0, url)
            if "emailnator.com" in url:
                return (1, url)
            return (2, url)

        chosen = sorted(sessions, key=score)[0]
        session_id = str(chosen["id"])
        # set_session 按 URL 子串匹配；优先锁定 emailnator 标签，避免落到其它站点。
        try:
            if score(chosen)[0] <= 1:
                driver.set_session("emailnator.com")
        except Exception:
            pass
        driver.default_session_id = session_id
        self._session_id = session_id
        return session_id

    def _execute(self, code: str, timeout: float = 45) -> object:
        driver = self._ensure_driver()
        self._pick_session(driver)
        try:
            result = driver.execute_js(code, timeout=timeout, session_id=self._session_id)
        except Exception as exc:
            message = str(exc)
            if "未连接" in message or "master" in message.lower():
                raise ApiError(
                    "TMWebDriver 未连接。请先在 GenericAgent 中启动 master（端口 18765/18766），"
                    "并保持 Chrome 打开。"
                ) from exc
            raise ApiError(f"浏览器执行失败：{exc}") from exc
        if not isinstance(result, dict):
            return result
        if result.get("error"):
            raise ApiError(str(result["error"]))
        data = result.get("data")
        if isinstance(data, str) and data.startswith("No response data"):
            raise ApiError("浏览器脚本没有返回结果，请确认 emailnator 标签页仍然打开。")
        # 部分路径把返回值放在 result 字段。
        if data is None and "result" in result and not any(
            key in result for key in ("ok", "status", "error")
        ):
            data = result.get("result")
        return data

    def _ensure_page(self) -> None:
        status = self._execute(
            r"""
(() => {
  const url = location.href || '';
  const title = document.title || '';
  const text = ((document.body && document.body.innerText) || '').slice(0, 400);
  const blob = title + '\n' + text;
  const onSite = /emailnator\.com/i.test(url);
  const challenge = /Just a moment|cf-browser-verification|checking your browser|请稍候|安全验证|自动程序|Ray ID/i.test(blob);
  return {url, title, onSite, challenge, text: text.slice(0, 120)};
})()
""",
            timeout=20,
        )
        if not isinstance(status, dict):
            raise ApiError("无法读取浏览器页面状态。")
        if not status.get("onSite"):
            self._execute(
                f"window.location.href={json.dumps(self.base_url)};",
                timeout=20,
            )
            time.sleep(2)
            status = self._execute(
                r"""
(() => {
  const url = location.href || '';
  const title = document.title || '';
  const text = ((document.body && document.body.innerText) || '').slice(0, 400);
  const blob = title + '\n' + text;
  const onSite = /emailnator\.com/i.test(url);
  const challenge = /Just a moment|cf-browser-verification|checking your browser|请稍候|安全验证|自动程序|Ray ID/i.test(blob);
  return {url, title, onSite, challenge, text: text.slice(0, 120)};
})()
""",
                timeout=20,
            )
        if not isinstance(status, dict) or not status.get("onSite"):
            raise ApiError("未能打开 www.emailnator.com，请在 Chrome 中手动打开该网站后重试。")
        if status.get("challenge"):
            raise ApiError(
                "Emailnator 仍在 Cloudflare 验证页。请在 Chrome 的该标签页手动完成验证后重试。"
            )

    def _api_post(self, path: str, body: dict[str, object], timeout: float = 45) -> object:
        self._ensure_page()
        payload = {
            "path": path,
            "body": body,
        }
        # 与站点 app.js 一致：优先用页面内 axios（自动带 XSRF），失败再退回 fetch。
        code = f"""
(async () => {{
  const payload = {json.dumps(payload, ensure_ascii=False)};
  function getCookie(name) {{
    const escaped = name.replace(/([.$?*|{{}}()\\[\\]\\\\/+^])/g, '\\\\$1');
    const match = document.cookie.match(new RegExp('(?:^|; )' + escaped + '=([^;]*)'));
    return match ? decodeURIComponent(match[1]) : '';
  }}
  const xsrf = getCookie('XSRF-TOKEN');
  if (!xsrf && typeof axios === 'undefined') {{
    return {{ok: false, status: 0, error: 'missing-xsrf', text: document.cookie}};
  }}
  // 官网 app.js：axios.post('/message-list', body) / axios.post('/generate-email', body)
  if (typeof axios !== 'undefined') {{
    try {{
      const response = await axios.post(payload.path, payload.body);
      return {{
        ok: true,
        status: response.status || 200,
        contentType: (response.headers && (response.headers['content-type'] || response.headers['Content-Type'])) || '',
        data: response.data,
        text: typeof response.data === 'string' ? response.data.slice(0, 4000) : JSON.stringify(response.data || '').slice(0, 4000)
      }};
    }} catch (error) {{
      const status = (error.response && error.response.status) || 0;
      const data = error.response ? error.response.data : null;
      const text = typeof data === 'string' ? data.slice(0, 4000) : (data ? JSON.stringify(data).slice(0, 4000) : String(error.message || error));
      return {{ok: false, status, data, text, error: 'axios'}};
    }}
  }}
  const response = await fetch(payload.path, {{
    method: 'POST',
    headers: {{
      'Content-Type': 'application/json',
      'X-Requested-With': 'XMLHttpRequest',
      'Accept': 'application/json, text/plain, */*',
      'X-XSRF-TOKEN': xsrf
    }},
    body: JSON.stringify(payload.body),
    credentials: 'same-origin'
  }});
  const text = await response.text();
  let data = null;
  try {{ data = JSON.parse(text); }} catch (error) {{ data = text; }}
  return {{
    ok: response.ok,
    status: response.status,
    contentType: response.headers.get('content-type') || '',
    data,
    text: text.slice(0, 4000)
  }};
}})()
"""
        result = self._execute(code, timeout=timeout)
        if not isinstance(result, dict):
            raise ApiError("Emailnator 返回了无法识别的数据。")
        if result.get("error") == "missing-xsrf":
            raise ApiError(
                "页面缺少 XSRF-TOKEN。请刷新 Chrome 中的 emailnator 标签页，完成验证后再试。"
            )
        status = int(result.get("status") or 0)
        data = result.get("data")
        if status == 419:
            raise ApiError("CSRF 校验失败，请刷新 emailnator 页面后重试。")
        if status == 403 or (
            isinstance(result.get("text"), str)
            and ("Just a moment" in result["text"] or "cf-browser-verification" in result["text"])
        ):
            raise ApiError("请求被 Cloudflare 拦截，请在浏览器中重新通过验证。")
        if status >= 400:
            message = ""
            if isinstance(data, dict):
                message = str(data.get("message") or data.get("error") or "")
            raise ApiError(message or f"Emailnator 请求失败（HTTP {status}）。")
        return data

    def get_domains(self) -> list[str]:
        # 顺带检查 Chrome / Cloudflare / XSRF 是否可用。
        self._ensure_page()
        return [key for key, _label in EMAILNATOR_OPTIONS]

    def open_mailbox(self, email_address: str) -> None:
        """与官网一致：进入 /mailbox/#email，便于后续列表/详情共用同一标签页。"""
        target = f"{self.base_url.rstrip('/')}/mailbox/#{email_address}"
        self._execute(
            f"""
(() => {{
  const target = {json.dumps(target)};
  if (location.href !== target) {{
    location.href = target;
  }}
  return location.href;
}})()
""",
            timeout=20,
        )
        time.sleep(1.2)
        self._ensure_page()

    def generate_email(self, options: list[str]) -> str:
        selected = [item for item in options if item in {key for key, _ in EMAILNATOR_OPTIONS}]
        if not selected:
            raise ApiError("请至少选择一种 Emailnator 邮箱类型。")
        data = self._api_post("/generate-email", {"email": selected})
        if not isinstance(data, dict):
            raise ApiError("生成邮箱失败：返回格式不正确。")
        emails = data.get("email")
        if not isinstance(emails, list) or not emails:
            raise ApiError("生成邮箱失败：服务器没有返回地址。")
        return str(emails[0])

    def create_session(self, email_address: str) -> dict[str, object]:
        # Emailnator 不需要单独建会话；打开 mailbox 路由与官网保持一致。
        try:
            self.open_mailbox(email_address)
        except ApiError:
            # 打开收件箱页失败不阻断本地会话，后续 API 仍可在 emailnator 域名下调用。
            pass
        return {
            "email": email_address,
            "token": "emailnator",
            "expires_at": 0,
            "provider": PROVIDER_EMAILNATOR,
        }

    @staticmethod
    def _normalize_message_row(row: dict[str, object]) -> dict[str, object]:
        item = dict(row)
        message_id = str(
            item.get("messageID")
            or item.get("message_id")
            or item.get("messageId")
            or item.get("id")
            or ""
        )
        item["messageID"] = message_id
        item["message_id"] = message_id
        item["from"] = str(item.get("from") or item.get("from_address") or item.get("sender") or "")
        item["subject"] = str(item.get("subject") or item.get("title") or "")
        item["time"] = str(item.get("time") or item.get("received_at") or item.get("date") or "")
        ad_url = EMAILNATOR_AD_MESSAGES.get(message_id)
        if ad_url or message_id.upper().startswith("ADS"):
            item["is_ad"] = True
            item["ad_url"] = ad_url or "https://tools-ai.online"
        else:
            item["is_ad"] = False
        return item

    def get_messages(self, email_address: str, token: str = "") -> list[dict[str, object]]:
        del token
        # 官网：axios.post('/message-list', {email}).then(e => e.data.messageData)
        data = self._api_post("/message-list", {"email": email_address})
        if data is None:
            return []
        if not isinstance(data, dict):
            raise ApiError("邮件列表格式不正确。")
        rows = data.get("messageData")
        if rows is None:
            return []
        if not isinstance(rows, list):
            raise ApiError("邮件列表格式不正确。")
        messages: list[dict[str, object]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            messages.append(self._normalize_message_row(row))
        return messages

    def get_message(
        self,
        message_id: str,
        token: str = "",
        *,
        email_address: str,
    ) -> dict[str, object]:
        del token
        message_id = str(message_id or "")
        if not message_id:
            raise ApiError("缺少 messageID，无法读取邮件。")
        if message_id in EMAILNATOR_AD_MESSAGES or message_id.upper().startswith("ADS"):
            ad_url = EMAILNATOR_AD_MESSAGES.get(message_id, "https://tools-ai.online")
            return {
                "message_id": message_id,
                "messageID": message_id,
                "is_ad": True,
                "ad_url": ad_url,
                "subject": "站点广告（非真实邮件）",
                "from": "Emailnator Ads",
                "text": (
                    "这是 Emailnator 页面植入的广告条目，不是发到该邮箱的真实邮件。\n"
                    f"官网会把它做成外链，打开：{ad_url}\n\n"
                    "真实邮件到达后会出现在列表中（messageID 不是 ADSVPN 这类广告 ID）。"
                ),
            }

        # 官网详情页：axios.post('/message-list', {email, messageID})
        # 成功时 e.data 为 HTML 字符串，用 dangerouslySetInnerHTML 渲染。
        try:
            data = self._api_post(
                "/message-list",
                {"email": email_address, "messageID": message_id},
            )
        except ApiError as exc:
            if "Server Error" in str(exc):
                raise ApiError(
                    "这封邮件暂时无法读取（站点返回 Server Error）。"
                    "若是广告条目请忽略；真实邮件可稍后重试。"
                ) from exc
            raise

        if isinstance(data, str):
            text = data.strip()
            if not text or text.lower() in {"no message found", "null"}:
                raise ApiError("没有找到这封邮件的正文。")
            if text.startswith("{") and "Server Error" in text:
                raise ApiError("这封邮件暂时无法读取（站点返回 Server Error）。")
            return {
                "message_id": message_id,
                "messageID": message_id,
                "html": data,
                "body": data,
            }

        if isinstance(data, dict):
            if data.get("message") == "Server Error":
                raise ApiError("这封邮件暂时无法读取（站点返回 Server Error）。")
            if isinstance(data.get("message"), str) and set(data.keys()) <= {
                "message",
                "error",
                "status",
            }:
                raise ApiError(str(data.get("message") or data.get("error") or "读取邮件失败。"))

            nested = data.get("email") if isinstance(data.get("email"), dict) else None
            if nested is None and isinstance(data.get("message"), dict):
                nested = data.get("message")
            if isinstance(nested, dict):
                result = dict(nested)
                result.setdefault("message_id", message_id)
                result.setdefault("messageID", message_id)
                return result

            if any(key in data for key in ("html", "text", "body", "content", "body_html")):
                result = dict(data)
                result.setdefault("message_id", message_id)
                result.setdefault("messageID", message_id)
                return result

            # 兼容：正文可能落在某个长字符串字段里。
            for key, value in data.items():
                if isinstance(value, str) and ("<" in value and ">" in value) and len(value) > 40:
                    return {
                        "message_id": message_id,
                        "messageID": message_id,
                        "html": value,
                        "body": value,
                    }
            raise ApiError("邮件详情格式不正确：未找到 HTML 正文。")

        raise ApiError("邮件详情格式不正确。")


def _value(mapping: dict[str, object], *names: str, default: str = "") -> str:
    for name in names:
        value = mapping.get(name)
        if value not in (None, ""):
            if isinstance(value, dict):
                return str(value.get("address") or value.get("email") or value.get("name") or "")
            return str(value)
    return default


def _plain_body(message: dict[str, object]) -> str:
    text = _value(message, "text", "text_body", "body_text", "plain")
    if text and not (text.lstrip().startswith("<") and ">" in text):
        return text
    rich = _value(
        message,
        "html",
        "html_content",
        "html_body",
        "body_html",
        "body",
        "content",
        "text",
    )
    if not rich:
        return "这封邮件没有可显示的正文。"
    # Emailnator 详情接口直接返回 HTML 字符串。
    if "<" in rich and ">" in rich:
        parser = _HTMLTextExtractor()
        try:
            parser.feed(rich)
            extracted = parser.text()
            if extracted:
                return extracted
        except Exception:
            pass
        return rich
    return rich


def _has_inline_body(message: dict[str, object]) -> bool:
    if message.get("is_ad") and _value(message, "text", "html", "body"):
        return True
    return any(
        name in message
        for name in (
            "text",
            "text_body",
            "body_text",
            "plain",
            "content",
            "html",
            "html_content",
            "html_body",
            "body_html",
            "body",
        )
    )


class MailApp:
    def __init__(self, root: tk.Tk, api: MailApi | None = None) -> None:
        self.root = root
        self.self_api = api or MailApi()
        self.emailnator_api = EmailnatorApi()
        self.settings = load_settings()
        saved_provider = str(self.settings.get("provider", PROVIDER_SELF))
        if saved_provider not in {PROVIDER_SELF, PROVIDER_EMAILNATOR}:
            saved_provider = PROVIDER_SELF
        self.provider = saved_provider
        self.api: MailApi | EmailnatorApi = (
            self.emailnator_api if self.provider == PROVIDER_EMAILNATOR else self.self_api
        )
        saved_favorites = self.settings.get("favorite_domains", [])
        self.favorite_domains = {
            str(domain)
            for domain in saved_favorites
            if isinstance(domain, str) and domain.strip()
        }
        saved_emailnator_options = self.settings.get("emailnator_options", {})
        if not isinstance(saved_emailnator_options, dict):
            saved_emailnator_options = {}
        try:
            saved_interval = int(
                self.settings.get("auto_refresh_seconds", DEFAULT_AUTO_REFRESH_SECONDS)
            )
        except (TypeError, ValueError):
            saved_interval = DEFAULT_AUTO_REFRESH_SECONDS
        if not 5 <= saved_interval <= 3600:
            saved_interval = DEFAULT_AUTO_REFRESH_SECONDS

        self.domains: list[str] = []
        self.filtered_domains: list[str] = []
        self.messages: dict[str, dict[str, object]] = {}
        self.session: dict[str, object] | None = None
        self.busy = False
        self.auto_refresh_job: str | None = None
        self.last_valid_refresh_seconds = saved_interval

        self.provider_var = tk.StringVar(value=self.provider)
        self.search_var = tk.StringVar()
        self.domain_view_var = tk.StringVar(value="all")
        self.favorite_button_text_var = tk.StringVar(value="收藏此域名")
        self.proxy_enabled_var = tk.BooleanVar(value=False)
        self.proxy_address_var = tk.StringVar(value=DEFAULT_PROXY_ADDRESS)
        self.proxy_hint_var = tk.StringVar(value="关闭，当前为直连")
        self.auto_refresh_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("auto_refresh_enabled", False))
        )
        self.auto_refresh_seconds_var = tk.StringVar(value=str(saved_interval))
        self.domain_var = tk.StringVar(value="尚未选择")
        self.prefix_var = tk.StringVar(value=self._new_prefix())
        self.email_var = tk.StringVar(value="创建邮箱后会显示在这里")
        self.expiry_var = tk.StringVar(value="")
        self.domain_count_var = tk.StringVar(value="正在准备域名列表…")
        self.sidebar_title_var = tk.StringVar(value="可用域名")
        self.create_section_var = tk.StringVar(value="创建邮箱")
        self.status_var = tk.StringVar(value="正在启动…")
        self.detail_subject_var = tk.StringVar(value="选择一封邮件查看内容")
        self.detail_meta_var = tk.StringVar(value="")
        self.emailnator_option_vars = {
            key: tk.BooleanVar(
                value=bool(
                    saved_emailnator_options.get(
                        key,
                        key in {"plusGmail", "dotGmail", "googleMail"},
                    )
                )
            )
            for key, _label in EMAILNATOR_OPTIONS
        }

        self._configure_window()
        self._configure_styles()
        self._build_ui()
        self._apply_provider_ui()
        self._update_controls()
        self.root.after(150, self.load_domains)
        self.root.after(1000, self._tick_expiry)

    @staticmethod
    def _new_prefix() -> str:
        return f"mail{secrets.token_hex(3)}"

    def _configure_window(self) -> None:
        self.root.title("临时邮箱")
        self.root.geometry("1180x760")
        self.root.minsize(960, 640)
        self.root.configure(bg=BG)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        family = "Microsoft YaHei UI"
        style.configure("TFrame", background=BG)
        style.configure("Surface.TFrame", background=SURFACE)
        style.configure("Sidebar.TFrame", background=SIDEBAR)
        style.configure("TLabel", background=BG, foreground=TEXT, font=(family, 10))
        style.configure("Surface.TLabel", background=SURFACE, foreground=TEXT, font=(family, 10))
        style.configure("Sidebar.TLabel", background=SIDEBAR, foreground=TEXT, font=(family, 10))
        style.configure("Title.TLabel", font=(family, 20, "bold"), background=BG, foreground=TEXT)
        style.configure("Section.TLabel", font=(family, 13, "bold"), background=SURFACE, foreground=TEXT)
        style.configure("SideTitle.TLabel", font=(family, 13, "bold"), background=SIDEBAR, foreground=TEXT)
        style.configure("Muted.TLabel", foreground=MUTED, background=SURFACE, font=(family, 9))
        style.configure("SideMuted.TLabel", foreground=MUTED, background=SIDEBAR, font=(family, 9))
        style.configure("Email.TLabel", foreground=TEXT, background=SURFACE, font=(family, 13, "bold"))
        style.configure("Status.TLabel", foreground=MUTED, background=BG, font=(family, 9))
        style.configure(
            "TButton",
            font=(family, 9),
            padding=(14, 8),
            background="#E3E3DC",
            foreground=TEXT,
            bordercolor=BORDER,
            focusthickness=1,
            focuscolor=BORDER,
        )
        style.map("TButton", background=[("active", "#DADBD3"), ("disabled", "#EEEFEA")])
        style.configure(
            "Primary.TButton",
            background=ACCENT,
            foreground="#FFF9F5",
            bordercolor=ACCENT,
            font=(family, 9, "bold"),
        )
        style.map(
            "Primary.TButton",
            background=[("active", ACCENT_HOVER), ("disabled", "#C9B5AD")],
            foreground=[("disabled", "#F4ECE8")],
        )
        style.configure("TEntry", fieldbackground=SURFACE, foreground=TEXT, bordercolor=BORDER, padding=8)
        style.map("TEntry", bordercolor=[("focus", ACCENT)])
        style.configure(
            "TCheckbutton",
            background=BG,
            foreground=TEXT,
            font=(family, 9),
            padding=(0, 4),
        )
        style.map("TCheckbutton", background=[("active", BG)], foreground=[("disabled", MUTED)])
        style.configure(
            "Surface.TCheckbutton",
            background=SURFACE,
            foreground=TEXT,
            font=(family, 9),
            padding=(0, 4),
        )
        style.map(
            "Surface.TCheckbutton",
            background=[("active", SURFACE)],
            foreground=[("disabled", MUTED)],
        )
        style.configure(
            "Side.TRadiobutton",
            background=SIDEBAR,
            foreground=TEXT,
            font=(family, 9),
            padding=(0, 4),
        )
        style.map(
            "Side.TRadiobutton",
            background=[("active", SIDEBAR)],
            foreground=[("disabled", MUTED)],
        )
        style.configure(
            "Side.TCheckbutton",
            background=SIDEBAR,
            foreground=TEXT,
            font=(family, 9),
            padding=(0, 2),
        )
        style.map(
            "Side.TCheckbutton",
            background=[("active", SIDEBAR)],
            foreground=[("disabled", MUTED)],
        )
        style.configure(
            "TSpinbox",
            fieldbackground=SURFACE,
            foreground=TEXT,
            bordercolor=BORDER,
            padding=6,
            arrowsize=13,
        )
        style.configure(
            "Treeview",
            background=SURFACE,
            fieldbackground=SURFACE,
            foreground=TEXT,
            bordercolor=BORDER,
            rowheight=32,
            font=(family, 9),
        )
        style.map("Treeview", background=[("selected", ACCENT_SOFT)], foreground=[("selected", TEXT)])
        style.configure(
            "Treeview.Heading",
            background="#ECEDE7",
            foreground=MUTED,
            bordercolor=BORDER,
            font=(family, 9, "bold"),
            padding=(8, 7),
        )

    def _build_ui(self) -> None:
        self.root.grid_rowconfigure(1, weight=1)
        self.root.grid_columnconfigure(0, weight=1)

        header = ttk.Frame(self.root, padding=(26, 20, 26, 16))
        header.grid(row=0, column=0, sticky="ew")
        header.grid_columnconfigure(0, weight=1)
        ttk.Label(header, text="临时邮箱", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text="选择域名，创建地址，然后在这里收信", style="Status.TLabel").grid(
            row=1, column=0, sticky="w", pady=(4, 0)
        )

        network = ttk.Frame(header)
        network.grid(row=0, column=1, rowspan=2, sticky="e")
        provider_row = ttk.Frame(network)
        provider_row.grid(row=0, column=0, columnspan=3, sticky="e", pady=(0, 6))
        ttk.Label(provider_row, text="服务", style="Status.TLabel").grid(row=0, column=0, padx=(0, 8))
        self.provider_self_radio = ttk.Radiobutton(
            provider_row,
            text="自建 API",
            value=PROVIDER_SELF,
            variable=self.provider_var,
            command=self._provider_changed,
        )
        self.provider_self_radio.grid(row=0, column=1, padx=(0, 8))
        self.provider_emailnator_radio = ttk.Radiobutton(
            provider_row,
            text="Emailnator Gmail",
            value=PROVIDER_EMAILNATOR,
            variable=self.provider_var,
            command=self._provider_changed,
        )
        self.provider_emailnator_radio.grid(row=0, column=2)
        self.proxy_switch = ttk.Checkbutton(
            network,
            text="使用代理",
            variable=self.proxy_enabled_var,
            command=self._proxy_toggled,
        )
        self.proxy_switch.grid(row=1, column=0, padx=(0, 10))
        self.proxy_entry = ttk.Entry(network, textvariable=self.proxy_address_var, width=23)
        self.proxy_entry.grid(row=1, column=1)
        ttk.Label(network, textvariable=self.proxy_hint_var, style="Status.TLabel").grid(
            row=2, column=0, columnspan=2, sticky="e", pady=(3, 0)
        )

        content = ttk.Frame(self.root, padding=(26, 0, 26, 0))
        content.grid(row=1, column=0, sticky="nsew")
        content.grid_rowconfigure(0, weight=1)
        content.grid_columnconfigure(1, weight=1)

        sidebar = ttk.Frame(content, style="Sidebar.TFrame", padding=18, width=310)
        sidebar.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        sidebar.grid_propagate(False)
        sidebar.grid_rowconfigure(5, weight=1)
        sidebar.grid_columnconfigure(0, weight=1)

        ttk.Label(sidebar, textvariable=self.sidebar_title_var, style="SideTitle.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(sidebar, textvariable=self.domain_count_var, style="SideMuted.TLabel").grid(
            row=1, column=0, sticky="w", pady=(3, 8)
        )

        domain_views = ttk.Frame(sidebar, style="Sidebar.TFrame")
        domain_views.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        self.all_domain_radio = ttk.Radiobutton(
            domain_views,
            text="全部域名",
            value="all",
            variable=self.domain_view_var,
            command=self._change_domain_view,
            style="Side.TRadiobutton",
        )
        self.all_domain_radio.grid(row=0, column=0, padx=(0, 16))
        self.favorite_domain_radio = ttk.Radiobutton(
            domain_views,
            text="我的收藏",
            value="favorites",
            variable=self.domain_view_var,
            command=self._change_domain_view,
            style="Side.TRadiobutton",
        )
        self.favorite_domain_radio.grid(row=0, column=1)

        search = ttk.Entry(sidebar, textvariable=self.search_var)
        search.grid(row=3, column=0, sticky="ew")
        search.bind("<KeyRelease>", self._filter_domains)
        self.search_entry = search

        domain_actions = ttk.Frame(sidebar, style="Sidebar.TFrame")
        domain_actions.grid(row=4, column=0, sticky="ew", pady=10)
        domain_actions.grid_columnconfigure(0, weight=1)
        domain_actions.grid_columnconfigure(1, weight=1)
        self.reload_button = ttk.Button(domain_actions, text="刷新列表", command=self.load_domains)
        self.reload_button.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        self.random_domain_button = ttk.Button(domain_actions, text="随机选择", command=self.choose_random_domain)
        self.random_domain_button.grid(row=0, column=1, sticky="ew", padx=(5, 0))

        domain_list = ttk.Frame(sidebar, style="Sidebar.TFrame")
        domain_list.grid(row=5, column=0, sticky="nsew")
        domain_list.grid_rowconfigure(0, weight=1)
        domain_list.grid_columnconfigure(0, weight=1)
        self.domain_tree = ttk.Treeview(domain_list, show="tree", selectmode="browse")
        self.domain_tree.grid(row=0, column=0, sticky="nsew")
        domain_scroll = ttk.Scrollbar(domain_list, orient="vertical", command=self.domain_tree.yview)
        domain_scroll.grid(row=0, column=1, sticky="ns")
        self.domain_tree.configure(yscrollcommand=domain_scroll.set)
        self.domain_tree.bind("<<TreeviewSelect>>", self._on_domain_selected)
        self.domain_list_frame = domain_list

        selected = ttk.Frame(sidebar, style="Sidebar.TFrame")
        selected.grid(row=6, column=0, sticky="ew", pady=(14, 0))
        selected.grid_columnconfigure(0, weight=1)
        ttk.Label(selected, text="当前选择", style="SideMuted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(selected, textvariable=self.domain_var, style="Sidebar.TLabel", wraplength=270).grid(
            row=1, column=0, sticky="w", pady=(3, 0)
        )
        self.favorite_button = ttk.Button(
            selected,
            textvariable=self.favorite_button_text_var,
            command=self.toggle_favorite_domain,
        )
        self.favorite_button.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        self.selected_frame = selected

        emailnator_panel = ttk.Frame(sidebar, style="Sidebar.TFrame")
        emailnator_panel.grid(row=7, column=0, sticky="ew", pady=(14, 0))
        emailnator_panel.grid_columnconfigure(0, weight=1)
        ttk.Label(
            emailnator_panel,
            text="生成类型（可多选）",
            style="SideMuted.TLabel",
        ).grid(row=0, column=0, sticky="w")
        self.emailnator_checks: dict[str, ttk.Checkbutton] = {}
        for index, (key, label) in enumerate(EMAILNATOR_OPTIONS, start=1):
            check = ttk.Checkbutton(
                emailnator_panel,
                text=label,
                variable=self.emailnator_option_vars[key],
                command=self._emailnator_options_changed,
                style="Side.TCheckbutton",
            )
            check.grid(row=index, column=0, sticky="w", pady=(6 if index == 1 else 2, 0))
            self.emailnator_checks[key] = check
        ttk.Label(
            emailnator_panel,
            text="通过本机 Chrome + TMWebDriver 访问",
            style="SideMuted.TLabel",
            wraplength=270,
        ).grid(row=len(EMAILNATOR_OPTIONS) + 1, column=0, sticky="w", pady=(10, 0))
        self.emailnator_panel = emailnator_panel

        main = ttk.Frame(content, style="Surface.TFrame", padding=22)
        main.grid(row=0, column=1, sticky="nsew")
        main.grid_rowconfigure(3, weight=1)
        main.grid_columnconfigure(0, weight=1)

        ttk.Label(main, textvariable=self.create_section_var, style="Section.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        create_row = ttk.Frame(main, style="Surface.TFrame")
        create_row.grid(row=1, column=0, sticky="ew", pady=(12, 18))
        create_row.grid_columnconfigure(0, weight=1)
        self.prefix_entry = ttk.Entry(create_row, textvariable=self.prefix_var)
        self.prefix_entry.grid(row=0, column=0, sticky="ew")
        self.at_label = ttk.Label(create_row, text="@", style="Surface.TLabel")
        self.at_label.grid(row=0, column=1, padx=9)
        self.create_domain_label = ttk.Label(
            create_row, textvariable=self.domain_var, style="Surface.TLabel", width=27, anchor="w"
        )
        self.create_domain_label.grid(row=0, column=2, sticky="w")
        self.random_prefix_button = ttk.Button(create_row, text="随机前缀", command=self.randomize_prefix)
        self.random_prefix_button.grid(row=0, column=3, padx=(12, 8))
        self.create_button = ttk.Button(
            create_row, text="创建邮箱", style="Primary.TButton", command=self.create_mailbox
        )
        self.create_button.grid(row=0, column=4)
        self.create_row = create_row

        current = ttk.Frame(main, style="Surface.TFrame")
        current.grid(row=2, column=0, sticky="ew", pady=(0, 18))
        current.grid_columnconfigure(0, weight=1)
        ttk.Label(current, text="当前邮箱", style="Muted.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(current, textvariable=self.email_var, style="Email.TLabel").grid(
            row=1, column=0, sticky="w", pady=(3, 0)
        )
        ttk.Label(current, textvariable=self.expiry_var, style="Muted.TLabel").grid(
            row=2, column=0, sticky="w", pady=(3, 0)
        )
        auto_refresh = ttk.Frame(current, style="Surface.TFrame")
        auto_refresh.grid(row=0, column=1, columnspan=2, sticky="e")
        self.auto_refresh_switch = ttk.Checkbutton(
            auto_refresh,
            text="自动刷新",
            variable=self.auto_refresh_enabled_var,
            command=self._auto_refresh_toggled,
            style="Surface.TCheckbutton",
        )
        self.auto_refresh_switch.grid(row=0, column=0, padx=(0, 8))
        ttk.Label(auto_refresh, text="每", style="Surface.TLabel").grid(row=0, column=1)
        self.auto_refresh_spinbox = ttk.Spinbox(
            auto_refresh,
            from_=5,
            to=3600,
            increment=5,
            width=5,
            textvariable=self.auto_refresh_seconds_var,
            command=self._auto_interval_changed,
        )
        self.auto_refresh_spinbox.grid(row=0, column=2, padx=5)
        self.auto_refresh_spinbox.bind("<FocusOut>", self._auto_interval_changed)
        ttk.Label(auto_refresh, text="秒", style="Surface.TLabel").grid(row=0, column=3)
        self.copy_button = ttk.Button(current, text="复制地址", command=self.copy_email)
        self.copy_button.grid(row=1, column=1, rowspan=2, padx=(12, 8))
        self.refresh_button = ttk.Button(current, text="刷新邮件", command=self.refresh_messages)
        self.refresh_button.grid(row=1, column=2, rowspan=2)

        inbox = ttk.Panedwindow(main, orient="vertical")
        inbox.grid(row=3, column=0, sticky="nsew")

        list_panel = ttk.Frame(inbox, style="Surface.TFrame")
        list_panel.grid_rowconfigure(1, weight=1)
        list_panel.grid_columnconfigure(0, weight=1)
        list_header = ttk.Frame(list_panel, style="Surface.TFrame")
        list_header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        list_header.grid_columnconfigure(0, weight=1)
        ttk.Label(list_header, text="收到的邮件", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.message_count_label = ttk.Label(list_header, text="尚未创建邮箱", style="Muted.TLabel")
        self.message_count_label.grid(row=0, column=1, padx=(10, 0))
        self.open_button = ttk.Button(list_header, text="查看邮件", command=self.open_selected_message)
        self.open_button.grid(row=0, column=2, padx=(12, 0))

        mail_table = ttk.Frame(list_panel, style="Surface.TFrame")
        mail_table.grid(row=1, column=0, sticky="nsew")
        mail_table.grid_rowconfigure(0, weight=1)
        mail_table.grid_columnconfigure(0, weight=1)
        self.mail_tree = ttk.Treeview(
            mail_table,
            columns=("sender", "subject", "time"),
            show="headings",
            selectmode="browse",
            height=4,
        )
        self.mail_tree.heading("sender", text="发件人")
        self.mail_tree.heading("subject", text="主题")
        self.mail_tree.heading("time", text="时间")
        self.mail_tree.column("sender", width=190, minwidth=120)
        self.mail_tree.column("subject", width=350, minwidth=180)
        self.mail_tree.column("time", width=150, minwidth=110, anchor="center")
        self.mail_tree.grid(row=0, column=0, sticky="nsew")
        mail_scroll = ttk.Scrollbar(mail_table, orient="vertical", command=self.mail_tree.yview)
        mail_scroll.grid(row=0, column=1, sticky="ns")
        self.mail_tree.configure(yscrollcommand=mail_scroll.set)
        self.mail_tree.bind("<<TreeviewSelect>>", lambda _event: self._update_controls())
        self.mail_tree.bind("<Double-1>", lambda _event: self.open_selected_message())
        inbox.add(list_panel, weight=1)

        detail = ttk.Frame(inbox, style="Surface.TFrame", padding=(0, 14, 0, 0))
        detail.grid_rowconfigure(2, weight=1)
        detail.grid_columnconfigure(0, weight=1)
        ttk.Label(detail, textvariable=self.detail_subject_var, style="Section.TLabel").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(detail, textvariable=self.detail_meta_var, style="Muted.TLabel", wraplength=760).grid(
            row=1, column=0, sticky="w", pady=(4, 8)
        )
        body_frame = ttk.Frame(detail, style="Surface.TFrame")
        body_frame.grid(row=2, column=0, sticky="nsew")
        body_frame.grid_rowconfigure(0, weight=1)
        body_frame.grid_columnconfigure(0, weight=1)
        self.body_text = tk.Text(
            body_frame,
            wrap="word",
            height=5,
            relief="solid",
            borderwidth=1,
            highlightthickness=0,
            background=SURFACE,
            foreground=TEXT,
            selectbackground=ACCENT_SOFT,
            padx=12,
            pady=10,
            font=("Microsoft YaHei UI", 10),
            state="disabled",
        )
        self.body_text.grid(row=0, column=0, sticky="nsew")
        body_scroll = ttk.Scrollbar(body_frame, orient="vertical", command=self.body_text.yview)
        body_scroll.grid(row=0, column=1, sticky="ns")
        self.body_text.configure(yscrollcommand=body_scroll.set)
        inbox.add(detail, weight=1)

        footer = ttk.Frame(self.root, padding=(26, 10, 26, 14))
        footer.grid(row=2, column=0, sticky="ew")
        self.status_label = ttk.Label(footer, textvariable=self.status_var, style="Status.TLabel")
        self.status_label.grid(row=0, column=0, sticky="w")

    def _run_async(self, status: str, task, on_success, *, silent_errors: bool = False) -> None:
        if self.busy:
            return
        if not self._apply_proxy_settings():
            return
        self.busy = True
        self._set_status(status)
        self._update_controls()

        def worker() -> None:
            try:
                result = task()
            except Exception as exc:
                self.root.after(
                    0,
                    lambda error=exc, silent=silent_errors: self._task_failed(error, silent),
                )
            else:
                self.root.after(0, lambda value=result: self._task_succeeded(on_success, value))

        threading.Thread(target=worker, daemon=True).start()

    def _task_succeeded(self, callback, value) -> None:
        self.busy = False
        callback(value)
        self._update_controls()

    def _task_failed(self, error: Exception, silent: bool = False) -> None:
        self.busy = False
        message = str(error) or "发生了未知错误。"
        self._set_status(f"操作失败：{message}", error=True)
        self._update_controls()
        if not silent:
            messagebox.showerror("操作失败", message, parent=self.root)
        self._schedule_auto_refresh()

    def _set_status(self, message: str, *, error: bool = False) -> None:
        self.status_var.set(("失败：" if error else "状态：") + message.removeprefix("操作失败："))
        self.status_label.configure(foreground=DANGER if error else MUTED)

    def _save_preferences(self) -> bool:
        value = dict(self.settings)
        value.update(
            {
                "provider": self.provider_var.get(),
                "favorite_domains": sorted(self.favorite_domains, key=str.casefold),
                "auto_refresh_enabled": self.auto_refresh_enabled_var.get(),
                "auto_refresh_seconds": self.last_valid_refresh_seconds,
                "emailnator_options": {
                    key: bool(var.get()) for key, var in self.emailnator_option_vars.items()
                },
            }
        )
        try:
            save_settings(value)
        except OSError as exc:
            message = f"无法保存设置：{exc}"
            self._set_status(message, error=True)
            messagebox.showerror("设置保存失败", message, parent=self.root)
            return False
        self.settings = value
        return True

    def _is_emailnator(self) -> bool:
        return self.provider_var.get() == PROVIDER_EMAILNATOR

    def _selected_emailnator_options(self) -> list[str]:
        return [key for key, var in self.emailnator_option_vars.items() if var.get()]

    def _emailnator_options_changed(self) -> None:
        selected = self._selected_emailnator_options()
        if selected:
            labels = dict(EMAILNATOR_OPTIONS)
            self.domain_var.set(" / ".join(labels[key] for key in selected))
        else:
            self.domain_var.set("尚未选择")
        self._save_preferences()
        self._update_controls()

    def _provider_changed(self) -> None:
        provider = self.provider_var.get()
        if provider not in {PROVIDER_SELF, PROVIDER_EMAILNATOR}:
            provider = PROVIDER_SELF
            self.provider_var.set(provider)
        self.provider = provider
        self.api = self.emailnator_api if self._is_emailnator() else self.self_api
        self._cancel_auto_refresh()
        self.session = None
        self.messages.clear()
        self.mail_tree.delete(*self.mail_tree.get_children())
        self.message_count_label.configure(text="尚未创建邮箱")
        self._clear_detail()
        self.email_var.set("创建邮箱后会显示在这里")
        self.expiry_var.set("")
        self._apply_provider_ui()
        self._save_preferences()
        if self._is_emailnator():
            self._set_status("已切换到 Emailnator，将通过本机 Chrome 生成 Gmail 临时邮箱")
            self.load_domains()
        else:
            self._set_status("已切换到自建 API")
            self.load_domains()

    def _apply_provider_ui(self) -> None:
        emailnator = self._is_emailnator()
        if emailnator:
            self.sidebar_title_var.set("Emailnator 类型")
            self.create_section_var.set("生成 Gmail 临时邮箱")
            self.create_button.configure(text="生成邮箱")
            self.domain_count_var.set("通过真实 Chrome 调用 www.emailnator.com")
            self.search_entry.grid_remove()
            self.all_domain_radio.grid_remove()
            self.favorite_domain_radio.grid_remove()
            self.domain_list_frame.grid_remove()
            self.selected_frame.grid_remove()
            self.random_domain_button.grid_remove()
            self.reload_button.configure(text="检查连接")
            self.emailnator_panel.grid()
            self.prefix_entry.grid_remove()
            self.at_label.grid_remove()
            self.create_domain_label.grid_remove()
            self.random_prefix_button.grid_remove()
            self.create_button.grid(row=0, column=0, sticky="w")
            self._emailnator_options_changed()
            self.proxy_hint_var.set("Emailnator 使用浏览器自身网络/代理")
        else:
            self.sidebar_title_var.set("可用域名")
            self.create_section_var.set("创建邮箱")
            self.create_button.configure(text="创建邮箱")
            self.search_entry.grid()
            self.all_domain_radio.grid()
            self.favorite_domain_radio.grid()
            self.domain_list_frame.grid()
            self.selected_frame.grid()
            self.random_domain_button.grid()
            self.reload_button.configure(text="刷新列表")
            self.emailnator_panel.grid_remove()
            self.prefix_entry.grid()
            self.at_label.grid()
            self.create_domain_label.grid()
            self.random_prefix_button.grid()
            self.create_button.grid(row=0, column=4)
            if self.api.proxy_url:
                self.proxy_hint_var.set(f"已开启：{self.api.proxy_url}")
            else:
                self.proxy_hint_var.set("关闭，当前为直连")
            if self.domain_var.get() in {"", "尚未选择"} and not self.domains:
                self.domain_var.set("尚未选择")

    def _read_auto_refresh_seconds(self, *, show_error: bool) -> int | None:
        try:
            seconds = int(self.auto_refresh_seconds_var.get().strip())
        except ValueError:
            seconds = 0
        if 5 <= seconds <= 3600:
            return seconds
        self.auto_refresh_seconds_var.set(str(self.last_valid_refresh_seconds))
        if show_error:
            messagebox.showwarning(
                "刷新间隔不正确",
                "自动刷新间隔需要在 5 到 3600 秒之间。",
                parent=self.root,
            )
        return None

    def _auto_refresh_toggled(self) -> None:
        seconds = self._read_auto_refresh_seconds(show_error=True)
        if seconds is None:
            self.auto_refresh_enabled_var.set(False)
            self._cancel_auto_refresh()
            return
        self.last_valid_refresh_seconds = seconds
        self._save_preferences()
        if self.auto_refresh_enabled_var.get():
            self._schedule_auto_refresh()
            self._set_status(f"已开启自动刷新，每 {seconds} 秒检查一次")
        else:
            self._cancel_auto_refresh()
            self._set_status("自动刷新已关闭")

    def _auto_interval_changed(self, event=None) -> None:
        seconds = self._read_auto_refresh_seconds(show_error=event is not None)
        if seconds is None:
            return
        self.last_valid_refresh_seconds = seconds
        self._save_preferences()
        if self.auto_refresh_enabled_var.get():
            self._schedule_auto_refresh()
            self._set_status(f"自动刷新间隔已改为 {seconds} 秒")

    def _cancel_auto_refresh(self) -> None:
        if self.auto_refresh_job is None:
            return
        try:
            self.root.after_cancel(self.auto_refresh_job)
        except tk.TclError:
            pass
        self.auto_refresh_job = None

    def _schedule_auto_refresh(self, delay_seconds: int | None = None) -> None:
        self._cancel_auto_refresh()
        if not self.auto_refresh_enabled_var.get() or not self.session:
            return
        expires_at = int(self.session.get("expires_at") or 0)
        if expires_at and expires_at <= int(time.time()):
            return
        delay = delay_seconds or self.last_valid_refresh_seconds
        self.auto_refresh_job = self.root.after(delay * 1000, self._auto_refresh_tick)

    def _auto_refresh_tick(self) -> None:
        self.auto_refresh_job = None
        if not self.auto_refresh_enabled_var.get() or not self.session:
            return
        if self.busy:
            self._schedule_auto_refresh(delay_seconds=1)
            return
        self.refresh_messages(automatic=True)

    def _apply_proxy_settings(self) -> bool:
        try:
            self.self_api.set_proxy(self.proxy_enabled_var.get(), self.proxy_address_var.get())
            self.emailnator_api.set_proxy(
                self.proxy_enabled_var.get(),
                self.proxy_address_var.get(),
            )
        except ApiError as exc:
            self._set_status(str(exc), error=True)
            messagebox.showwarning("代理设置不正确", str(exc), parent=self.root)
            return False
        if self._is_emailnator():
            self.proxy_hint_var.set("Emailnator 使用浏览器自身网络/代理")
        elif self.self_api.proxy_url:
            self.proxy_hint_var.set(f"已开启：{self.self_api.proxy_url}")
        else:
            self.proxy_hint_var.set("关闭，当前为直连")
        return True

    def _proxy_toggled(self) -> None:
        if not self._apply_proxy_settings():
            return
        if self._is_emailnator():
            self._set_status("Emailnator 模式不改写浏览器代理，请在 Chrome/系统代理中配置")
        elif self.self_api.proxy_url:
            self._set_status(f"后续请求将通过代理 {self.self_api.proxy_url}")
        else:
            self._set_status("代理已关闭，后续请求将直接连接")

    def _update_controls(self) -> None:
        emailnator = self._is_emailnator()
        has_visible_domains = bool(self.filtered_domains)
        has_domain = (
            bool(self._selected_emailnator_options())
            if emailnator
            else self.domain_var.get() not in {"", "尚未选择"}
        )
        has_session = self.session is not None
        has_mail = bool(self.mail_tree.selection())
        state = "disabled" if self.busy else "normal"
        self.provider_self_radio.configure(state=state)
        self.provider_emailnator_radio.configure(state=state)
        self.reload_button.configure(state=state)
        self.all_domain_radio.configure(state=state)
        self.favorite_domain_radio.configure(state=state)
        self.proxy_switch.configure(state=state)
        self.proxy_entry.configure(state=state)
        self.auto_refresh_switch.configure(state=state)
        self.auto_refresh_spinbox.configure(state=state)
        self.random_domain_button.configure(
            state=("disabled" if emailnator else (state if has_visible_domains else "disabled"))
        )
        self.random_prefix_button.configure(state="disabled" if emailnator else state)
        self.prefix_entry.configure(state="disabled" if emailnator else state)
        self.create_button.configure(state=state if has_domain else "disabled")
        self.favorite_button.configure(
            state="disabled" if emailnator else (state if has_domain else "disabled")
        )
        self.copy_button.configure(state=state if has_session else "disabled")
        self.refresh_button.configure(state=state if has_session else "disabled")
        self.open_button.configure(state=state if has_session and has_mail else "disabled")
        for check in self.emailnator_checks.values():
            check.configure(state=state)

    def load_domains(self) -> None:
        if self._is_emailnator():
            self._run_async(
                "正在检查 Emailnator / Chrome 连接…",
                self.api.get_domains,
                self._domains_loaded,
            )
            return
        self._run_async("正在获取可用域名…", self.api.get_domains, self._domains_loaded)

    def _domains_loaded(self, domains: list[str]) -> None:
        self.domains = domains
        if self._is_emailnator():
            self.filtered_domains = domains
            self.domain_count_var.set("已连接，可生成临时 Gmail")
            self._emailnator_options_changed()
            self._set_status("Emailnator 已就绪（通过本机 Chrome）")
            return
        self._filter_domains()
        self._set_status("域名列表已更新")

    def _change_domain_view(self) -> None:
        self._filter_domains()
        if self.domain_view_var.get() == "favorites":
            self._set_status("正在查看收藏域名")
        else:
            self._set_status("正在查看全部域名")

    def _filter_domains(self, _event=None) -> None:
        query = self.search_var.get().strip().casefold()
        if self.domain_view_var.get() == "favorites":
            available = [domain for domain in self.domains if domain in self.favorite_domains]
        else:
            available = self.domains
        self.filtered_domains = [domain for domain in available if query in domain.casefold()]
        self.domain_tree.delete(*self.domain_tree.get_children())
        for domain in self.filtered_domains:
            marker = "★ " if domain in self.favorite_domains else ""
            self.domain_tree.insert("", "end", iid=domain, text=f"{marker}{domain}")
        if self.domains:
            if self.domain_view_var.get() == "favorites":
                total = len(available)
                self.domain_count_var.set(
                    f"显示 {len(self.filtered_domains)} / {total} 个收藏"
                    if query
                    else (f"已收藏 {total} 个域名" if total else "还没有收藏域名")
                )
            else:
                self.domain_count_var.set(
                    f"显示 {len(self.filtered_domains)} / {len(self.domains)} 个域名"
                    if query
                    else f"共 {len(self.domains)} 个域名，可搜索或随机选择"
                )
        self._update_controls()

    def choose_random_domain(self) -> None:
        choices = self.filtered_domains
        if not choices:
            return
        domain = random.choice(choices)
        if not self.domain_tree.exists(domain):
            self.search_var.set("")
            self._filter_domains()
        self.domain_tree.selection_set(domain)
        self.domain_tree.focus(domain)
        self.domain_tree.see(domain)
        self._select_domain(domain)

    def _on_domain_selected(self, _event=None) -> None:
        selection = self.domain_tree.selection()
        if selection:
            self._select_domain(selection[0])

    def _select_domain(self, domain: str) -> None:
        self.domain_var.set(domain)
        self._update_favorite_button()
        self._set_status(f"已选择 {domain}")
        self._update_controls()

    def _update_favorite_button(self) -> None:
        domain = self.domain_var.get()
        if domain in self.favorite_domains:
            self.favorite_button_text_var.set("取消收藏")
        else:
            self.favorite_button_text_var.set("收藏此域名")

    def toggle_favorite_domain(self) -> None:
        domain = self.domain_var.get()
        if not domain or domain == "尚未选择":
            return
        was_favorite = domain in self.favorite_domains
        if was_favorite:
            self.favorite_domains.remove(domain)
        else:
            self.favorite_domains.add(domain)
        if not self._save_preferences():
            if was_favorite:
                self.favorite_domains.add(domain)
            else:
                self.favorite_domains.remove(domain)
            return
        self._filter_domains()
        self._update_favorite_button()
        self._set_status(f"已取消收藏 {domain}" if was_favorite else f"已收藏 {domain}")

    def randomize_prefix(self) -> None:
        self.prefix_var.set(self._new_prefix())

    def create_mailbox(self) -> None:
        if self._is_emailnator():
            options = self._selected_emailnator_options()
            if not options:
                messagebox.showwarning(
                    "未选择类型",
                    "请至少勾选一种 Emailnator 邮箱类型。",
                    parent=self.root,
                )
                return

            def task() -> dict[str, object]:
                email_address = self.emailnator_api.generate_email(options)
                return self.emailnator_api.create_session(email_address)

            self._run_async("正在通过 Chrome 生成 Emailnator 邮箱…", task, self._session_created)
            return

        domain = self.domain_var.get()
        prefix = self.prefix_var.get().strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", prefix):
            messagebox.showwarning(
                "邮箱前缀不正确",
                "前缀需要以字母或数字开头，只能包含字母、数字、点、下划线和短横线。",
                parent=self.root,
            )
            return
        address = f"{prefix}@{domain}"
        self._run_async("正在创建邮箱…", lambda: self.api.create_session(address), self._session_created)

    def _session_created(self, session: dict[str, object]) -> None:
        self._cancel_auto_refresh()
        self.session = session
        self.email_var.set(str(session["email"]))
        self.messages.clear()
        self.mail_tree.delete(*self.mail_tree.get_children())
        self.message_count_label.configure(text="邮箱已创建，正在等待邮件")
        self._clear_detail()
        if self._is_emailnator():
            self.expiry_var.set("Emailnator 邮箱，邮件通常保留约 24 小时")
            self._set_status("Emailnator 邮箱已生成")
        else:
            self._set_status("邮箱创建成功")
        self.root.after(50, self.refresh_messages)

    def copy_email(self) -> None:
        if not self.session:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(str(self.session["email"]))
        self.root.update_idletasks()
        self._set_status("邮箱地址已复制")

    def refresh_messages(self, automatic: bool = False) -> None:
        if not self.session:
            return
        self._cancel_auto_refresh()
        email_address = str(self.session["email"])
        token = str(self.session["token"])
        self._run_async(
            "正在自动刷新邮件…" if automatic else "正在刷新邮件…",
            lambda: self.api.get_messages(email_address, token),
            self._messages_loaded,
            silent_errors=automatic,
        )

    def _messages_loaded(self, messages: list[dict[str, object]]) -> None:
        self.messages.clear()
        self.mail_tree.delete(*self.mail_tree.get_children())
        real_count = 0
        ad_count = 0
        for index, message in enumerate(messages):
            item_id = f"mail-{index}"
            self.messages[item_id] = message
            is_ad = bool(message.get("is_ad"))
            if is_ad:
                ad_count += 1
            else:
                real_count += 1
            sender = _value(message, "from", "from_address", "sender", default="未知发件人")
            subject = _value(message, "subject", "title", default="（无主题）")
            if is_ad:
                sender = f"[广告] {sender}" if sender else "[广告]"
                if not subject.startswith("[广告]"):
                    subject = f"[广告] {subject}"
            self.mail_tree.insert(
                "",
                "end",
                iid=item_id,
                values=(
                    sender,
                    subject,
                    _value(message, "received_at", "date", "created_at", "time", default=""),
                ),
            )
        total = len(messages)
        if total == 0:
            self.message_count_label.configure(text="暂时没有邮件")
        elif self._is_emailnator() and ad_count:
            self.message_count_label.configure(
                text=f"{total} 条（真实 {real_count} / 广告 {ad_count}）"
            )
        else:
            self.message_count_label.configure(text=f"{total} 封邮件")
        self._set_status("邮件列表已刷新")
        self._schedule_auto_refresh()

    def open_selected_message(self) -> None:
        if not self.session:
            return
        selection = self.mail_tree.selection()
        if not selection:
            return
        row = self.messages.get(selection[0], {})
        if _has_inline_body(row):
            self._message_loaded(row)
            return

        if self._is_emailnator():
            message_id = _value(row, "messageID", "message_id", "messageId", "id")
            if not message_id:
                messagebox.showerror(
                    "无法查看邮件",
                    "邮件列表没有返回 messageID。",
                    parent=self.root,
                )
                return
            email_address = str(self.session["email"])
            list_meta = {
                "from": _value(row, "from", "from_address", "sender"),
                "subject": _value(row, "subject", "title"),
                "time": _value(row, "time", "received_at", "date", "created_at"),
                "is_ad": bool(row.get("is_ad")),
                "ad_url": str(row.get("ad_url") or ""),
            }

            def task() -> dict[str, object]:
                detail = self.emailnator_api.get_message(
                    message_id,
                    email_address=email_address,
                )
                # 详情接口通常只返回 HTML，补上列表里的发件人/主题/时间。
                merged = dict(detail)
                for key, value in list_meta.items():
                    if value and not merged.get(key):
                        merged[key] = value
                merged.setdefault("message_id", message_id)
                merged.setdefault("messageID", message_id)
                return merged

            self._run_async("正在读取邮件…", task, self._message_loaded)
            return

        message_id = _value(row, "msg_id", "message_id", "messageId")
        if not message_id:
            generic_id = _value(row, "id")
            message_id = generic_id if generic_id.isdecimal() else ""
        if not message_id or not message_id.isdecimal():
            messagebox.showerror(
                "无法查看邮件",
                "邮件列表没有返回正文或可用于详情接口的数值消息 ID。",
                parent=self.root,
            )
            return
        token = str(self.session["token"])
        self._run_async(
            "正在读取邮件…",
            lambda: self.api.get_message(message_id, token),
            self._message_loaded,
        )

    def _message_loaded(self, message: dict[str, object]) -> None:
        subject = _value(message, "subject", "title", default="（无主题）")
        sender = _value(message, "from", "from_address", "sender", default="未知发件人")
        received = _value(message, "received_at", "date", "created_at", "time")
        if message.get("is_ad"):
            subject = subject if subject.startswith("[广告]") else f"[广告] {subject}"
        self.detail_subject_var.set(subject)
        meta = f"发件人：{sender}"
        if received:
            meta += f"    时间：{received}"
        if message.get("is_ad") and message.get("ad_url"):
            meta += f"    外链：{message['ad_url']}"
        self.detail_meta_var.set(meta)
        self._set_body(_plain_body(message))
        self._set_status("广告说明已显示" if message.get("is_ad") else "邮件内容已加载")

    def _clear_detail(self) -> None:
        self.detail_subject_var.set("选择一封邮件查看内容")
        self.detail_meta_var.set("")
        self._set_body("")

    def _set_body(self, value: str) -> None:
        self.body_text.configure(state="normal")
        self.body_text.delete("1.0", "end")
        self.body_text.insert("1.0", value)
        self.body_text.configure(state="disabled")

    def _tick_expiry(self) -> None:
        if self.session and self.session.get("expires_at"):
            remaining = int(self.session["expires_at"]) - int(time.time())
            if remaining > 0:
                minutes, seconds = divmod(remaining, 60)
                self.expiry_var.set(f"会话剩余 {minutes:02d}:{seconds:02d}")
            else:
                self.expiry_var.set("会话已过期，请重新创建邮箱")
                self._cancel_auto_refresh()
        elif self.session and self._is_emailnator():
            self.expiry_var.set("Emailnator 邮箱，邮件通常保留约 24 小时")
        self.root.after(1000, self._tick_expiry)


def main() -> None:
    root = tk.Tk()
    try:
        MailApp(root)
    except ApiError as exc:
        root.withdraw()
        messagebox.showerror("无法启动", str(exc), parent=root)
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
