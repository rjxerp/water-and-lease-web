# -*- coding: utf-8 -*-
"""安全响应头策略（2026-11-20 新增，交付前审查 D 项）

与 water 子系统保持一致口径。**独立模块**：main.py 的中间件只需调用
`apply_security_headers(response)` 一行，避免把策略细节堆进路由文件。

两项内容：

[1] Permissions-Policy —— 内部管理台用不到地理位置/摄像头/麦克风等高权限 API，
    一律显式禁用。零风险、零副作用；即便将来页面被嵌进 iframe 也少一条攻击面。

[2] CSP（Content-Security-Policy）—— 默认**只报告不阻断**（Report-Only）。

    为什么默认 report：lease 前端是单页应用，模板与 JS 里有大量内联脚本与
    on* 事件属性，直接上 enforce 会让页面当场失效（白屏）。
    业界标准做法是「先 Report-Only 收集违规 → 逐步把内联脚本改外链/加 nonce
    → 违规清零后再切 enforce 强制」。

    策略里 **script-src 不含 'unsafe-inline'** —— 这是刻意的：
    带上了就等于允许一切内联脚本，Report-Only 将毫无价值；
    不带才能精确报告出「哪些内联脚本需要改造」。

    运维可设环境变量 `CSP_MODE=report|enforce|off`（默认 report）：
      report  —— 下发 Content-Security-Policy-Report-Only（不阻断）
      enforce —— 下发 Content-Security-Policy（强制拦截）
      off     —— 不下发 CSP（Permissions-Policy 不受影响，独立开关）
"""
import os

# CSP 模式：report（只报告，默认）| enforce（强制）| off（关闭）
CSP_MODE = (os.environ.get("CSP_MODE", "") or "report").strip().lower()
if CSP_MODE not in ("report", "enforce", "off"):
    CSP_MODE = "report"

# CSP 策略（Report-Only 与 enforce 共用同一条）
CSP_DIRECTIVES = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'self'"
)

PERMISSIONS_POLICY = (
    "geolocation=(), camera=(), microphone=(), payment=(), usb=(), midi=()"
)


def build_csp_header():
    """构造 CSP 头值；CSP_MODE=off 时返回空串（不下发）。"""
    if CSP_MODE == "off":
        return ""
    return CSP_DIRECTIVES


def apply_security_headers(response):
    """给响应补齐安全响应头。返回同一个 response 对象（可链式使用）。

    用 setdefault 而不是直接赋值 —— 上游若已显式设置过同名头（例如
    静态资源缓存头），以先设置的为准，不被这里覆盖。
    """
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
    _csp = build_csp_header()
    if _csp:
        if CSP_MODE == "enforce":
            response.headers.setdefault("Content-Security-Policy", _csp)
        else:
            response.headers.setdefault("Content-Security-Policy-Report-Only", _csp)
    return response
