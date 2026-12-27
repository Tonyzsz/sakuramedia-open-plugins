"""SakuraMedia 多源字幕聚合插件（单模块兼容发行版）。"""
from __future__ import annotations
from pydantic import BaseModel, ConfigDict, Field, model_validator
import re
import time
from html.parser import HTMLParser
from urllib.parse import urljoin
import httpx
from typing_extensions import Self
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import sqlite3
from datetime import datetime
from pathlib import Path
import calendar
from collections.abc import Mapping
from datetime import date, datetime, timezone
from pydantic import BaseModel, Field, field_validator
from src.plugins import PluginContext
from src.plugins.types import SubtitleImportStatus
from src.scheduler.contracts import JobDefinition
import json
from src.plugins import HOST_API_VERSION, PluginContext, PluginRegistration

# ===== merged from settings.py =====
"""多源字幕插件配置。"""

class SubtitleSourcesSettings(BaseModel):
    """字幕源独立启用状态。"""
    enable_xunlei: bool = Field(default=True, title="迅雷字幕源", json_schema_extra={"title_i18n": {"zh-CN": "迅雷字幕源", "en": "Xunlei subtitles"}})
    enable_subtitlecat: bool = Field(default=True, title="SubtitleCat", json_schema_extra={"title_i18n": {"zh-CN": "SubtitleCat", "en": "SubtitleCat"}})
    enable_avsubtitles: bool = Field(default=True, title="AVSubtitles", json_schema_extra={"title_i18n": {"zh-CN": "AVSubtitles", "en": "AVSubtitles"}})


class SubtitleLanguageFilterSettings(BaseModel):
    """字幕语言筛选开关。简体中文为强制保留项。"""
    language_zh_cn_enabled: Literal[True] = Field(
        default=True, title="简体中文（强制开启）",
        json_schema_extra={"readOnly": True, "enum": [True], "title_i18n": {"zh-CN": "简体中文（强制开启）", "en": "Simplified Chinese (always enabled)"}},
    )
    language_zh_tw_enabled: bool = Field(default=False, title="繁体中文", json_schema_extra={"title_i18n": {"zh-CN": "繁体中文", "en": "Traditional Chinese"}})
    language_en_enabled: bool = Field(default=False, title="英语", json_schema_extra={"title_i18n": {"zh-CN": "英语", "en": "English"}})
    language_ja_enabled: bool = Field(default=False, title="日语", json_schema_extra={"title_i18n": {"zh-CN": "日语", "en": "Japanese"}})
    language_ko_enabled: bool = Field(default=False, title="韩语", json_schema_extra={"title_i18n": {"zh-CN": "韩语", "en": "Korean"}})
    keep_unknown_language_enabled: bool = Field(default=False, title="保留无法识别语言的字幕", json_schema_extra={"title_i18n": {"zh-CN": "保留无法识别语言的字幕", "en": "Keep subtitles with unknown language"}})


class SubtitleCatSettings(BaseModel):
    """多源字幕聚合配置；旧版平铺配置仅作一次性结构迁移。"""
    model_config = ConfigDict(extra="forbid")
    request_timeout_seconds: float = Field(default=20.0, gt=0, le=120, title="请求超时（秒）", json_schema_extra={"title_i18n": {"zh-CN": "请求超时（秒）", "en": "Request timeout (seconds)"}})
    request_retries: int = Field(default=2, ge=0, le=3, title="请求重试次数", json_schema_extra={"title_i18n": {"zh-CN": "请求重试次数", "en": "Request retries"}})
    release_age_months: int = Field(default=3, ge=1, le=120, title="定时补抓影片月龄上限", json_schema_extra={"title_i18n": {"zh-CN": "定时补抓影片月龄上限", "en": "Maximum release age for scheduled backfill (months)"}})
    max_results_per_source: int = Field(default=10, ge=1, le=30, title="每个来源最多下载结果数", json_schema_extra={"title_i18n": {"zh-CN": "每个来源最多下载结果数", "en": "Maximum results per source"}})
    max_downloads_per_movie: int = Field(default=20, ge=1, le=60, title="每部影片最多导入字幕数", json_schema_extra={"title_i18n": {"zh-CN": "每部影片最多导入字幕数", "en": "Maximum subtitles imported per movie"}})
    subtitle_sources: SubtitleSourcesSettings = Field(
        default_factory=SubtitleSourcesSettings, title="字幕源", json_schema_extra={"title_i18n": {"zh-CN": "字幕源", "en": "Subtitle sources"}}
    )
    subtitle_language_filter: SubtitleLanguageFilterSettings = Field(
        default_factory=SubtitleLanguageFilterSettings, title="字幕语言筛选", json_schema_extra={"title_i18n": {"zh-CN": "字幕语言筛选", "en": "Subtitle language filter"}}
    )

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_flat_settings(cls, value):
        if not isinstance(value, Mapping):
            return value
        data = dict(value)
        source_keys = ("enable_xunlei", "enable_subtitlecat", "enable_avsubtitles")
        language_keys = (
            "language_zh_cn_enabled", "language_zh_tw_enabled",
            "language_en_enabled", "language_ja_enabled",
            "language_ko_enabled", "keep_unknown_language_enabled",
        )
        if "subtitle_sources" not in data:
            source_values = {key: data.pop(key) for key in source_keys if key in data}
            if source_values:
                data["subtitle_sources"] = source_values
        if "subtitle_language_filter" not in data:
            language_values = {key: data.pop(key) for key in language_keys if key in data}
            if language_values:
                # 简体中文始终强制开启，不接受旧配置将其关闭。
                language_values["language_zh_cn_enabled"] = True
                data["subtitle_language_filter"] = language_values
        return data


