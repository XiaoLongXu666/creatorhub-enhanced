PR 5 交付核对（草稿与审核 UI；无发送或任务释放入口）

实际代码文件见 validation.json 的 changed_code_files。
新增控件：三类评论来源的“互动草稿”菜单（公开回复草稿、私信草稿、查看互动草稿），
作品/关键词评论复选框，任务审核区的互动草稿入口，共用弹窗中的发送账号、文案、
AI 生成/重新生成、保存、单条/批量审核与驳回、批次查看、版本刷新及幂等核对按钮。

页面结构：保留导航、原评论表格、原导出/全选/计数/删除/清空按钮及相对顺序；
菜单放在现有 toolbar-actions，增加可见选择/阻塞说明；未修改任何 CSS 或主题变量。
复用 ActionMenu、ghost sm、pill、pv-overlay、rp-box、ui-modal-*、原输入框、
全选/半选及 modalOpened/modalClosed 键盘处理。ActionMenu 仅增加可选 portalContainer，
避免作品评论弹窗遮挡菜单。原 CreatorHubBridge 和旧 DOM ID 均保留。
原业务操作路径保留；interaction_hold 草稿改为打开互动审核，不能进入旧审批发送路径。
服务端仅补充目标 record_id 查询过滤、批次统计和 interaction_hold 只读投影。

同数据 PR 0 对照（相同 Chromium 149.0.7827.55、视口、主题、密度、zh-CN、Asia/Shanghai）：
修改前 ../../ui-baselines/pr0-2026-11-06/screenshots/douyin-light-comfortable-1440x960-comments-selected.png
修改后 douyin-light-comfortable-1440x960-comments-selected.png
修改前 ../../ui-baselines/pr0-2026-11-06/screenshots/xhs-dark-compact-599x960-comments-selected.png
修改后 xhs-dark-compact-599x960-comments-selected.png
上述两组原有按钮/输入框的字体、颜色、圆角、间距与高度计算样式无差异，未新增横向溢出。
PR 0 文件未改动；601px 日期筛选既有问题未借本轮更改。
新编辑弹窗：interaction-editor-600.png、interaction-xhs-dark-compact.png。
对应 JSON 保存浏览器、视口和主题等采集参数；交互测试使用固定 interactions-api.js 数据。
其余断点/主题截图仅用于本次临时验证，不重建或替换 PR 0 基线。

验证：干净暂存副本的 128 项后端/API/Node 测试通过；前端构建通过。
完整 Chromium：74 通过、5 失败，其中新增 30 项全通过。两项为 PR 0 已记录失败，
另三项为加载完成/弹窗退出时序断言；针对它们及全部新增测试复测 33 项全部通过。
修改前隔离副本也复现来源记录尚在加载时断言“未记录”的竞态（42 通过、7 失败）。
保留原断言，不将一次复测通过当作历史竞态已修复。详细失败名与结果见 validation.json。
原工作区测试为 127 通过、1 失败：既有未提交 login-view.js 在预览中缺失；干净提交无此失败。
原有 18 个未提交文件保留，重叠文件仅提交本轮增量。未使用真实账号、服务或发送器。

复现测试：使用仓库 .venv；Node 使用 Patchright driver 目录内的 Node 24；
设置 CREATORHUB_RUN_LOCAL_CDP=1、PLAYWRIGHT_BROWSERS_PATH 为固定浏览器缓存，
PYTHONPATH 包含 ui-baselines/pr0-2026-11-06 和仓库路径，pytest 加 -p pytest_browser_adapter。
测试文件：test_interactions_browser.py、test_interaction_ui_contract.py、test_interaction_drafts.py，
以及原 test_web_optimizations/appearance/status_labels/preview_screenshots 和四组旧 Chromium 测试。
CREATORHUB_UI_ARTIFACTS 指向新的临时目录；所有真实网络业务 API 都被阻断。

PR 6 验证项：抖音/小红书账号级 comments.reply_exact 的目标关系和平台回执；
users.resolve 对收件人标识的确认；dm.ensure_conversation、dm.send_existing 与 dm.send_first
各自的会话状态、陌生人权限和拒收限制；writes.reconcile 对超时/断线后的结果核对。
未验证能力保持禁用，审核通过也不释放执行。其他平台本轮未新增写入能力。
