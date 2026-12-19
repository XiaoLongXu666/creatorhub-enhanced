# 正式发行包范围

仅调整构建输入及安装器压缩方式，不删除开发文件，不改变用户数据目录、商城配置或业务行为。最终 EXE 上限为 512 MiB（536870912 字节）；是否达标以 Windows 构建报告为准。

## 白名单

| 内容 | 来源与规则 |
| --- | --- |
| 业务及桌面程序 | PyInstaller 分析的业务 Python 模块、标准库及已声明运行依赖；禁止开发依赖和测试模块 |
| 前端 | `desktop/bundle_policy.py` 逐一列出的 `app/web`、`desktop/web` 编译产物及版权文件 |
| 业务资源 | 指定的小红书运行 JS、`config.example.yaml`；不复制整个业务源码目录 |
| 商城授权 | 现有业务模块及 `desktop/mall-client.public.json` 生成的公开配置；不读取开发机授权会话 |
| 浏览器 | Patchright 声明的确切 Chromium、headless shell、FFmpeg、winldd 版本；不复制整个浏览器缓存 |
| Node | Patchright 随附的一份 Node，同时供浏览器驱动及 ExecJS 使用；应用依赖只取 crypto-js 运行 JS、元数据和许可 |
| WebView2 | Windows x64 加载库及微软签名的完整 x64 离线安装器；不收集 x86、ARM64、Android 加载资源 |
| 用户向导 | 构建器生成的正式离线向导及其固定图片清单；不复制开发预览页面或测试文档 |
| 许可 | 项目原许可、中文翻译许可、实际运行依赖许可、前端版权声明及打包器所需许可 |

Python 主程序使用 onedir，共享一份主运行时。独立更新器保留自身最小运行时，以便主程序目录被替换后仍能完成更新交接；不复制开发机 Python 环境。构建机 Node、npm、PyInstaller 编译环境和 node_modules 开发依赖不随包安装。

保留启动器已有的内置自检入口及其编译模块，用于验收同一份冻结程序；`tests/`、独立冒烟脚本和测试样例不随包安装。

Chromium 和 headless shell 分别服务现有有头、无头业务；WebView2 用于原生桌面窗口，不能作为业务浏览器的替代品。保留这些运行时，通过内容相同的文件共用 Inno 源条目减少归档体积，安装时仍恢复全部原始路径。仅复用源条目，不删除或链接本地运行文件。两种 FFmpeg 的用途也不同：浏览器驱动组件与现有媒体处理组件分别保留。

## 排除清单

- 模拟器、AVD、Android SDK 及镜像，`artifacts/`、`tests/`、`docs/`、开发预览 HTML。
- 设计草稿、开发报告、测试手册、测试样例、测试脚本、备份、历史安装包。
- `.git/`、`.venv/`、源码映射、调试符号、缓存、日志、旧浏览器版本。
- 开发机 `config.yaml`、`mall-client.json`、数据库、Profile、Cookie、Token、设备私钥、管理员凭据及交接文档。
- pytest、Jupyter、IPython、备用 Playwright、Qt/GTK 等未选用 GUI 后端及其他明确排除的开发包。
- 包内的 PyInstaller 钩子、打包器、setuptools、CFFI 编译工具以及 HTTP 命令行语法高亮模块；保留已编译扩展的运行加载能力。

仓库数据按精确路径选择；依赖资源按已安装运行 wheel 的文件清单筛选。PyInstaller 钩子额外收集的数据必须通过审核。出现白名单外的 Python 或原生代码时构建失败，并保留诊断，避免删除未知运行依赖后继续出包。新增正常运行所需的资源时，应明确补充白名单并验证冻结程序。

资源清单、许可证清单和诊断记录中的相对路径统一使用正斜杠（`as_posix()`）。真实文件读取和目录边界校验仍使用原生 `Path`；Inno 目标路径明确转换为 `PureWindowsPath`，不依赖生成清单的主机系统。资源目标拒绝绝对路径、盘符、UNC 路径及 `..` 越界路径，Windows 大小写变化不应绕过私人数据排除规则。

Windows SDK 的 UCRT 可再分发 DLL 位于 `Redist[/SDK版本]/ucrt/DLLs/x64`，与 Windows 系统目录不同，参见[微软 UCRT 部署说明](https://learn.microsoft.com/en-us/cpp/windows/universal-crt-deployment?view=msvc-170)。构建审核从 HKLM 安装登记及 Program Files 中的标准安装位置识别 SDK、Visual Studio，再检查具体的 x64 Redist 子目录和运行时 DLL 家族。新增允许的 DLL 还必须是有效 AMD64 PE DLL，并由已允许的 Python、扩展模块或厂商运行时通过导入表、延迟导入或转发导出直接或间接引用。仅有相同文件名、搜索路径配置或安装目录外的复制件不会获得许可。

Python 安装根目录和 `DLLs`、Windows `System32`、x64 WinSxS 及 Framework64 使用明确的运行时位置规则；Windows 临时目录、SysWOW64、SDK 开发工具目录和非 x64 版本不作为本发行包的原生运行时来源。合法 wheel 仍按已有文件清单审核，Node 及浏览器仍沿用既有资源与固定版本规则。诊断中的 DLL 条目包含 `source`；SDK/VC++ 条目另有 `required_by`，并记录安装根目录及拒绝原因。

## 体积与失败诊断

`desktop/bundle_report.py` 按文件实际字节数和 SHA-256 生成组件体积、完整文件清单、相同内容分组及 Inno 文件清单。按内容去重后的字节数是未压缩体积，不是 EXE 的预测体积。Inno 使用 LZMA2、256 MiB 字典和独立压缩进程。

GitHub Actions 的 `CreatorHub-Windows-Build-Diagnostics` 保存：

- `bundle-size.md/json`：安装目录组件体积，完整安装器及 WebView2 离线安装器大小和 SHA-256。
- `release-inputs.json`：逐项显式资源、排除目录与模式。
- `analysis-policy.json`：运行依赖、允许或排除的 PyInstaller 输入及错误。
- `installer-files.iss`：去重后源文件与完整安装目标路径。
- PyInstaller 的 TOC、警告及 WebView2 下载校验元数据。

诊断在超限校验失败后仍上传；构建在更早阶段失败时，只保留已能生成的内容。超过上限的安装包不会作为通过验收的交付件上传。CI 仍需验证冻结程序、断网安装、重装、卸载及数据保留；Linux 上的规则测试不替代这些 Windows 验收。