# ===== merged from subtitlecat.py =====
"""SubtitleCat 搜索、中文下载与字幕内容校验。"""





SUBTITLECAT_BASE_URL = "https://subtitlecat.com/"
CHINESE_DOWNLOAD_ANCHOR_ID = "download_zh-CN"
USER_AGENT = "SakuraMedia-SubtitleCat/0.1"

_MOVIE_NUMBER_PATTERN = re.compile(
    r"(?<![A-Z0-9])((?:FC2(?:[-_ ]?PPV)?|[A-Z]{2,6})[-_ ]?\d{2,6}|\d+[-_]\d+)(?!\d)",
    re.IGNORECASE,
)


class SubtitleCatError(RuntimeError):
    """SubtitleCat 请求或响应内容不可用。"""


class _LinkParser(HTMLParser):
    """只提取指定 HTML 范围内的链接，避免依赖 lxml。"""

    def __init__(
        self,
        *,
        ancestor_class: str | None = None,
        anchor_id: str | None = None,
    ) -> None:
        super().__init__()
        self._ancestor_class = ancestor_class
        self._anchor_id = anchor_id
        self._scope_depth = 0
        self._open_tags: list[tuple[str, bool]] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        normalized_tag = tag.lower()
        attributes = dict(attrs)
        class_names = (attributes.get("class") or "").split()
        is_scope = (
            self._ancestor_class is not None
            and self._ancestor_class in class_names
        )
        self._open_tags.append((normalized_tag, is_scope))
        if is_scope:
            self._scope_depth += 1

        in_scope = self._ancestor_class is None or self._scope_depth > 0
        if normalized_tag != "a" or not in_scope:
            return
        if self._anchor_id is not None and attributes.get("id") != self._anchor_id:
            return
        href = attributes.get("href")
        if href:
            self.links.append(href)

    def handle_startendtag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        normalized_tag = tag.lower()
        for index in range(len(self._open_tags) - 1, -1, -1):
            if self._open_tags[index][0] != normalized_tag:
                continue
            removed = self._open_tags[index:]
            del self._open_tags[index:]
            self._scope_depth -= sum(1 for _, is_scope in removed if is_scope)
            return


def _collect_links(
    html: str,
    *,
    ancestor_class: str | None = None,
    anchor_id: str | None = None,
) -> list[str]:
    parser = _LinkParser(
        ancestor_class=ancestor_class,
        anchor_id=anchor_id,
    )
    parser.feed(html)
    parser.close()
    return list(dict.fromkeys(parser.links))


def normalize_movie_number(value: str) -> str:
    """统一人工输入和链接中的番号，纯数字番号保留分隔符。"""

    value = value.strip().upper()
    if re.fullmatch(r"\d+[-_]\d+", value):
        return value
    normalized = re.sub(r"[-_\s]+", "-", value)
    if normalized.startswith("FC2PPV"):
        suffix = normalized.removeprefix("FC2PPV").lstrip("-")
        normalized = f"FC2-PPV-{suffix}" if suffix else "FC2-PPV"
    return normalized


def _numbers_equal(left: str, right: str) -> bool:
    if re.fullmatch(r"\d+[-_]\d+", left) or re.fullmatch(r"\d+[-_]\d+", right):
        return left == right
    return left == right or left.replace("-", "") == right.replace("-", "")


def _extract_movie_numbers(value: str) -> list[str]:
    return [normalize_movie_number(match.group(1)) for match in _MOVIE_NUMBER_PATTERN.finditer(value)]


def _subtitle_bytes(response: httpx.Response) -> bytes:
    """将响应转为 UTF-8，并拒绝明显不是字幕的页面。"""

    text = response.text.lstrip("\ufeff")
    if not text.strip() or "-->" not in text:
        raise SubtitleCatError("SubtitleCat 返回内容不是有效的 SRT 字幕")
    return text.encode("utf-8")


