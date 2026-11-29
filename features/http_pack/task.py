from __future__ import annotations

import asyncio
import errno
import os
from asyncio import TaskGroup, CancelledError
from collections.abc import Awaitable, Callable, AsyncIterator
from contextlib import aclosing, asynccontextmanager, suppress
from dataclasses import field, dataclass
from pathlib import Path
from struct import unpack, pack

from loguru import logger
from wreq import HeaderMap, Response, exceptions

from app.client import buildClient, toEmulation
from app.config.cfg import cfg
from app.models.task import Task, TaskError, TaskStep, TaskStatus, SpecialFileSize
from app.platform.sysio import ftruncate, pwrite

RESPONSE_TIMEOUT = 15
STREAM_READ_TIMEOUT = 15
RETRY_DELAY = 1
MAX_RETRY_DELAY = 10
PERMANENT_STATUS = frozenset({400, 401, 403, 404, 405, 410, 451})
FATAL_IO_ERRNO = frozenset({errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EIO})


class PermanentDownloadError(Exception):
    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


class RangeNotSupportedError(Exception):
    pass


class RetryableResponseError(Exception):
    pass


class UnexpectedHttpStatus(RetryableResponseError):
    pass


RETRYABLE_NETWORK_ERRORS = (
    TimeoutError, exceptions.TimeoutError, exceptions.ConnectionError, exceptions.ConnectionResetError,
    exceptions.ProxyConnectionError, exceptions.BodyError, exceptions.RequestError, exceptions.DecodingError,
    RetryableResponseError,
)


def parseRange(contentRange: bytes) -> tuple[int, int, int] | None:
    unit, _, spec = contentRange.strip().partition(b" ")
    span, _, size = spec.partition(b"/")
    first, _, last = span.partition(b"-")
    if unit.lower() != b"bytes" or not (first.isdigit() and last.isdigit() and size.isdigit()):
        return None
    start, end, total = int(first), int(last), int(size)
    return (start, end, total) if start <= end < total else None


def matchRange(contentRange: bytes, start: int, end: int, total: int | None) -> bool:
    received = parseRange(contentRange)
    return received is not None and received[0] == start and received[1] <= end and total in {None, received[2]}


async def readChunks(response: Response) -> AsyncIterator[memoryview]:
    async with response.stream() as stream:
        while True:
            try:
                async with asyncio.timeout(STREAM_READ_TIMEOUT):
                    chunk = await anext(stream)
            except StopAsyncIteration:
                return
            if chunk and not isinstance(chunk, HeaderMap):
                yield chunk


@dataclass
class HttpSubworker:
    index: int
    start: int
    end: int
    receivedBytes: int = 0

    @property
    def position(self) -> int:
        return self.start + self.receivedBytes


@dataclass(kw_only=True, eq=False)
class HttpTask(Task):
    packId: str = "http"
    canEdit = True

    def relink(self, newTask: Task) -> None:
        if newTask.packId not in {"http", "github", "zip", "ffmpeg"}:
            raise TaskError("该链接不能用于更换")
        old, new = self.steps[0], newTask.steps[0]
        if not new.canUseRangeRequests:
            raise TaskError("该链接不能用于更换")
        if self.fileSize <= 0 or new.fileSize != self.fileSize:
            raise TaskError("新链接的内容与原任务不同，请重新添加任务")
        if type(new) is not HttpTaskStep and newTask.packId != "github":
            new = HttpTaskStep(
                stepIndex=old.stepIndex,
                url=new.url,
                fileSize=new.fileSize,
                headers=dict(new.headers),
                clientProfile=new.clientProfile,
                userAgent=new.userAgent,
                subworkerCount=new.subworkerCount,
                canUseRangeRequests=new.canUseRangeRequests,
                lastModified=new.lastModified,
            )
        new.status = TaskStatus.PAUSED if old.status in {TaskStatus.RUNNING, TaskStatus.FAILED} else old.status
        new.progress, new.receivedBytes = old.progress, old.receivedBytes
        new._bindTask(self)
        self.url = newTask.url
        self.packId = "github" if newTask.packId == "github" or type(new) is not HttpTaskStep else "http"
        self.steps[0] = new
        self.updateStatus()


