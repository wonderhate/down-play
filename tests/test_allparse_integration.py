from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from allparse_pack.allparse_client import (
    AllParseClient,
    AllParseError,
    ParsedMediaAsset,
    ParsedMediaResult,
    build_signed_media_url,
    extract_url,
    headers_for_media_url,
    sanitize_title,
)
from allparse_pack.allparse_sidecar import AllParseSidecarManager
from allparse_pack.cards import AllParseDraftCard
from allparse_pack.config import allparseConfig
from allparse_pack.pack import AllParsePack
from allparse_pack.task import AllParseAssetStep, AllParseTask, bindRuntimeCallbacks, buildAllParseTask
from allparse_pack.url_router import (
    ENGINE_ALLPARSE,
    ENGINE_AUTO,
    ENGINE_NATIVE,
    is_allparse_supported_url,
    is_excluded_url,
    parse_excluded_domains,
    route_parse,
)
from app.models.pack import PackServices, TaskParser
from app.models.task import Task, TaskError, TaskOptions


class _StubPack:
    def __init__(self, pack_id: str):
        self.packId = pack_id


class _StubParser(TaskParser):
    def __init__(self, pack_id: str, match_fn, parse_fn, priority: int = 50):
        super().__init__(_StubPack(pack_id))
        self._match_fn = match_fn
        self._parse_fn = parse_fn
        self.priority = priority

    def match(self, options: TaskOptions) -> bool:
        return self._match_fn(options)

    async def parse(self, options: TaskOptions) -> Task:
        return await self._parse_fn(options)


def test_extract_url_and_sanitize_title():
    douyin_share = "4.82 复制打开抖音，看看【测试作者】的作品 https://v.douyin.com/iRNBho6u/ 精彩瞬间！"
    assert extract_url(douyin_share) == "https://v.douyin.com/iRNBho6u/"

    xhs_share = "夏日旅行攻略 http://xhslink.com/a/xyz987，复制本条信息打开小红书"
    assert extract_url(xhs_share) == "http://xhslink.com/a/xyz987"

    assert extract_url("没有链接的纯文本") is None
    assert sanitize_title('测试:标题/含*非法?字符"<>|') == "测试 标题 含 非法 字符"


def test_headers_and_signed_media_url():
    dy_headers = headers_for_media_url("https://v26-web.douyinvod.com/abc.mp4")
    assert dy_headers.get("Referer") == "https://www.douyin.com/"
    assert "User-Agent" in dy_headers

    xhs_headers = headers_for_media_url("https://sns-img-bd.xhscdn.com/pic.jpg")
    assert "Referer" not in xhs_headers

    signed = build_signed_media_url(
        "https://v26-web.douyinvod.com/abc.mp4",
        "http://127.0.0.1:18888",
        "test-secret",
        title="hello",
    )
    assert signed.startswith("http://127.0.0.1:18888/media?")
    assert "u=" in signed and "exp=" in signed and "sig=" in signed


def test_album_multi_asset_creates_subfolder_task(tmp_path: Path):
    result = ParsedMediaResult(
        source_url="https://www.xiaohongshu.com/explore/123",
        platform="xhs",
        title="夏日探店合集",
        author="博主A",
        item_id="123",
        kind="album",
        assets=[
            ParsedMediaAsset(
                url="https://sns-img-bd.xhscdn.com/1.jpg",
                proxy_url="http://127.0.0.1:7777/media?u=1",
                media_type="image",
                filename="01_夏日探店合集.jpg",
                headers={"User-Agent": "UA"},
                size=1024,
            ),
            ParsedMediaAsset(
                url="https://sns-img-bd.xhscdn.com/2.jpg",
                proxy_url="http://127.0.0.1:7777/media?u=2",
                media_type="image",
                filename="02_夏日探店合集.jpg",
                headers={"User-Agent": "UA"},
                size=2048,
            ),
        ],
    )
    options = TaskOptions(url=result.source_url, outputFolder=tmp_path)
    task = buildAllParseTask(result, options)

    assert task.isOutputFolder is True
    assert task.name == "夏日探店合集"
    assert task.files is not None and len(task.files) == 2
    assert len(task.steps) == 2
    assert task.fileSize == 3072
    assert task.toFilePath(0) == tmp_path / "夏日探店合集" / "01_夏日探店合集.jpg"
    assert task.toFilePath(1) == tmp_path / "夏日探店合集" / "02_夏日探店合集.jpg"
    assert task.steps[0].outputPath == str(tmp_path / "夏日探店合集" / "01_夏日探店合集.jpg")