class SubtitleCatClient:
    """SubtitleCat 单部影片客户端。"""

    def __init__(
        self,
        settings: SubtitleCatSettings | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.settings = settings or SubtitleCatSettings()
        client_kwargs = {
            "headers": {"User-Agent": USER_AGENT},
            "timeout": self.settings.request_timeout_seconds,
            "follow_redirects": True,
        }
        if transport is not None:
            client_kwargs["transport"] = transport
        self._client = httpx.Client(**client_kwargs)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _get(self, url: str, **kwargs) -> httpx.Response:
        last_error: Exception | None = None
        attempts = self.settings.request_retries + 1
        for attempt in range(attempts):
            try:
                response = self._client.get(url, **kwargs)
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                response = exc.response
                if response is not None and response.status_code < 500:
                    raise SubtitleCatError(
                        f"SubtitleCat 请求失败: HTTP {response.status_code}"
                    ) from exc
                last_error = exc
            except httpx.RequestError as exc:
                last_error = exc

            if attempt < attempts - 1:
                time.sleep(0.5 * (2**attempt))

        raise SubtitleCatError(f"SubtitleCat 请求失败: {url}") from last_error

    def fetch_chinese_subtitles(self, movie_number: str) -> list[bytes]:
        """抓取一部影片所有搜索结果中的简体中文字幕。"""

        number = normalize_movie_number(movie_number)
        search_response = self._get(
            urljoin(SUBTITLECAT_BASE_URL, "index.php"),
            params={"search": number},
        )
        detail_links = _collect_links(
            search_response.text,
            ancestor_class="subtitles",
        )
        matching_detail_links = [
            urljoin(str(search_response.url), link)
            for link in detail_links
            if any(
                _numbers_equal(candidate, number)
                for candidate in _extract_movie_numbers(link)
            )
        ]

        subtitles: list[bytes] = []
        seen_download_links: set[str] = set()
        for detail_link in matching_detail_links:
            detail_response = self._get(detail_link)
            download_links = _collect_links(
                detail_response.text,
                anchor_id=CHINESE_DOWNLOAD_ANCHOR_ID,
            )
            for download_link in download_links:
                absolute_download_link = urljoin(str(detail_response.url), download_link)
                if absolute_download_link in seen_download_links:
                    continue
                seen_download_links.add(absolute_download_link)
                subtitles.append(_subtitle_bytes(self._get(absolute_download_link)))
        return subtitles


# ===== merged from providers/base.py =====
"""字幕来源适配器通用类型与 HTTP 工具。"""

class SubtitleProviderError(RuntimeError):
    """单个字幕来源请求或解析失败。"""

@dataclass(frozen=True)
class DownloadedSubtitle:
    provider_id: str
    provider_name: str
    title: str
    language: str
    filename: str
    content: bytes
    source_url: str

@dataclass(frozen=True)
class ProviderResult:
    provider_id: str
    provider_name: str
    subtitles: tuple[DownloadedSubtitle, ...] = ()
    error: str | None = None

def normalize_language(value: Any) -> str:
    text = " ".join(str(value or "").strip().lower().replace("_", "-").split())
    if not text:
        return "und"
    if any(token in text for token in ("zh", "chinese", "中文", "简体", "繁体", "chs", "cht")):
        if any(token in text for token in ("tw", "cht", "繁体", "traditional")):
            return "zh-TW"
        return "zh-CN"
    if any(token in text for token in ("en", "english", "英文")):
        return "en"
    if any(token in text for token in ("ja", "japanese", "日文", "日本語")):
        return "ja"
    if any(token in text for token in ("ko", "korean", "韩文", "한국어")):
        return "ko"
    aliases = {"español": "es", "spanish": "es", "français": "fr", "french": "fr", "deutsch": "de", "german": "de", "русский": "ru", "russian": "ru", "português": "pt", "portuguese": "pt", "italiano": "it", "italian": "it"}
    if text in aliases:
        return aliases[text]
    return text[:16] if re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})?", text) else "und"

def language_allowed(language: str, settings: SubtitleCatSettings) -> bool:
    """按配置页的独立语言开关判断字幕是否允许导入。"""
    normalized = normalize_language(language)
    language_settings = settings.subtitle_language_filter
    if normalized == "und":
        return language_settings.keep_unknown_language_enabled
    language_switches = {
        "zh-CN": True,
        "zh-TW": language_settings.language_zh_tw_enabled,
        "en": language_settings.language_en_enabled,
        "ja": language_settings.language_ja_enabled,
        "ko": language_settings.language_ko_enabled,
    }
    return bool(language_switches.get(normalized, False))

def validate_subtitle_content(content: bytes, extension: str) -> bytes:
    """拒绝 HTML/空文件，并统一常见字幕文本编码为 UTF-8。"""
    if not content:
        raise SubtitleProviderError("字幕文件为空")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        for encoding in ("utf-16", "gb18030", "big5"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise SubtitleProviderError("字幕编码无法识别")
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    sample = text[:1000].lower()
    if "<html" in sample or "<!doctype" in sample or "cloudflare" in sample:
        raise SubtitleProviderError("来源返回了网页而不是字幕文件")
    ext = extension.lower().lstrip(".")
    if ext in {"srt", "vtt"} and "-->" not in text and "webvtt" not in sample:
        raise SubtitleProviderError("内容不符合 SRT/VTT 字幕格式")
    if ext in {"ass", "ssa"} and "[events]" not in sample:
        raise SubtitleProviderError("内容不符合 ASS/SSA 字幕格式")
    return text.encode("utf-8")

class HttpProvider:
    provider_id = "base"
    provider_name = "字幕源"
    def __init__(self, settings: SubtitleCatSettings):
        self.settings = settings
        self.client = httpx.Client(
            headers={"User-Agent": "SakuraMedia-SubtitleHub/0.3.0"},
            timeout=settings.request_timeout_seconds,
            follow_redirects=True,
        )
    def close(self) -> None:
        self.client.close()
    def get(self, url: str, **kwargs) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self.settings.request_retries + 1):
            try:
                response = self.client.get(url, **kwargs)
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500:
                    raise SubtitleProviderError(f"HTTP {exc.response.status_code}") from exc
                last_error = exc
            except httpx.RequestError as exc:
                last_error = exc
            if attempt < self.settings.request_retries:
                time.sleep(0.4 * (2 ** attempt))
        raise SubtitleProviderError(f"请求失败：{type(last_error).__name__ if last_error else 'unknown'}") from last_error
    def fetch(self, movie_number: str) -> list[DownloadedSubtitle]:
        raise NotImplementedError
    @staticmethod
    def safe_https_url(url: str, allowed_hosts: tuple[str, ...]) -> bool:
        try:
            parsed = urlsplit(url)
        except ValueError:
            return False
        if parsed.scheme != "https" or not parsed.hostname:
            return False
        host = parsed.hostname.lower()
        return any(host == item or host.endswith("." + item) for item in allowed_hosts)