@dataclass(kw_only=True)
class HttpTaskStep(TaskStep):
    url: str = ""
    fileSize: int = 0
    headers: dict[str, str] = field(default_factory=dict)
    clientProfile: str = ""
    userAgent: str = ""
    subworkerCount: int = 8
    canUseRangeRequests: bool = False
    httpByteOffset: int = 0
    lastModified: str = ""
    filePath: str = ""
    isAccelerated: bool = False
    isFinishing: bool = field(default=False, init=False, repr=False)
    subworkers: list[HttpSubworker] = field(default_factory=list, repr=False)

    def rangeStep(self, start: int, end: int, path: Path) -> HttpTaskStep:
        isSmall = end - start < cfg.maxReassignSize.value * 1024
        step = HttpTaskStep(
            stepIndex=self.stepIndex,
            url=self.url,
            headers=dict(self.headers),
            clientProfile=self.clientProfile,
            userAgent=self.userAgent,
            subworkerCount=1 if isSmall else self.subworkerCount,
            canUseRangeRequests=True,
            httpByteOffset=start,
            fileSize=end - start,
            filePath=str(path),
        )
        step._bindTask(self.task)
        return step

    @property
    def canPause(self) -> bool:
        return self.canUseRangeRequests

    def finish(self) -> None:
        """可从任意线程调用，读循环在下一个数据块或读超时时收尾。"""
        self.isFinishing = True

    def setOptions(self, options: dict) -> None:
        if "headers" in options:
            self.headers = options["headers"]
        if "clientProfile" in options:
            self.clientProfile = options["clientProfile"]
        if "userAgent" in options:
            self.userAgent = options["userAgent"]
        if "subworkerCount" in options:
            self.subworkerCount = options["subworkerCount"]

    @property
    def outputPath(self) -> str:
        return self.filePath or self.task.outputPath

    @property
    def recordPath(self) -> Path:
        return Path(f"{self.outputPath}.ghd")

    def _loadRecord(self) -> list[HttpSubworker]:
        if not self.recordPath.exists():
            return []
        try:
            subworkers = []
            outputSize = Path(self.outputPath).stat().st_size
            with open(self.recordPath, "rb") as f:
                nextStart = 0
                while data := f.read(24):
                    start, position, end = unpack("<QQQ", data)
                    if (start != nextStart or not start <= position <= end + 1 or start > end
                            or (position > start and position > outputSize)):
                        return []
                    subworkers.append(HttpSubworker(
                        index=len(subworkers), start=start, end=end,
                        receivedBytes=position - start,
                    ))
                    nextStart = end + 1
            if nextStart != self.fileSize:
                return []
            return subworkers
        except Exception as e:
            logger.opt(exception=e).error("恢复下载分片失败 {}", self.outputPath)
            return []

    def _saveRecord(self) -> None:
        if not self.canUseRangeRequests or self.fileSize <= 0:
            return
        record = self.recordPath
        pending = record.with_suffix(".ghd.tmp")
        try:
            pending.write_bytes(b"".join(pack("<QQQ", sw.start, sw.position, sw.end) for sw in self.subworkers))
            pending.replace(record)
        except OSError as error:
            logger.warning("保存下载进度失败 {}: {}", self.outputPath, error)

    def _buildSubworkers(self) -> list[HttpSubworker]:
        if not self.canUseRangeRequests:
            return [HttpSubworker(index=0, start=0, end=SpecialFileSize.NOT_SUPPORTED)]

        if self.fileSize == SpecialFileSize.UNKNOWN:
            return [HttpSubworker(index=0, start=0, end=SpecialFileSize.UNKNOWN)]

        # 其余分片待首个响应到达后再拆分
        return [HttpSubworker(index=0, start=0, end=self.fileSize - 1)]

    def _deleteRecord(self) -> None:
        try:
            if self.recordPath.is_file() or self.recordPath.is_symlink():
                self.recordPath.unlink()
        except Exception as e:
            logger.opt(exception=e).error("删除进度文件失败 {}", self.recordPath)

    def _splitSlowest(self, count: int = 2) -> list[HttpSubworker]:
        slowest = max(self.subworkers, key=lambda sw: sw.end - sw.position + 1)
        remainingBytes = slowest.end - slowest.position + 1
        count = min(count, remainingBytes)
        if count < 2:
            return []

        base, remainder = divmod(remainingBytes, count)
        oldEnd = slowest.end
        slowest.end = slowest.position + base + remainder - 1

        newSubworkers = []
        start = slowest.end + 1
        for _ in range(count - 1):
            newSubworkers.append(HttpSubworker(index=len(self.subworkers) + len(newSubworkers), start=start, end=start + base - 1))
            start += base
        newSubworkers[-1].end = oldEnd
        index = self.subworkers.index(slowest) + 1
        self.subworkers[index:index] = newSubworkers
        return newSubworkers

    def _emptyRightOf(self, subworker: HttpSubworker) -> HttpSubworker | None:
        """右侧分片尚未收到数据时返回它。"""
        index = self.subworkers.index(subworker) + 1
        if index < len(self.subworkers) and not self.subworkers[index].receivedBytes:
            return self.subworkers[index]
        return None

    def _reassignSubworker(self) -> None:
        if self.fileSize <= 0:
            return
        slowest = max(self.subworkers, key=lambda sw: sw.end - sw.position + 1)
        if slowest.end - slowest.position + 1 < cfg.maxReassignSize.value * 1024:
            return
        for newSw in self._splitSlowest():
            self._taskGroup.create_task(self._runSubworker(newSw, self._fd))

    def _autoSpeedUp(self) -> None:
        if self.isAccelerated or not cfg.autoSpeedUp.value:
            return

        self._speedHistory.append(self.speed)
        if len(self._speedHistory) > 5:
            self._speedHistory.pop(0)
        if len(self._speedHistory) < 5:
            return

        avgSpeed = sum(self._speedHistory) / len(self._speedHistory)
        if avgSpeed == 0:
            return

        maxDeviation = max(abs(s - avgSpeed) / avgSpeed for s in self._speedHistory)
        if maxDeviation > 0.15:
            return

        if self._accelCheckTime == 0:
            self._accelInitialWorkers = len(self.subworkers)
            self._accelInitialSpeed = avgSpeed
            self._accelCheckTime = asyncio.get_running_loop().time()
            for _ in range(4):
                self._reassignSubworker()
        else:
            elapsed = asyncio.get_running_loop().time() - self._accelCheckTime
            if elapsed <= 5:
                return

            workerRatio = (len(self.subworkers) - self._accelInitialWorkers) / self._accelInitialWorkers
            speedRatio = (avgSpeed - self._accelInitialSpeed) / self._accelInitialSpeed

            # 新分片均被拒绝时，同样视为加速无效
            if workerRatio <= 0 or speedRatio < 0.8 * workerRatio:
                self.isAccelerated = True
                logger.info("自动加速已禁用，subworker 增加比: {:.2%}, 速度提升比: {:.2%}",
                            workerRatio, speedRatio)
            else:
                self._accelCheckTime = 0
                logger.info("继续自动加速，subworker 增加比: {:.2%}, 速度提升比: {:.2%}",
                            workerRatio, speedRatio)

    async def _supervise(self) -> None:
        self.receivedBytes = sum(sw.receivedBytes for sw in self.subworkers)
        while True:
            self._saveRecord()
            receivedBytes = sum(sw.receivedBytes for sw in self.subworkers)
            self.speed = max(0, receivedBytes - self.receivedBytes)
            self.receivedBytes = receivedBytes
            self.progress = receivedBytes / self.fileSize * 100 if self.fileSize > 0 else 0
            self._autoSpeedUp()
            await asyncio.sleep(1)

    @asynccontextmanager
    async def _openResponse(self, headers: dict, isRanged: bool) -> AsyncIterator[Response]:
        client = buildClient(emulation=self._emulation, userAgent=self.userAgent or None, readTimeout=STREAM_READ_TIMEOUT)
        try:
            for url in dict.fromkeys((self._effectiveUrl, self.url)):
                async with asyncio.timeout(RESPONSE_TIMEOUT):
                    response = await client.get(url, headers=headers)
                async with response:
                    status = response.status.as_int()
                    if status in PERMANENT_STATUS or response.headers.contains_key("cf-mitigated"):
                        if url != self.url:
                            self._effectiveUrl = self.url
                            continue
                        raise PermanentDownloadError(status)
                    if isRanged and status in {200, 416}:
                        if url != self.url:
                            self._effectiveUrl = self.url
                            continue
                        raise RangeNotSupportedError()
                    if status != (206 if isRanged else 200):
                        raise UnexpectedHttpStatus(f"HTTP {status}")
                    self._effectiveUrl = str(response.url)
                    yield response
                    return
        finally:
            client.close()

    def _mergeEmptyRight(self, subworker: HttpSubworker, bytesNeeded: int) -> None:
        while subworker.end < subworker.position + bytesNeeded - 1 and (right := self._emptyRightOf(subworker)):
            subworker.end = right.end
            self.subworkers.remove(right)

    async def _downloadAttempt(self, subworker: HttpSubworker, fd: int) -> None:
        hasKnownSize = self.fileSize > 0
        shouldConfirmSize = (self.canUseRangeRequests and hasKnownSize and isinstance(self.task, HttpTask)
                             and self.subworkers == [subworker] and subworker.position == 0)
        isRanged = self.canUseRangeRequests and not shouldConfirmSize
        headers = dict(self._effectiveHeaders)
        httpPos = self.httpByteOffset + subworker.position
        httpEnd = self.httpByteOffset + self.fileSize - 1
        if self.canUseRangeRequests:
            headers["accept-encoding"] = "identity"
        if isRanged:
            headers["range"] = f"bytes={httpPos}-{httpEnd if hasKnownSize else ''}"

        async with self._openResponse(headers, isRanged) as response:
            if subworker not in self.subworkers:
                return
            contentLength = response.content_length
            responseEnd = None
            if isRanged:
                actual = parseRange(bytes(response.headers.get("content-range") or b""))
                if actual is None or actual[0] != httpPos or (hasKnownSize and actual[1] > httpEnd):
                    raise RangeNotSupportedError()
                _, last, total = actual
                if isinstance(self.task, HttpTask) and hasKnownSize and total != self.fileSize:
                    raise RangeNotSupportedError()
                if not hasKnownSize:
                    self.fileSize = total - self.httpByteOffset
                    subworker.end = self.fileSize - 1
                    ftruncate(fd, self.fileSize)
                    if isinstance(self.task, HttpTask):
                        self.task.fileSize = self.fileSize
                responseEnd = last - self.httpByteOffset
            elif shouldConfirmSize:
                self.fileSize = self.task.fileSize = contentLength or SpecialFileSize.UNKNOWN
                if contentLength is None:
                    self.canUseRangeRequests = False
                else:
                    ftruncate(fd, contentLength)
                    subworker.end = contentLength - 1
                    if contentLength == 0:
                        self.canUseRangeRequests = False
                        return

            if len(self.subworkers) == 1 and self.canUseRangeRequests:
                for newSw in self._splitSlowest(self.subworkerCount):
                    self._taskGroup.create_task(self._runSubworker(newSw, fd))

            startPosition = subworker.position
            async with aclosing(readChunks(response)) as chunks:
                async for chunk in chunks:
                    if subworker not in self.subworkers:
                        return
                    if self.canUseRangeRequests:
                        if responseEnd is not None:
                            chunk = chunk[:responseEnd - subworker.position + 1]
                        self._mergeEmptyRight(subworker, len(chunk) + 1)
                        chunk = chunk[:subworker.end - subworker.position + 1]
                    if pwrite(fd, chunk, subworker.position) != len(chunk):
                        raise OSError(errno.ENOSPC, "Incomplete file write")
                    subworker.receivedBytes += len(chunk)
                    self._reportSpeed(len(chunk))
                    await self._waitForSpeedLimit()
                    if (self.isFinishing or (self.canUseRangeRequests and subworker.position > subworker.end)
                            or (responseEnd is not None and subworker.position > responseEnd)):
                        break

            if not self.canUseRangeRequests:
                if not self.isFinishing and contentLength is not None and subworker.position - startPosition != contentLength:
                    raise RetryableResponseError("Incomplete response")
                ftruncate(fd, subworker.position)
            elif subworker.position == startPosition and subworker.position <= subworker.end:
                raise RetryableResponseError("Empty partial response")

    async def _runSubworker(self, subworker: HttpSubworker, fd: int) -> None:
        delay = RETRY_DELAY
        while subworker in self.subworkers:
            if self.canUseRangeRequests and self.fileSize > 0:
                self._mergeEmptyRight(subworker, 1)
                if subworker.position > subworker.end:
                    self._reassignSubworker()
                    return
            elif not self.canUseRangeRequests:
                if self.isFinishing:
                    return
                ftruncate(fd, 0)
                subworker.receivedBytes = 0

            startPosition = subworker.position
            try:
                await self._downloadAttempt(subworker, fd)
            except RETRYABLE_NETWORK_ERRORS as error:
                if self.isFinishing:
                    ftruncate(fd, subworker.position)
                    return
                if subworker not in self.subworkers:
                    return
                if (isinstance(error, UnexpectedHttpStatus) and not subworker.receivedBytes
                        and self.subworkers[0] is not subworker):
                    return
                self._effectiveUrl = self.url
                if subworker.position > startPosition:
                    delay = RETRY_DELAY
                logger.warning("HTTP 下载将在 {} 秒后重试 {} ({})", delay, self.outputPath, type(error).__name__)
                await asyncio.sleep(delay)
                delay = min(delay * 2, MAX_RETRY_DELAY)
            else:
                if not self.canUseRangeRequests or self.isFinishing:
                    return
                delay = RETRY_DELAY

    async def run(
        self,
        reportSpeed: Callable[[int], None],
        waitForSpeedLimit: Callable[[], Awaitable[None]],
    ) -> None:
        self._reportSpeed = reportSpeed
        self._waitForSpeedLimit = waitForSpeedLimit
        self._speedHistory: list[int] = []
        self._accelCheckTime = 0
        shouldDeleteRecord = False

        self._effectiveHeaders = {**self.headers}
        if self.userAgent and not any(k.lower() == "user-agent" for k in self.headers):
            self._effectiveHeaders["user-agent"] = self.userAgent

        self._emulation = toEmulation(self.clientProfile or cfg.clientProfile.value, "")
        self._effectiveUrl = self.url
        self.isFinishing = False

        self.subworkers = self._loadRecord() if self.canUseRangeRequests else []
        isResuming = bool(self.subworkers)
        if not isResuming:
            self._deleteRecord()
            self.subworkers = self._buildSubworkers()

        openMode = os.O_RDWR | os.O_CREAT
        if not self.canUseRangeRequests:
            openMode |= os.O_TRUNC
        self._fd = os.open(self.outputPath, openMode, 0o666)

        if not isResuming and self.fileSize > 0:
            try:
                ftruncate(self._fd, self.fileSize)
            except Exception as e:
                logger.opt(exception=e).error("{} 预分配文件大小失败", self.outputPath)

        try:
            while True:
                supervisor = asyncio.create_task(self._supervise())
                try:
                    self._taskGroup = TaskGroup()
                    async with self._taskGroup:
                        for subworker in list(self.subworkers):
                            self._taskGroup.create_task(self._runSubworker(subworker, self._fd))
                        if isResuming:
                            for newSw in self._splitSlowest(self.subworkerCount - len(self.subworkers) + 1):
                                self._taskGroup.create_task(self._runSubworker(newSw, self._fd))

                    shouldDeleteRecord = True
                    break
                except CancelledError:
                    self.setStatus(TaskStatus.PAUSED)
                    raise
                except ExceptionGroup as eg:
                    if any(isinstance(e, RangeNotSupportedError) for e in eg.exceptions):
                        if isResuming:
                            # https://github.com/XiaoYouChR/Ghost-Downloader-3/issues/377
                            logger.warning("续传的范围对不上，重新下载 {}", self.outputPath)
                            isResuming = False
                        else:
                            logger.warning("服务器不支持范围请求，降级为单流下载 {}", self.outputPath)
                            self.canUseRangeRequests = False
                        self.subworkers = self._buildSubworkers()
                        ftruncate(self._fd, 0)
                        self._deleteRecord()
                        self._speedHistory.clear()
                        self._accelCheckTime = 0
                        continue

                    cause = eg.exceptions[0]
                    if isinstance(cause, PermanentDownloadError):
                        raise TaskError("服务器返回了错误（{status}）", status=cause.status) from eg
                    if isinstance(cause, OSError) and cause.errno in FATAL_IO_ERRNO:
                        raise TaskError("磁盘空间不足") from eg
                    raise cause from eg
                finally:
                    if not supervisor.done():
                        supervisor.cancel()
                        with suppress(CancelledError):
                            await supervisor
        finally:
            if not shouldDeleteRecord:
                self._saveRecord()
            os.close(self._fd)
            if shouldDeleteRecord:
                self._deleteRecord()
                if cfg.shouldPreserveLastModified.value and self.lastModified:
                    try:
                        from email.utils import parsedate_to_datetime
                        mtime = parsedate_to_datetime(self.lastModified).timestamp()
                        os.utime(self.outputPath, (mtime, mtime))
                    except Exception as e:
                        logger.opt(exception=e).warning("设置文件修改时间失败 {}", self.outputPath)