@pytest.mark.asyncio
async def test_url_router_native_priority_fallback_and_force():
    calls: list[str] = []

    async def fake_bili_ok(opts: TaskOptions) -> Task:
        calls.append("bili")
        return Task(name="bili.mp4", url=opts.url, packId="bili")

    async def fake_bili_fail(opts: TaskOptions) -> Task:
        calls.append("bili_fail")
        raise TaskError("B站解析失败")

    async def fake_http_ok(opts: TaskOptions) -> Task:
        calls.append("http")
        return Task(name="file.mp4", url=opts.url, packId="http")

    async def fake_allparse(opts: TaskOptions) -> Task:
        calls.append("allparse")
        return AllParseTask(name="ap.mp4", url=opts.url, platform="douyin")

    fake_pack = SimpleNamespace(
        packId="allparse",
        config=SimpleNamespace(
            mode=SimpleNamespace(value="sidecar"),
            excludedDomains=SimpleNamespace(value="bilibili.com, b23.tv"),
            fallbackOnNativeError=SimpleNamespace(value=True),
        ),
        sidecar=SimpleNamespace(platform_hosts={"douyin.com", "v.douyin.com", "xhslink.com"}),
        parseWithAllParse=fake_allparse,
    )

    bili_parser = _StubParser("bili", lambda o: "bilibili.com" in o.url, fake_bili_ok, priority=50)
    http_parser = _StubParser("http", lambda o: o.url.startswith("http"), fake_http_ok, priority=100)

    # 1. B站默认走原生，不触发 ALLParse
    calls.clear()
    task = await route_parse(TaskOptions(url="https://www.bilibili.com/video/BV1xx411c7mD"), [bili_parser, http_parser], fake_pack)
    assert task.packId == "bili"
    assert calls == ["bili"]

    # 2. B站强制 ALLParse -> 直接走 ALLParse
    calls.clear()
    task = await route_parse(
        TaskOptions(url="https://www.bilibili.com/video/BV1xx411c7mD", parseEngine=ENGINE_ALLPARSE),
        [bili_parser, http_parser],
        fake_pack,
    )
    assert task.packId == "allparse"
    assert calls == ["allparse"]

    # 3. B站原生失败 + 开启兜底 -> 自动转发 ALLParse
    calls.clear()
    failing_bili = _StubParser("bili", lambda o: "bilibili.com" in o.url, fake_bili_fail, priority=50)
    task = await route_parse(
        TaskOptions(url="https://www.bilibili.com/video/BV1xx411c7mD", parseEngine=ENGINE_AUTO),
        [failing_bili, http_parser],
        fake_pack,
    )
    assert task.packId == "allparse"
    assert calls == ["bili_fail", "allparse"]

    # 4. 抖音带中文分享口令 -> 自动提取 URL 并交由 ALLParse
    calls.clear()
    task = await route_parse(
        TaskOptions(url="复制打开抖音 https://v.douyin.com/iRNBho6u/ 看看"),
        [bili_parser, http_parser],
        fake_pack,
    )
    assert task.packId == "allparse"
    assert task.url == "https://v.douyin.com/iRNBho6u/"
    assert calls == ["allparse"]

    # 5. 强制仅原生 -> 不走 ALLParse
    calls.clear()
    task = await route_parse(
        TaskOptions(url="https://v.douyin.com/iRNBho6u/", parseEngine=ENGINE_NATIVE),
        [bili_parser, http_parser],
        fake_pack,
    )
    assert task.packId == "http"
    assert calls == ["http"]


@pytest.mark.asyncio
async def test_step_403_proxy_fallback_and_410_refresh():
    step = AllParseAssetStep(
        stepIndex=1,
        url="https://v26-web.douyinvod.com/direct.mp4",
        sourceUrl="https://v.douyin.com/abc/",
        proxyUrl="http://127.0.0.1:7777/media?u=signed",
        assetIndex=0,
    )
    visited_urls: list[str] = []

    async def fake_http_run(self, reportSpeed, waitForSpeedLimit):
        visited_urls.append(self.url)
        if "direct.mp4" in self.url:
            raise TaskError("服务器返回了错误（{status}）", status=403)

    bindRuntimeCallbacks(None, None)
    with patch("http_pack.task.HttpTaskStep.run", new=fake_http_run):
        await step.run(lambda _: None, AsyncMock())
    assert visited_urls == [
        "https://v26-web.douyinvod.com/direct.mp4",
        "http://127.0.0.1:7777/media?u=signed",
    ]

    # 410 过期直链 -> 触发刷新回调
    step2 = AllParseAssetStep(
        stepIndex=1,
        url="https://v26-web.douyinvod.com/expired.mp4",
        sourceUrl="https://v.douyin.com/abc/",
        proxyUrl="",
        assetIndex=0,
    )
    visited2: list[str] = []

    async def fake_http_run_410(self, reportSpeed, waitForSpeedLimit):
        visited2.append(self.url)
        if "expired.mp4" in self.url:
            raise TaskError("服务器返回了错误（{status}）", status=410)

    async def fake_refresh(source_url: str, asset_index: int):
        return ParsedMediaAsset(
            url="https://v26-web.douyinvod.com/refreshed.mp4",
            proxy_url="",
            media_type="video",
            filename="refreshed.mp4",
            headers={"Referer": "https://www.douyin.com/"},
        )

    bindRuntimeCallbacks(fake_refresh, None)
    try:
        with patch("http_pack.task.HttpTaskStep.run", new=fake_http_run_410):
            await step2.run(lambda _: None, AsyncMock())
        assert visited2 == [
            "https://v26-web.douyinvod.com/expired.mp4",
            "https://v26-web.douyinvod.com/refreshed.mp4",
        ]
    finally:
        bindRuntimeCallbacks(None, None)


