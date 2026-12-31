<p align="center">
  <img src="docs/icon-concepts/app-icon.svg" width="96" alt="DSLB 图标">
</p>

<h1 align="center">DS'Local Base</h1>

<p align="center">把番剧、电影、漫画、小说、音乐和资料，收进一个属于自己的本地库。</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.71.4-4C7DFF" alt="version">
  <img src="https://img.shields.io/badge/platform-Windows-4C7DFF" alt="platform">
  <img src="https://img.shields.io/badge/Python-3.11%2B-4C7DFF" alt="python">
</p>

DSLB 是一个本地优先的 Windows 桌面内容库。导入即复制入库、原件不动；在一个窗口里完成整理、播放、阅读和订阅下载，下载完成自动入库。基于 PySide6 与 mpv 构建，数据全部保存在自己的硬盘上。

![本地资料库](docs/preview-0714-library.png)

## 功能

- **本地资料库**：番剧、电影、剧集、个人视频、照片、漫画、小说、书籍、音乐、资料 10 类内容；封面网格与详细列表、全文搜索、标签、收藏、继续播放、回收站；整理、合并、拆分与元数据刮削。
- **播放与阅读**：视频播放器（mpv）、常驻音乐底栏与多平台在线音乐（歌单、歌词、10 段均衡器）、TXT / EPUB / FB2 / CBZ / PDF 阅读器（进度、书签、批注）。
- **下载与订阅**：订阅与队列、B 站选集下载（清晰度 / 音质 / 仅音源）、夸克与百度网盘解析、资源站内置浏览器；完成后自动入库并清理暂存。
- **热播发现**：搜索页展示 Bangumi 官方日历的「正在热播」，按星期切换，点击条目即可搜索番剧 / 字幕组资源并订阅或下载。
- **元数据刮削**：Bangumi、TVmaze、Open Library、维基百科、网易云音乐、QQ 音乐等多来源匹配；预览封面、简介与标签后按需应用，歧义候选留给手动确认，也可手动填写。
- **账号与资源站**：统一管理 B 站、夸克 / 百度网盘、网易云 / QQ 音乐 / 酷狗 / 酷我及各资源站的登录状态与 Cookie，支持扫码登录、退出登录与 Cookie 清理；凭据以 Windows DPAPI 加密在本机保存。
- **数据与个性化**：17 套浅 / 深主题、自定义背景、手机扫码互传、库导出 / 库转移、库体检与备份。

## 下载与订阅

![下载任务](docs/preview-0714-downloads.png)

下载任务列表集中显示进行中与已完成的下载（B 站视频、网盘文件、资源站浏览器下载、BT / 磁力），完成后自动入库。

![正在热播](docs/preview-0714-hot.png)

搜索页展示 Bangumi 官方日历的正在热播番剧，顶部可按星期切换；粘贴 B 站链接会先解析标题、封面与选集 / 分P 由你选择，不会自动提交任务。

## 元数据刮削

![元数据刮削](docs/preview-0714-scrape.png)

选择条目后可按分类自动匹配多个来源，也可以手动搜索关键词；右侧预览候选封面、简介与标签，确认后再应用。匹配只补空字段或按勾选覆盖，不会破坏已有信息。

## 资源与账号

![资源与账号](docs/preview-0714-accounts.png)

设置里的「资源与账号」统计所有外部账号与 Cookie 状态：B 站显示已登录昵称，夸克 / 百度网盘显示 Cookie 是否保存，音乐平台显示登录状态与昵称，资源站显示保存的 Cookie 数量；不展示 Cookie 内容，支持一键退出登录或清除登录。

## 快速开始

直接下载：[GitHub Releases · v0.71.4](https://github.com/XXX-xAZnb/DSLB/releases/tag/v0.71.4)（Windows 安装包与便携版）。

需要 Windows 10/11 与 Python 3.11+。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m dslb
```

构建 Windows 安装包与便携版：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_windows.ps1 -Version 0.71.4
```

当前 0.71.4 为未签名的测试版，Windows 可能提示 SmartScreen。

## 使用说明

- [打包与运行说明](packaging/README.md)
- [用户使用说明](packaging/TESTER_README.txt)
- [用户声明与第三方组件](packaging/用户声明.txt)

## 署名

设计与实现：[HATAYA-Xiao](https://github.com/XXX-xAZnb)、[予诺-Fathom](https://github.com/YunuoFathom)

© 2026 HATAYA-Xiao · 本地优先，数据属于你

等高线底纹来自 Hero Patterns — Topography by Steve Schoger（CC BY 4.0）；其余第三方组件与素材见 [packaging/用户声明.txt](packaging/用户声明.txt)。