# ===== merged from providers/xunlei.py =====
"""迅雷字幕 JSON API 适配器。"""

API_URL = "https://api-shoulei-ssl.xunlei.com/oracle/subtitle"
ALLOWED_DOWNLOAD_HOSTS = ("geilijiasu.com",)

class XunleiProvider(HttpProvider):
    provider_id = "xunlei"
    provider_name = "迅雷字幕"
    def fetch(self, movie_number: str) -> list[DownloadedSubtitle]:
        number = normalize_movie_number(movie_number)
        response = self.get(API_URL, params={"gcid": "", "cid": "", "name": number})
        try:
            payload = response.json()
        except ValueError as exc:
            raise SubtitleProviderError("迅雷接口返回的 JSON 无法解析") from exc
        if payload.get("code") != 0 or not isinstance(payload.get("data"), list):
            raise SubtitleProviderError(f"迅雷接口返回异常：{payload.get('code', 'invalid data')}")
        results: list[DownloadedSubtitle] = []
        for item in payload["data"]:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "subtitle").strip()
            ext = str(item.get("ext") or name.rsplit(".", 1)[-1]).lower().lstrip(".")
            if ext not in {"srt", "vtt", "ass", "ssa"}:
                continue
            numbers = _extract_movie_numbers(name)
            if not any(_numbers_equal(candidate, number) for candidate in numbers):
                continue
            url = str(item.get("url") or "").strip()
            if not self.safe_https_url(url, ALLOWED_DOWNLOAD_HOSTS):
                continue
            filename = name.rsplit("/", 1)[-1].split("?", 1)[0]
            if not filename.lower().endswith("." + ext):
                filename = f"{number}.{ext}"
            language_values = item.get("languages") or []
            language_hint = " ".join(str(x) for x in language_values) if isinstance(language_values, list) else str(language_values)
            language = normalize_language(item.get("language") or language_hint or item.get("extra_name"))
            if not language_allowed(language, self.settings):
                continue
            try:
                download = self.get(url)
                content = validate_subtitle_content(download.content, ext)
            except SubtitleProviderError:
                continue
            results.append(DownloadedSubtitle(
                provider_id=self.provider_id, provider_name=self.provider_name,
                title=name, language=language, filename=filename,
                content=content, source_url=url,
            ))
            if len(results) >= self.settings.max_results_per_source:
                break
        return results


# ===== merged from providers/subtitlecat.py =====
"""现有 SubtitleCat 客户端适配器，保留原有抓取逻辑。"""

class SubtitleCatProvider:
    provider_id = "subtitlecat"
    provider_name = "SubtitleCat"
    def __init__(self, settings: SubtitleCatSettings):
        self.settings = settings
    def close(self) -> None:
        return None
    def fetch(self, movie_number: str) -> list[DownloadedSubtitle]:
        with SubtitleCatClient(self.settings) as client:
            contents = client.fetch_chinese_subtitles(movie_number)
        results = []
        for index, content in enumerate(contents[:self.settings.max_results_per_source], start=1):
            results.append(DownloadedSubtitle(
                provider_id=self.provider_id, provider_name=self.provider_name,
                title=f"{movie_number} SubtitleCat 中文字幕 {index}",
                language="zh-CN",
                filename=f"{movie_number}.subtitlecat.{index}.srt",
                content=content, source_url="https://subtitlecat.com/",
            ))
        return results


# ===== merged from providers/avsubtitles.py =====
"""AVSubtitles 网页搜索与两阶段下载适配器。"""

BASE_URL = "https://www.avsubtitles.com/"
MOVIE_LINK_RE = re.compile(r'href=["\'](/movie\d+/[^"#]+)', re.I)
SUBTITLE_LINK_RE = re.compile(r'href=["\'](/movie\d+/[^"\']+/subtitles/([a-z]{2})/(\d+))', re.I)