@pytest.mark.asyncio
async def test_sidecar_lifecycle_real_binary(tmp_path: Path):
    sidecar = AllParseSidecarManager(config_dir=tmp_path / "allparse")
    try:
        ok = await sidecar.configure("sidecar")
        assert ok is True, f"Sidecar failed to start: {sidecar.last_error}"
        assert sidecar.is_running()
        assert sidecar.base_url.startswith("http://127.0.0.1:")
        pid = sidecar._proc.pid if sidecar._proc else None
        assert pid is not None

        client = sidecar.build_client()
        assert await client.health_check() is True
        platforms = await client.get_platforms()
        names = {p["platform"] for p in platforms}
        assert {"douyin", "xhs", "kuaishou", "weibo", "twitter", "instagram", "tiktok"}.issubset(names)

        # 验证错误映射：无效 URL 返回结构化 AllParseError
        with pytest.raises(AllParseError) as exc_info:
            await client.parse("https://example.com/not-a-supported-platform")
        assert exc_info.value.code in {"UNSUPPORTED_PLATFORM", "INVALID_URL"}
        assert str(exc_info.value)

        # 切换到远程不可达地址 -> 优雅报错且不阻塞
        ok_remote = await sidecar.configure("remote", "http://127.0.0.1:1", "bad-key")
        assert ok_remote is False
        assert sidecar.state == "error"
        assert sidecar._proc is None

        # 切换到禁用模式 -> ensure_ready 抛出结构化异常
        await sidecar.configure("disabled")
        assert sidecar.state == "disabled"
        with pytest.raises(AllParseError) as exc_disabled:
            await sidecar.ensure_ready()
        assert exc_disabled.value.code == "SERVICE_UNAVAILABLE"
    finally:
        sidecar.stop()


def test_draft_dialog_and_setting_group_ui(qtbot):
    from PySide6.QtWidgets import QWidget
    from app.services.category_service import CategoryService
    from app.services.task_draft import TaskDraft
    from app.view.dialogs.task_draft import TaskDraftDialog

    host = QWidget()
    host.resize(1000, 700)
    qtbot.addWidget(host)

    runner = SimpleNamespace(submit=lambda coro, **kw: (coro.close(), "id")[1], cancel=lambda _id: None)
    feature_service = SimpleNamespace(
        fileTypes=lambda: [],
        match=lambda url: True,
        parse=AsyncMock(),
        draftCard=lambda task, parent: AllParseDraftCard(task, CategoryService(), runner, lambda _t: None, parent),
    )
    draft = TaskDraft(runner, feature_service, lambda t, a: True)
    dialog = TaskDraftDialog(draft, feature_service, CategoryService(), parent=host)

    # 引擎下拉框三项齐全
    assert dialog.engineCombo.count() == 3
    assert dialog.engineCombo.itemData(0) == "auto"
    assert dialog.engineCombo.itemData(1) == "native"
    assert dialog.engineCombo.itemData(2) == "allparse"

    # 分享口令提取
    dialog.urlEdit.setPlainText("4.82 复制打开抖音 https://v.douyin.com/iRNBho6u/ 看看")
    assert dialog._urls() == ["https://v.douyin.com/iRNBho6u/"]

    # DraftCard 立即播放按钮发射 playRequested
    video_task = AllParseTask(
        name="demo.mp4",
        url="https://v.douyin.com/iRNBho6u/",
        platform="douyin",
        mediaKind="video",
        playUrl="https://v26-web.douyinvod.com/demo.mp4",
        playHeaders={"Referer": "https://www.douyin.com/"},
    )
    played: list[tuple] = []
    dialog.playRequested.connect(lambda u, t, h: played.append((u, t, h)))
    dialog._onParseSucceeded(video_task.url, video_task)
    card = dialog.draftGroup._cardByUrl[video_task.url]
    assert isinstance(card, AllParseDraftCard)
    assert card._playButton is not None
    card._playButton.click()
    assert len(played) == 1
    assert played[0][0] == "https://v26-web.douyinvod.com/demo.mp4"
    assert played[0][1] == "demo.mp4"

    # 设置分组卡片可正常构建
    sidecar = AllParseSidecarManager()
    allparseConfig._sidecar = sidecar
    groups = allparseConfig.settingGroups(dialog)
    assert len(groups) == 1
    assert groups[0].objectName() == "allparse"
