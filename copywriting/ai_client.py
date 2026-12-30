"""OpenAI 兼容接口客户端 —— 只用标准库 urllib，不引入 requests。

覆盖：DeepSeek / 豆包火山方舟 / 通义 DashScope 兼容模式 / 智谱 /
      OpenAI / 本地 Ollama / 任何 OpenAI 兼容网关

关键实现点：
    1. Base URL 自动规整：末尾 "/" 去掉；没有 /vN 后缀时补 /v1
    2. json_mode 走 response_format，同时做「模型不听话」的兜底解析
    3. 错误全部转成中文可展示的文案，界面直接弹给用户
"""

import json
import re
import socket
import urllib.error
import urllib.request

UA = "WorkBuddy-Copywriting/1.0"


class AIError(Exception):
    """可直接展示给用户的 AI 调用错误。"""


def normalize_base_url(base_url: str) -> str:
    u = (base_url or "").strip().rstrip("/")
    if not u:
        raise AIError("Base URL 未填写")
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u


def build_endpoint(base_url: str) -> str:
    u = normalize_base_url(base_url)
    # 已经带版本后缀（/v1 /v4 /v1beta 等）就不再补
    if re.search(r"/v\d+([a-z]+)?$", u):
        return u + "/chat/completions"
    return u + "/v1/chat/completions"


def build_models_url(base_url: str) -> str:
    u = normalize_base_url(base_url)
    if re.search(r"/v\d+([a-z]+)?$", u):
        return u + "/models"
    return u + "/v1/models"