class AVSubtitlesProvider(HttpProvider):
    provider_id = "avsubtitles"
    provider_name = "AVSubtitles"
    def fetch(self, movie_number: str) -> list[DownloadedSubtitle]:
        number = normalize_movie_number(movie_number)
        search = self.get(urljoin(BASE_URL, "search_results.php"), params={"search": number})
        html = search.text
        if re.search(r"Attention Required!|Just a moment\.\.\.|cf-chl-|cf-turnstile", html, re.I):
            raise SubtitleProviderError("AVSubtitles 触发 Cloudflare 验证")
        movie_links = list(dict.fromkeys(MOVIE_LINK_RE.findall(html)))
        exact_links = [
            link for link in movie_links
            if any(_numbers_equal(candidate, number) for candidate in _extract_movie_numbers(link))
        ]
        if not exact_links:
            return []
        movie_url = urljoin(str(search.url), exact_links[0])
        detail = self.get(movie_url).text
        subtitle_links = list(dict.fromkeys(SUBTITLE_LINK_RE.findall(detail)))
        results: list[DownloadedSubtitle] = []
        for relative_url, lang_code, _subtitle_id in subtitle_links:
            language = normalize_language(lang_code)
            if not language_allowed(language, self.settings):
                continue
            subtitle_page_url = urljoin(BASE_URL, relative_url)
            try:
                subtitle_page = self.get(subtitle_page_url).text
                subid = re.search(r'name=["\']subid["\']\s+value=["\'](\d+)["\']', subtitle_page, re.I)
                revid = re.search(r'name=["\']revid["\']\s+value=["\'](\d+)["\']', subtitle_page, re.I)
                if not subid or not revid:
                    continue
                params = {"subid": subid.group(1), "revid": revid.group(1)}
                self.get(urljoin(BASE_URL, "download_page.php"), params=params)
                download = self.get(urljoin(BASE_URL, "download_sub.php"), params=params)
                filename = f"{number}.avsubtitles.{language}.srt"
                content = validate_subtitle_content(download.content, "srt")
                results.append(DownloadedSubtitle(
                    provider_id=self.provider_id, provider_name=self.provider_name,
                    title=f"{number} AVSubtitles {language}", language=language,
                    filename=filename, content=content, source_url=subtitle_page_url,
                ))
            except SubtitleProviderError:
                continue
            if len(results) >= self.settings.max_results_per_source:
                break
        return results


# ===== merged from core/aggregator.py =====
"""多字幕源并行检索、下载、去重与排序。"""

@dataclass(frozen=True)
class AggregationResult:
    subtitles: tuple[DownloadedSubtitle, ...]
    providers: tuple[ProviderResult, ...]
    profile_key: str

class SubtitleAggregator:
    def __init__(self, settings: SubtitleCatSettings):
        self.settings = settings
        self.provider_factories = []
        if settings.subtitle_sources.enable_xunlei:
            self.provider_factories.append(XunleiProvider)
        if settings.subtitle_sources.enable_subtitlecat:
            self.provider_factories.append(SubtitleCatProvider)
        if settings.subtitle_sources.enable_avsubtitles:
            self.provider_factories.append(AVSubtitlesProvider)
        enabled = []
        if settings.subtitle_sources.enable_xunlei: enabled.append("xunlei")
        if settings.subtitle_sources.enable_subtitlecat: enabled.append("subtitlecat")
        if settings.subtitle_sources.enable_avsubtitles: enabled.append("avsubtitles")
        source_profile = ",".join(sorted(enabled)) or "none"
        selected_languages = []
        if settings.subtitle_language_filter.language_zh_cn_enabled: selected_languages.append("zh-CN")
        if settings.subtitle_language_filter.language_zh_tw_enabled: selected_languages.append("zh-TW")
        if settings.subtitle_language_filter.language_en_enabled: selected_languages.append("en")
        if settings.subtitle_language_filter.language_ja_enabled: selected_languages.append("ja")
        if settings.subtitle_language_filter.language_ko_enabled: selected_languages.append("ko")
        # 默认规则沿用旧 profile_key，避免升级后把历史影片全部判定为待重新抓取。
        if selected_languages == ["zh-CN"] and not settings.subtitle_language_filter.keep_unknown_language_enabled:
            self.profile_key = source_profile
        else:
            language_profile = "+".join(selected_languages) or "none"
            if settings.subtitle_language_filter.keep_unknown_language_enabled:
                language_profile += "+und"
            self.profile_key = source_profile + "|lang=" + language_profile

    def fetch(self, movie_number: str) -> AggregationResult:
        if not self.provider_factories:
            raise SubtitleProviderError("没有启用任何字幕来源")
        provider_results: list[ProviderResult] = []
        all_subtitles: list[DownloadedSubtitle] = []
        with ThreadPoolExecutor(max_workers=min(3, len(self.provider_factories))) as pool:
            future_map = {}
            for factory in self.provider_factories:
                provider = factory(self.settings)
                future_map[pool.submit(provider.fetch, movie_number)] = provider
            for future in as_completed(future_map):
                provider = future_map[future]
                try:
                    subtitles = tuple(future.result())
                    provider_results.append(ProviderResult(
                        provider_id=provider.provider_id,
                        provider_name=provider.provider_name, subtitles=subtitles,
                    ))
                    all_subtitles.extend(subtitles)
                except Exception as exc:
                    provider_results.append(ProviderResult(
                        provider_id=provider.provider_id, provider_name=provider.provider_name,
                        error=f"{type(exc).__name__}: {exc}",
                    ))
                finally:
                    close = getattr(provider, "close", None)
                    if callable(close): close()
        if provider_results and all(item.error for item in provider_results):
            details = "；".join(f"{item.provider_name}: {item.error}" for item in provider_results)
            raise SubtitleProviderError(f"所有字幕源均失败：{details}")
        seen_hashes: set[str] = set()
        unique: list[DownloadedSubtitle] = []
        for item in all_subtitles:
            if not language_allowed(item.language, self.settings):
                continue
            digest = hashlib.sha256(item.content).hexdigest()
            if digest in seen_hashes: continue
            seen_hashes.add(digest)
            unique.append(item)
        language_rank = {"zh-CN": 0, "zh-TW": 1, "en": 2, "ja": 3, "ko": 4, "und": 5}
        source_rank = {"xunlei": 0, "subtitlecat": 1, "avsubtitles": 2}
        unique.sort(key=lambda item: (
            language_rank.get(item.language, 6),
            source_rank.get(item.provider_id, 9), item.title.lower(),
        ))
        unique = unique[:self.settings.max_downloads_per_movie]
        return AggregationResult(
            subtitles=tuple(unique),
            providers=tuple(sorted(provider_results, key=lambda item: item.provider_id)),
            profile_key=self.profile_key,
        )




