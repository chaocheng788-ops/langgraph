"""
博查（Bocha）Web Search 工具 —— 供 LangGraph agent 调用

官方文档: https://open.bochaai.com
API 端点: POST https://api.bochaai.com/v1/web-search
认证方式: Authorization: Bearer <BOCHA_API_KEY>

本模块只依赖 langgraph 环境里已安装的 httpx，不引入额外包。
API Key 从环境变量或同目录 .env 读取（环境变量优先）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx

DEFAULT_ENDPOINT = "https://api.bochaai.com/v1/web-search"
ENV_FILE = Path(__file__).parent / ".env"


def _load_dotenv(path: Path = ENV_FILE) -> None:
    """轻量读取 .env（KEY=VALUE），已存在的环境变量优先。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def get_api_key() -> str:
    """读取 BOCHA_API_KEY，未配置时给出清晰引导。"""
    _load_dotenv()
    key = os.environ.get("BOCHA_API_KEY", "").strip()
    if not key or key.lower().startswith("your-"):
        raise RuntimeError(
            "未检测到有效的 BOCHA_API_KEY。\n"
            "1) 前往 https://open.bochaai.com 注册账号（微信/手机号），领取免费额度\n"
            "2) 在「API KEY 管理」创建密钥\n"
            "3) 复制 .env.example 为 .env，填入 BOCHA_API_KEY=你的密钥\n"
            "4) 重新运行本脚本"
        )
    return key


def bocha_web_search(
    query: str,
    count: int = 5,
    freshness: str = "noLimit",
    summary: bool = True,
) -> dict[str, Any]:
    """
    调用博查 Web Search API 进行全网搜索。

    Args:
        query: 搜索关键词或自然语言问题
        count: 返回条数，1-50，默认 5
        freshness: 时间范围，noLimit / oneDay / oneWeek / oneMonth / oneYear
        summary: 是否返回完整摘要（true/false）

    Returns:
        API 原始 JSON（dict），其中 webPages.value 为结果列表
    """
    key = get_api_key()
    endpoint = os.environ.get("BOCHA_API_ENDPOINT", DEFAULT_ENDPOINT)
    payload = {
        "query": query,
        "freshness": freshness,
        "summary": summary,
        "count": max(1, min(50, count)),
    }
    with httpx.Client(timeout=30.0) as client:
        response = client.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()
        return response.json()


def _body(data: dict[str, Any]) -> dict[str, Any]:
    """取响应内容层，兼容 {code,msg,data:{...}} 与官网示例的平铺结构。"""
    if data.get("code") not in (None, 200):
        raise RuntimeError(f"博查 API 返回错误: code={data.get('code')} msg={data.get('msg')}")
    return data.get("data") or data


def extract_pages(data: dict[str, Any]) -> list[dict[str, Any]]:
    """从 API 响应中提取网页结果列表。"""
    web_pages = _body(data).get("webPages") or {}
    return web_pages.get("value") or []


def extract_images(data: dict[str, Any]) -> list[dict[str, Any]]:
    """从 API 响应中提取图片结果列表（images 可能为 null）。"""
    images = _body(data).get("images") or {}
    return images.get("value") or [] if isinstance(images, dict) else []


def extract_videos(data: dict[str, Any]) -> list[dict[str, Any]]:
    """从 API 响应中提取视频结果列表（videos 可能为 null）。"""
    videos = _body(data).get("videos") or {}
    return videos.get("value") or [] if isinstance(videos, dict) else []


def format_results(
    query: str,
    pages: list[dict[str, Any]],
    images: list[dict[str, Any]] | None = None,
    videos: list[dict[str, Any]] | None = None,
) -> str:
    """把搜索结果（网页/图片/视频）格式化为便于 LLM 阅读、带来源引用的文本。"""
    images = images or []
    videos = videos or []

    if not pages and not images and not videos:
        return f"未找到与「{query}」相关的结果。"

    lines = [f"关于「{query}」的搜索结果：网页 {len(pages)} 条，图片 {len(images)} 条，视频 {len(videos)} 条。", ""]

    # ---- 网页 ----
    if pages:
        lines.append("【网页结果】")
        for idx, page in enumerate(pages, 1):
            title = page.get("name") or "(无标题)"
            url = page.get("url") or ""
            site = page.get("siteName") or ""
            date = page.get("datePublished") or ""
            snippet = page.get("summary") or page.get("snippet") or ""
            meta = " | ".join(x for x in (site, date) if x)
            lines.append(f"[网页{idx}] {title}")
            if meta:
                lines.append(f"    来源: {meta}")
            if url:
                lines.append(f"    链接: {url}")
            if snippet:
                lines.append(f"    摘要: {snippet}")
            lines.append("")

    # ---- 图片 ----
    if images:
        lines.append("【图片结果】")
        for idx, img in enumerate(images, 1):
            name = img.get("name") or "(无标题图片)"
            content_url = img.get("contentUrl") or ""
            thumb = img.get("thumbnailUrl") or ""
            host = img.get("hostPageUrl") or ""
            date = img.get("datePublished") or ""
            fmt = img.get("encodingFormat") or ""
            size = ""
            if img.get("width") and img.get("height"):
                size = f" | {img['width']}x{img['height']}"
            if fmt:
                size += f" | {fmt}"
            lines.append(f"[图片{idx}] {name}")
            if content_url:
                lines.append(f"    图片链接: {content_url}")
            if thumb and thumb != content_url:
                lines.append(f"    缩略图: {thumb}")
            if host:
                lines.append(f"    来源页面: {host}")
            meta = " | ".join(x for x in (date + size if date else size.strip(' |'),) if x)
            if meta:
                lines.append(f"    信息: {meta}")
            lines.append("")

    # ---- 视频 ----
    if videos:
        lines.append("【视频结果】")
        for idx, vid in enumerate(videos, 1):
            name = vid.get("name") or "(无标题视频)"
            url = vid.get("url") or vid.get("contentUrl") or ""
            thumb = vid.get("thumbnailUrl") or ""
            host = vid.get("hostPageUrl") or ""
            date = vid.get("datePublished") or ""
            duration = vid.get("duration") or ""
            site = vid.get("siteName") or ""
            lines.append(f"[视频{idx}] {name}")
            if url:
                lines.append(f"    视频链接: {url}")
            if thumb:
                lines.append(f"    缩略图: {thumb}")
            if host:
                lines.append(f"    来源页面: {host}")
            meta = " | ".join(x for x in (site, date, duration) if x)
            if meta:
                lines.append(f"    信息: {meta}")
            lines.append("")

    return "\n".join(lines).rstrip()


def simple_search(query: str, count: int = 5) -> str:
    """一步到位：搜索并返回格式化文本（网页+图片+视频）。"""
    raw = bocha_web_search(query, count=count)
    return format_results(
        query,
        extract_pages(raw),
        extract_images(raw),
        extract_videos(raw),
    )


if __name__ == "__main__":
    import sys

    q = sys.argv[1] if len(sys.argv) > 1 else "LangGraph 是什么"
    print(simple_search(q))
