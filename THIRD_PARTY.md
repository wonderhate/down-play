# 第三方组件与对应源码

| 组件 | 版本与来源 |
| --- | --- |
| Ghost Downloader 3 | 上游 `4.6.1`，提交 [`cc55b9a4cd96c29ca6393782107bb7f041a123b1`](https://github.com/XiaoYouChR/Ghost-Downloader-3/tree/cc55b9a4cd96c29ca6393782107bb7f041a123b1)。应用及修改后的源码、构建脚本见 [Down Play v1.0.3](https://github.com/wonderhate/down-play/tree/v1.0.3)，GPL-3.0。 |
| libmpv | [mpv-winbuild 的 x86-64 LGPL 构建](https://github.com/zhongfly/mpv-winbuild/releases/tag/2026-11-27-1eab28e7b5)，[构建任务与校验值](https://github.com/zhongfly/mpv-winbuild/actions/runs/45995080702)，[构建配置及补丁](https://github.com/zhongfly/mpv-winbuild/tree/49520b9)，[mpv 对应源码](https://github.com/mpv-player/mpv/tree/1eab28e7b5adab874dbe3dc5bb3883ec34be3d94)。DLL 在 `runtime/libmpv-2.dll`，可替换为同架构的兼容构建。 |
| FFmpeg | libmpv 构建内链接的 LGPL 版，[对应源码](https://github.com/FFmpeg/FFmpeg/tree/7fdb4c234)。作为下载功能包额外安装的 FFmpeg 由功能包单独管理。 |
| Qt 与 PySide6 | `6.10.3`，[Qt Base 源码](https://code.qt.io/cgit/qt/qtbase.git/tree/?h=v6.10.3)，[PySide6、Shiboken 对应源码](https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v6.10.3)，[Qt 第三方组件许可证](https://doc.qt.io/qt-6/licenses-used-in-qt.html)。 |
| QFluentWidgets | Ghost Downloader 使用的 PySide6 分支 `1.11.3.3`，[对应源码](https://github.com/XiaoYouChR/PyQt-Fluent-Widgets/tree/b5496c2db9ccbdf133ae080147bcb7b2579024d2)。 |
| PPHumanSeg | [人像模型及许可证](https://github.com/opencv/opencv_zoo/tree/2027dd2f5a8a5746b5d4964900a0465afc6d3a53/models/human_segmentation_pphumanseg)，Apache-2.0。 |
| ONNX Runtime | `1.32.0`，[对应源码及许可证](https://github.com/microsoft/onnxruntime/tree/v1.32.0)，MIT。 |
| Python 与 PyInstaller | [CPython 3.13](https://github.com/python/cpython/tree/v3.13.15)，[PyInstaller 6.17.0](https://github.com/pyinstaller/pyinstaller/tree/v6.17.0)。 |

其余 Python 依赖版本见 `uv.lock`。应用内附 `LICENSE`，运行时许可证和声明位于 `licenses`，随安装版和便携版一同分发。