# ===== merged from state.py =====
"""多源字幕插件的持久化抓取状态；兼容旧版 SQLite 数据。"""

class SubtitleCatFetchState:
    def __init__(self, database_path: Path) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()
    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection
    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS movie_fetch_state (
                    movie_number TEXT PRIMARY KEY,
                    last_fetched_at TEXT NOT NULL,
                    profile_key TEXT NOT NULL DEFAULT ''
                )
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(movie_fetch_state)")}
            if "profile_key" not in columns:
                connection.execute(
                    "ALTER TABLE movie_fetch_state ADD COLUMN profile_key TEXT NOT NULL DEFAULT ''"
                )
            connection.commit()
        finally:
            connection.close()
    @staticmethod
    def _key(movie_number: str) -> str:
        normalized = (movie_number or "").strip().upper()
        if not normalized:
            raise ValueError("movie_number 不能为空")
        return normalized
    def has_fetched(self, movie_number: str, profile_key: str | None = None) -> bool:
        key = self._key(movie_number)
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT profile_key FROM movie_fetch_state WHERE movie_number = ? LIMIT 1",
                (key,),
            ).fetchone()
            if row is None:
                return False
            return profile_key is None or row[0] in ("", profile_key)
        finally:
            connection.close()
    def mark_fetched(
        self, movie_number: str, fetched_at: datetime, profile_key: str = ""
    ) -> None:
        key = self._key(movie_number)
        connection = self._connect()
        try:
            connection.execute("""
                INSERT INTO movie_fetch_state (movie_number, last_fetched_at, profile_key)
                VALUES (?, ?, ?)
                ON CONFLICT(movie_number) DO UPDATE SET
                    last_fetched_at = excluded.last_fetched_at,
                    profile_key = excluded.profile_key
            """, (key, fetched_at.isoformat(), profile_key))
            connection.commit()
        finally:
            connection.close()


# ===== merged from jobs.py =====
"""多源字幕聚合：手动单片任务与订阅影片定时任务。"""

_MANUAL_STAT_KEYS = (
    "source_matches", "xunlei_matches", "subtitlecat_matches", "avsubtitles_matches",
    "source_failed", "downloaded", "imported", "duplicate", "movie_not_found",
    "invalid_format", "failed",
)
_SUBSCRIBED_STAT_KEYS = (
    "subscribed", "eligible", "fetched", "skipped_old",
    "source_matches", "xunlei_matches", "subtitlecat_matches", "avsubtitles_matches",
    "source_failed", "downloaded", "imported", "duplicate", "movie_not_found",
    "invalid_format", "failed",
)

class FetchSubtitleParams(BaseModel):
    """手动抓取的唯一参数：宿主已有影片番号。"""
    movie_number: str = Field(min_length=1, max_length=64)
    @field_validator("movie_number")
    @classmethod
    def _normalize_number(cls, value: str) -> str:
        normalized = normalize_movie_number(value)
        if not normalized:
            raise ValueError("movie_number 不能为空")
        return normalized

def _new_stats(keys: tuple[str, ...]) -> dict[str, int]:
    return {key: 0 for key in keys}

def _utc_now() -> datetime:
    return datetime.now(timezone.utc)

def _snapshot_values(snapshot: Any) -> Mapping[str, Any]:
    values = getattr(snapshot, "values", None)
    return values if isinstance(values, Mapping) else {}

def _snapshot_movie_number(snapshot: Any, fallback: str) -> str:
    return str(_snapshot_values(snapshot).get("movie_number") or fallback)

def _parse_release_date(value: Any) -> date | None:
    if isinstance(value, datetime): return value.date()
    if isinstance(value, date): return value
    if isinstance(value, str):
        try: return date.fromisoformat(value.strip()[:10])
        except ValueError: return None
    return None