def extract_json(text: str):
    """从模型输出里抠出 JSON。

    模型常见的三种不听话：
        1. ```json ... ``` 代码块包裹
        2. 前后带解释文字
        3. 输出多个 JSON 片段（取第一个完整闭合的）
    """
    if not text:
        return None

    s = text.strip()

    # 去掉代码块围栏
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()

    # 直接解析
    try:
        return json.loads(s)
    except Exception:
        pass

    # 括号配对扫描，跳过字符串内部
    start = -1
    for i, ch in enumerate(s):
        if ch in "{[":
            start = i
            break
    if start < 0:
        return None

    open_ch = s[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_str = False
    esc = False

    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(s[start:i + 1])
                except Exception:
                    return None
    return None


class AIClient:
    def __init__(self, *, base_url="", api_key="", model="",
                 temperature=0.7, max_tokens=4000, timeout=90):
        self.base_url = base_url or ""
        self.api_key = api_key or ""
        self.model = model or ""
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.timeout = int(timeout)

    # ---------------- 配置 ----------------

    def configure(self, *, base_url=None, api_key=None, model=None,
                  temperature=None, max_tokens=None, timeout=None):
        if base_url is not None:
            self.base_url = base_url
        if api_key is not None:
            self.api_key = api_key
        if model is not None:
            self.model = model
        if temperature is not None:
            self.temperature = float(temperature)
        if max_tokens is not None:
            self.max_tokens = int(max_tokens)
        if timeout is not None:
            self.timeout = int(timeout)

    def is_ready(self) -> tuple:
        if not self.base_url.strip():
            return False, "Base URL 未填写"
        if not self.api_key.strip():
            return False, "API Key 未填写"
        if not self.model.strip():
            return False, "模型名称未填写"
        return True, ""

    # ---------------- 底层请求 ----------------

    def _post(self, url: str, payload: dict) -> dict:
        if not self.api_key:
            raise AIError("API Key 未填写，请先到「AI 设置」里配置并测试连接")

        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        retry_codes = {429, 502, 503, 504}
        max_attempts = 3
        raw = ""

        for attempt in range(max_attempts):
            req = urllib.request.Request(
                url,
                data=data,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                    "User-Agent": UA,
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                break
            except urllib.error.HTTPError as e:
                if getattr(e, "code", 0) in retry_codes and attempt + 1 < max_attempts:
                    import time as _t
                    _t.sleep(1.5 * (2 ** attempt))
                    continue
                raise AIError(self._http_error_msg(e))
            except urllib.error.URLError as e:
                reason = getattr(e, "reason", e)
                if isinstance(reason, (socket.timeout, TimeoutError)):
                    raise AIError(f"请求超时（{self.timeout} 秒），可在 AI 设置里调大超时时间")
                raise AIError(f"网络连接失败：{reason}\n请检查网络、代理或 Base URL 是否正确")
            except (socket.timeout, TimeoutError):
                raise AIError(f"请求超时（{self.timeout} 秒），可在 AI 设置里调大超时时间")
            except Exception as e:
                raise AIError(f"请求异常：{e}")

        try:
            return json.loads(raw)
        except Exception:
            raise AIError(f"接口返回的不是合法 JSON：{raw[:200]}")

    @staticmethod
    def _http_error_msg(e) -> str:
        code = getattr(e, "code", 0)
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""

        detail = ""
        if body:
            try:
                obj = json.loads(body)
                detail = obj.get("error", {}).get("message", "") or obj.get("message", "")
            except Exception:
                detail = body[:200]

        base = {
            400: "请求参数有误（400）",
            401: "API Key 无效、过期或没有权限（401）",
            403: "API Key 无访问该模型的权限（403）",
            404: "接口地址错误（404），请检查 Base URL 和模型名",
            408: "请求超时（408）",
            422: "请求体格式不被接受（422）",
            429: "请求过于频繁或账户额度不足（429）",
            500: "服务端内部错误（500），请稍后重试",
            502: "网关错误（502），请稍后重试",
            503: "服务暂时不可用（503），可能正在限流",
        }.get(code, f"HTTP 错误 {code}")

        return f"{base}" + (f"\n{detail}" if detail else "")

    # ---------------- 对外接口 ----------------

    def chat(self, system: str, user: str, *, json_mode=False,
             temperature=None, max_tokens=None) -> str:
        content, _ = self.chat_with_usage(
            system, user, json_mode=json_mode,
            temperature=temperature, max_tokens=max_tokens,
        )
        return content

    def chat_with_usage(self, system: str, user: str, *, json_mode=False,
                        temperature=None, max_tokens=None) -> tuple:
        ok, why = self.is_ready()
        if not ok:
            raise AIError(why)

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system or ""},
                {"role": "user", "content": user or ""},
            ],
            "temperature": self.temperature if temperature is None else float(temperature),
            "max_tokens": self.max_tokens if max_tokens is None else int(max_tokens),
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        obj = self._post(build_endpoint(self.base_url), payload)

        try:
            content = obj["choices"][0]["message"]["content"] or ""
        except Exception:
            raise AIError(f"接口返回结构异常，未找到 choices[0].message.content：\n{str(obj)[:300]}")

        usage = obj.get("usage") or {}
        return content, {
            "tokens_in": int(usage.get("prompt_tokens", 0) or 0),
            "tokens_out": int(usage.get("completion_tokens", 0) or 0),
            "model": obj.get("model", self.model),
        }

    def chat_json(self, system: str, user: str, *, temperature=None,
                  max_tokens=None) -> dict:
        text, _ = self.chat_with_usage(
            system, user, json_mode=True,
            temperature=temperature, max_tokens=max_tokens,
        )
        obj = extract_json(text)
        if obj is None:
            raise AIError(
                "AI 返回的内容不是合法 JSON，无法解析。\n"
                f"原始返回前 300 字：\n{text[:300]}"
            )
        return obj

    def test_connection(self) -> tuple:
        """测试连接。先试 /models，不支持则退化为一条极短对话。"""
        ok, why = self.is_ready()
        if not ok:
            return False, why

        try:
            models = self.list_models()
            if models:
                return True, f"连接成功，当前模型：{self.model}（可用模型 {len(models)} 个）"
        except AIError:
            pass

        try:
            self.chat("你是一个测试助手。", "回复两个字：正常",
                      temperature=0, max_tokens=16)
            return True, f"连接成功，模型 {self.model} 响应正常"
        except AIError as e:
            return False, str(e)
        except Exception as e:
            return False, f"连接失败：{e}"

    def list_models(self) -> list:
        url = build_models_url(self.base_url)
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": UA,
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=min(self.timeout, 20)) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except Exception as e:
            raise AIError(f"获取模型列表失败：{e}")

        try:
            obj = json.loads(raw)
        except Exception:
            raise AIError("模型列表接口返回的不是合法 JSON")

        items = obj.get("data") or obj.get("models") or []
        out = []
        for it in items:
            if isinstance(it, str):
                out.append(it)
            elif isinstance(it, dict):
                mid = it.get("id") or it.get("name") or it.get("model")
                if mid:
                    out.append(mid)
        return out
