# DSLB Windows 测试分发打包

当前分发形态：PyInstaller one-dir 便携包 + Inno Setup 安装包，目标为 Windows 10/11 x64、小范围测试。安装包内含《用户声明》（LicenseFile + 安装目录副本）、中文简洁向导、首次安装选择主库位置（默认 `%USERPROFILE%\DSLB-Vault`，写入 `{app}\vault_location.txt`，存在 `config.json` 时跳过）与品牌侧图；更多说明见 `packaging/用户声明.txt` 与 `packaging/TESTER_README.txt`。

前置条件：
- 项目 `.venv` 已安装完整依赖；
- `pip install pyinstaller>=6.22`（已列入 `pyproject.toml` 的 dev 可选依赖）；
- 安装 Inno Setup 6（`ISCC.exe` 在默认安装路径之一，或自备后改 `build_windows.ps1`）。

构建命令：
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_windows.ps1 -Version 0.71.4
```

产物（`dist/` 已被 `.gitignore` 忽略，不进 git）：
- `dist/DSLB/DSLB.exe` 与 `dist/DSLB/_internal/`：one-dir 可运行目录；
- `dist/DSLB-<version>-portable.zip`：便携压缩包；
- `dist/installer/DSLB-Setup-<version>.exe`：按用户安装包（不要求管理员权限，创建开始菜单/可选桌面快捷方式与卸载器）。

冻结时收集的关键资源：
- `src/dslb/vendor/mpv/libmpv-2.dll`、`src/dslb/vendor/7zip/{7z.exe,7z.dll}`；
- PySide6 全部运行时与 `QtWebEngineProcess.exe`、QtWebEngine resources/locales（由 PyInstaller QtWebEngine hook 收集）；
- `src/dslb` 与 `src/dslb_downloader` 下全部非 `.py` 资源（含 Fluent 图标字体）。

打包后可做的快速检查（不会使用真实用户库）：
```powershell
dist\DSLB\DSLB.exe --selfcheck-out $env:TEMP\dslb-selfcheck.json
```
自检会创建隐藏 QtWebEngineView、检查 libmpv 可加载、7z 与关键导入是否齐全，并把 JSON 写到指定文件。普通启动请设置隔离的 `DSLB_HOME` 与 `DSLB_VAULT`。

边界与已知限制：
- 安装包未做代码签名，Windows SmartScreen 可能拦截；正式分发前需要签名证书与更广的机器覆盖测试；
- 不包含任何测试内容、账号、Cookie 或用户库数据；在线服务仍取决于本机网络与用户自己的登录状态；
- 用户库默认 `%USERPROFILE%\DSLB-Vault`（或 `DSLB_VAULT` 指定），配置/缓存在 `%APPDATA%\DSLB`（或 `DSLB_HOME`）；卸载不删除用户库与配置；
- `packaging/DSLB.iss` 里写入的中文必须保持 UTF-8 BOM；`packaging/build_windows.ps1` 在 Windows PowerShell 5 下也需 BOM（含中文）。