def _subtract_calendar_months(value: date, months: int) -> date:
    month_index = value.year * 12 + value.month - 1 - months
    year, month_index = divmod(month_index, 12)
    month = month_index + 1
    return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))

def _is_old_release(value: Any, *, now: datetime, months: int) -> bool:
    release_date = _parse_release_date(value)
    if release_date is None: return False
    return release_date <= _subtract_calendar_months(now.date(), months)

def _state_for(context: PluginContext) -> SubtitleCatFetchState:
    return SubtitleCatFetchState(context.data_dir / "fetch_state.sqlite3")

def _record_import_result(stats: dict[str, int], status: SubtitleImportStatus) -> None:
    if status == SubtitleImportStatus.IMPORTED: stats["imported"] += 1
    elif status == SubtitleImportStatus.DUPLICATE: stats["duplicate"] += 1
    elif status == SubtitleImportStatus.MOVIE_NOT_FOUND: stats["movie_not_found"] += 1
    elif status == SubtitleImportStatus.INVALID_FORMAT: stats["invalid_format"] += 1
    else: stats["failed"] += 1

def _record_provider_stats(stats: dict[str, int], result: AggregationResult) -> None:
    for provider in result.providers:
        key = f"{provider.provider_id}_matches"
        if key in stats: stats[key] += len(provider.subtitles)
        if provider.error: stats["source_failed"] += 1
    stats["source_matches"] += len(result.subtitles)
    stats["downloaded"] += len(result.subtitles)

def _safe_filename(value: str, fallback: str) -> str:
    name = Path(value or "").name
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    if not name or "." not in name: name = fallback
    return name[:180]

def _import_subtitles(
    context: PluginContext,
    movie_number: str,
    subtitles,
    reporter,
    stats: dict[str, int],
    *,
    progress_current: int | None,
    progress_total: int,
    progress_prefix: str = "导入字幕",
) -> None:
    for index, item in enumerate(subtitles, start=1):
        fallback = f"{movie_number}.{item.provider_id}.{index}.srt"
        filename = _safe_filename(item.filename, fallback)
        result = context.import_subtitle(
            movie_number, item.content, filename,
            language=None if item.language == "und" else item.language,
        )
        _record_import_result(stats, result.status)
        reporter.emit(
            current=index if progress_current is None else progress_current,
            total=progress_total,
            text=_tr(context, "progress.importing", "导入字幕 {current}/{total} · {provider}", current=index, total=len(subtitles), provider=item.provider_name),
            summary_patch=stats,
        )

def _iter_subscribed_movies(context: PluginContext):
    """按 Host API 的 id 游标遍历并筛出已订阅影片。"""
    after_id = 0
    while True:
        page = context.movies.list_page(after_id=after_id, limit=500)
        for snapshot in page.items:
            if _snapshot_values(snapshot).get("is_subscribed") is True:
                yield snapshot
        if page.next_cursor is None: return
        if page.next_cursor <= after_id:
            raise RuntimeError("宿主影片分页游标没有向前推进")
        after_id = page.next_cursor

def _log_provider_results(logger, result: AggregationResult, movie_number: str) -> None:
    for provider in result.providers:
        if provider.error:
            logger.warning(
                "字幕来源失败 movie_number={} provider={} error={}",
                movie_number, provider.provider_name, provider.error,
            )
        else:
            logger.info(
                "字幕来源完成 movie_number={} provider={} matches={}",
                movie_number, provider.provider_name, len(provider.subtitles),
            )

def _tr(context: PluginContext, key: str, default: str, **params: Any) -> str:
    """Translate plugin runtime text using the host request/task locale."""
    try:
        return context.i18n.t(key, default=default, **params)
    except Exception:
        return default.format(**params) if params else default


