"""
清理入站邮件 HTML 预览中的第三方标记。内容由外部提交者控制，最终由有工单权限的工作人员打开，因此不能只依赖清理器。
三层独立防护：1. nh3 移除脚本、事件属性和危险 URL 协议；2. CSP default-src 'none' 禁止加载和执行资源；3. CSP sandbox 为文档分配不透明来源并禁用脚本，避免绕过清理后访问服务台来源、Cookie 或链接。
在渲染时清理而非入库时清理，既保留客户原始字节供排查，又使升级 nh3 后历史附件也获得新防护。
"""

from helpdesk import settings as helpdesk_settings

try:
    import nh3
except ImportError:  # pragma: no cover - nh3 is a declared dependency
    nh3 = None


def _allowed_attributes():
    """
    在 nh3 默认规则基础上，允许各标签的 style 属性。HTML 邮件依赖内联样式排版，移除后可读性很差。此处 CSP 阻止外部资源与脚本，限制 CSS url() 外联风险。
    """
    attributes = {tag: set(attrs) for tag, attrs in nh3.ALLOWED_ATTRIBUTES.items()}
    attributes.setdefault("*", set()).add("style")
    return attributes


def sanitizer_available() -> bool:
    return nh3 is not None


def sanitize_email_html(html: str) -> str:
    """
    移除入站邮件 HTML 中可执行内容。缺少 nh3 时抛出 RuntimeError，而不是返回未清理输入；防护失效时必须拒绝预览。
    """
    if nh3 is None:  # pragma: no cover - nh3 is a declared dependency
        raise RuntimeError(
            "nh3 is required to render HTML previews and is not installed."
        )
    return nh3.clean(html, attributes=_allowed_attributes())


def sanitize_markdown_html(html: str) -> str:
    """
    对 Markdown 渲染结果中的所有链接和图片实施 ALLOWED_URL_SCHEMES 限制。缺少 nh3 时，与 sanitize_email_html() 一样拒绝继续处理。
    """
    if nh3 is None:  # pragma: no cover - nh3 is a declared dependency
        raise RuntimeError("nh3 is required to render markdown and is not installed.")
    attributes = {tag: set(attrs) for tag, attrs in nh3.ALLOWED_ATTRIBUTES.items()}
    # Markdown 会生成此标签，但 nh3 默认会移除它。
    attributes.setdefault("a", set()).add("title")
    attributes.setdefault("img", set()).add("title")
    attributes.setdefault("code", set()).add("class")
    return nh3.clean(
        html,
        attributes=attributes,
        url_schemes=set(helpdesk_settings.ALLOWED_URL_SCHEMES),
        # Markdown 不生成 target="_blank"，因此无需 rel 属性。
        link_rel=None,
    )


def preview_csp() -> str:
    """
    返回预览响应的 Content-Security-Policy。无允许项的 sandbox 使文档成为不透明来源并禁用脚本，不依赖清理器是否遗漏。默认阻止远程图片，因此预览不会触发邮件追踪像素；需要完整图片效果时可设置 HELPDESK_HTML_PREVIEW_ALLOW_REMOTE_IMAGES=True。
    """
    img_src = (
        "https: http:"
        if helpdesk_settings.HELPDESK_HTML_PREVIEW_ALLOW_REMOTE_IMAGES
        else "'none'"
    )
    return f"default-src 'none'; img-src {img_src}; style-src 'unsafe-inline'; sandbox"