def build_jobs(
    context: PluginContext, *, settings: SubtitleCatSettings
) -> tuple[JobDefinition, ...]:
    """保留原任务 key，升级后原有定时计划与任务入口继续有效。"""
    def run_fetch(reporter, params: dict[str, Any]) -> dict[str, int]:
        parsed = FetchSubtitleParams.model_validate(params)
        movie_number = parsed.movie_number
        logger = context.get_task_logger("subtitlecat-fetch")
        stats = _new_stats(_MANUAL_STAT_KEYS)
        snapshots = context.movies.find_by_numbers([movie_number])
        if not snapshots:
            stats["movie_not_found"] = 1
            reporter.emit(current=0, total=0, text=_tr(context, "progress.movie_not_found", "影片不存在：{movie_number}", movie_number=movie_number), summary_patch=stats)
            return stats
        canonical = _snapshot_movie_number(snapshots[0], movie_number)
        logger.info(_tr(context, "progress.search_started", "开始多源字幕搜索：{movie_number}", movie_number=canonical))
        aggregator = SubtitleAggregator(settings)
        result = aggregator.fetch(canonical)
        _log_provider_results(logger, result, canonical)
        _record_provider_stats(stats, result)
        reporter.emit(
            current=0, total=len(result.subtitles),
            text=_tr(context, "progress.search_complete", "多源搜索完成，找到 {count} 份字幕", count=len(result.subtitles)),
            summary_patch=stats,
        )
        _import_subtitles(
            context, canonical, result.subtitles, reporter, stats,
            progress_current=None, progress_total=len(result.subtitles),
        )
        # 至少一份字幕成功导入，即视为本次抓取完成；其他来源失败不阻止写入标记。
        if stats["imported"] + stats["duplicate"] > 0:
            _state_for(context).mark_fetched(canonical, _utc_now(), result.profile_key)
        return stats

    def run_subscribed(reporter, _params: dict[str, Any]) -> dict[str, int]:
        logger = context.get_task_logger("subtitlecat-subscribed-fetch")
        stats = _new_stats(_SUBSCRIBED_STAT_KEYS)
        snapshots = list(_iter_subscribed_movies(context))
        total = len(snapshots)
        stats["subscribed"] = total
        reporter.emit(current=0, total=total, text=_tr(context, "progress.subscribed_found", "发现 {count} 部已订阅影片", count=total), summary_patch=stats)
        if not snapshots: return stats
        state = _state_for(context)
        now = _utc_now()
        aggregator = SubtitleAggregator(settings)
        for index, snapshot in enumerate(snapshots, start=1):
            values = _snapshot_values(snapshot)
            movie_number = _snapshot_movie_number(snapshot, "")
            if not movie_number:
                stats["failed"] += 1
                reporter.emit(current=index, total=total, text=_tr(context, "progress.snapshot_missing_number", "影片快照缺少番号"), summary_patch=stats)
                continue
            if state.has_fetched(movie_number, aggregator.profile_key) and _is_old_release(
                values.get("release_date"), now=now, months=settings.release_age_months
            ):
                stats["skipped_old"] += 1
                reporter.emit(current=index, total=total, text=_tr(context, "progress.skip_old", "跳过老片：{movie_number}", movie_number=movie_number), summary_patch=stats)
                continue
            stats["eligible"] += 1
            logger.info("开始多源字幕搜索 movie_number={}", movie_number)
            try:
                result = aggregator.fetch(movie_number)
            except Exception:
                stats["failed"] += 1
                logger.exception("多源字幕搜索失败 movie_number={}", movie_number)
                reporter.emit(current=index, total=total, text=_tr(context, "progress.search_failed", "搜索失败：{movie_number}", movie_number=movie_number), summary_patch=stats)
                continue
            stats["fetched"] += 1
            _record_provider_stats(stats, result)
            _log_provider_results(logger, result, movie_number)
            reporter.emit(
                current=index, total=total,
                text=_tr(context, "progress.movie_matches", "{movie_number}：找到 {count} 份字幕", movie_number=movie_number, count=len(result.subtitles)),
                summary_patch=stats,
            )
            successful_before = stats["imported"] + stats["duplicate"]
            _import_subtitles(
                context, movie_number, result.subtitles, reporter, stats,
                progress_current=index, progress_total=total,
                progress_prefix=_tr(context, "progress.processing_movie", "处理 {movie_number}", movie_number=movie_number),
            )
            # 导入成功或识别为重复均代表当前影片已有有效字幕；使用本轮增量避免累计统计误标记。
            if stats["imported"] + stats["duplicate"] > successful_before:
                state.mark_fetched(movie_number, _utc_now(), result.profile_key)
        return stats

    return (
        JobDefinition(
            task_key="sakuramedia_subtitlecat_fetch",
            log_name="subtitlecat-fetch",
            cli_name="fetch-subtitlecat",
            cli_help="多源搜索并导入单部影片字幕",
            cli_help_i18n={"zh-CN": "多源搜索并导入单部影片字幕", "en": "Search all enabled sources and import subtitles for one movie"},
            manual_only=True,
            params_schema=FetchSubtitleParams,
            handler=run_fetch,
        ),
        JobDefinition(
            task_key="sakuramedia_subtitlecat_fetch_subscribed",
            log_name="subtitlecat-subscribed-fetch",
            cli_name="fetch-subscribed-subtitlecat",
            cli_help="定时多源抓取所有已订阅影片字幕",
            cli_help_i18n={"zh-CN": "定时多源抓取所有已订阅影片字幕", "en": "Scheduled multi-source subtitle search for all subscribed movies"},
            default_cron="0 3 * * *",
            handler=run_subscribed,
        ),
    )


# ===== merged from plugin.py =====
"""SakuraMedia 多源字幕聚合插件入口。"""

__version__ = json.loads(
    (Path(__file__).resolve().parent / "manifest.json").read_text(encoding="utf-8")
)["version"]
PLUGIN_ID = "sakuramedia_subtitlecat"
DISPLAY_NAME = "SakuraMedia 多源字幕聚合"

def register(context: PluginContext) -> PluginRegistration:
    settings = SubtitleCatSettings.model_validate(context.settings)
    return PluginRegistration(
        plugin_id=PLUGIN_ID,
        display_name=DISPLAY_NAME,
        display_name_i18n={"zh-CN": "SakuraMedia 多源字幕聚合", "en": "SakuraMedia Multi-Source Subtitles"},
        version=__version__,
        host_api_version=HOST_API_VERSION,
        jobs=build_jobs(context, settings=settings),
    )
