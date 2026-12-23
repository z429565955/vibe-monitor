# 更新记录 / Changelog

应用版本日期来自随原安装包保存的 Debian changelog。GitHub 导入发生在 2026-12-09；导入提交不冒充原始开发历史。

Application version dates come from the archived Debian changelog. GitHub import commits were created on 2026-12-09 and are not the original development history.

## 0.46.0 — 2026-12-23

- 顶栏按固定顺序显示当前状态下的 AI 工具。一至两种显示完整名称，三种起显示简称和各自的会话数。
- Keep the panel order stable. Show full names for one or two tools in the displayed state and per-tool session counts with short names for three or more.

## 0.45.1 — 2026-12-23

- 状态二级菜单中的会话标题和明细采用与额度详情相同的正常文字对比度，仍然只读。
- Show the session heading and read-only rows at normal theme contrast in the status submenu.

## 0.45.0 — 2026-12-23

- 顶栏状态行新增二级菜单，可查看会话最近活动并直接切换通知模式。
- 默认保留全部通知。智能通知仅静音已核实的 Orca 内部回信，待处理和失败仍会提醒。

- Expand the status row to view recent session activity and switch notification modes.
- All notifications remain the default. Smart mode silences verified internal Orca replies and keeps action and failure alerts.

## 0.44.0 — 2026-12-22

- Gemini 顶栏菜单只列一次账户和档位。5 小时和每周各有一条对齐的进度条，分别显示预计、已用和剩余。点击账户即可展开全部详情。
- 顶栏和额度管理的 Ultra 档位简写为 5x 和 20x，移除美元价格。已加载旧扩展的桌面保留原来的彩色条，下次正常登录后启用双条。

- Show aligned five-hour and weekly usage bars under one Gemini account heading. Each row has its own expected, used and remaining values. Click the account for full details.
- Shorten Ultra labels to 5x and 20x in the menu and settings. Desktops running an older extension retain their native bar until the next login.

## 0.43.1 — 2026-12-22

- 移除字符进度条。菜单与额度管理使用相同的圆角填充、预计刻度和超额配色。
- 已加载旧版单行扩展的桌面保留原生彩色条。尚未发现扩展的桌面先显示两行数字。下次正常登录后自动使用新版两行彩色条。

- Match the rounded fills, expected markers and overage colors in quota settings. Remove character-based bars.
- Keep native bars in sessions with the previous single-line renderer. Show two lines of exact readings while the extension awaits discovery. The new layout loads on the next login.

## 0.43.0 — 2026-12-22

- 顶栏菜单和额度管理根据 Codex 官方标识自动区分 Pro 100、Pro 200 和 Pro 500。
- Codex 和 Gemini 的额度摘要改为两行。第一行显示账户、档位、周期和剩余，第二行显示进度条、预计和已用。旧扩展仍在运行时先用十格条，下次登录切换到彩色条。

- Show Pro 100, Pro 200 and Pro 500 in the menu and quota settings using the Codex CLI plan type.
- Split each Codex and Gemini summary into two lines. The first shows the account, plan, window and remaining allowance. The second shows the bar, expected usage and actual usage. Sessions running the older extension use ten segments until the next login.

## 0.42.0 — 2026-12-22

- 在 GNOME Shell 50 上，顶栏程序启动时自动启用随 Debian 包安装的彩色额度条，保留用户手动关闭扩展的选择。
- 当前桌面尚未发现扩展时，Codex 和 Gemini 的摘要及详情先显示十格简版进度条和精确百分比，下次正常登录后切换为彩色条。

- Automatically enable the bundled quota extension at indicator startup on GNOME Shell 50. Explicit user choices to disable it are preserved.
- Show ten-segment usage bars with exact percentages in the Codex and Gemini menus until the desktop discovers the new extension on the next login.

## 0.41.1 — 2026-12-21

- 修复顶栏服务启动或重启时，Ubuntu 稍晚提供图标标识导致额度条偶尔只显示文字的问题。
- Keep quota bars visible when Ubuntu registers the panel icon before its identifier arrives on startup or restart.

## 0.41.0 — 2026-12-21

- 顶栏常驻区域保持原样。启用随 Debian 包提供的 GNOME Shell 50 扩展后，点开菜单就能看到 Codex 和 Gemini 的彩色额度条。展开账户可按周期查看，用量超出预计的部分显示为橙色。
- 账户子菜单只读，保留额度、重置时间、更新时间和必要的查询提示。账户信息和管理操作统一放在 **设置 → 额度管理**。
- Codex Pro 摘要只显示每周通用额度。单独的模型限额留在详情和管理卡片中，缺少周数据时显示未知。

- The optional GNOME Shell 50 extension in the Debian package adds progress bars to Codex and Gemini rows and their per-window details. The panel itself stays compact. Orange highlights usage above the expected pace.
- Account submenus now show only quota readings, timing and relevant warnings. Manage accounts and view masked identities under **Settings → Quota management**.
- Show the weekly allowance for Codex Pro and keep separate model limits in details and cards. A missing weekly balance stays unknown.

## 0.40.0 — 2026-12-21

- Codex 和 Antigravity 的顶栏、详情和额度管理同时显示预计已用、实际已用和剩余。进度条用竖线标出周期进度，用橙色标出超出预计的部分。点卡片右上角“•••”可展开账户操作。
- 顶栏和额度管理的“立即刷新”会调用官方 `agy usage --json` 查询当前登录账户。查询前后核对身份，失败或切号时保留原有额度和时间。
- 在 Antigravity 卡片或顶栏详情中可选择“从列表移除…”。移除仅清理本地记录，不影响 Google 账户或 agy 登录。需要时可在额度管理中重新添加当前账户。

- Compare expected and actual usage with remaining quota for Codex and Antigravity in the menu, details and settings. The bar marks elapsed time and highlights excess usage in orange. Open account controls with **•••**.
- Manual refresh in the top bar and quota settings now queries the current Google login through `agy usage --json`. A failed check or an account change preserves the previous quota and timestamp.
- Remove an Antigravity entry from its card or submenu. It stays off the list until you add it back in quota settings. Google accounts and agy sign-ins stay intact.

## 0.39.3 — 2026-12-17

- 修复关闭 `agy` 后顶栏仍显示 Antigravity 工作中的问题。后台确认对应进程已退出后，自动将该进程的工作中和待判断会话转为待机。
- 通过进程号和启动时间区分多个终端，保留其他任务与失败记录。自动处理记入本机日志，不发送完成通知。

- Return working and pending Antigravity CLI sessions to idle when their `agy` process exits without a final hook.
- Match the PID and start time to keep concurrent tasks and failures intact. Record the exit locally without announcing a successful turn.

## 0.39.2 — 2026-12-17

- 修复 Codex 后台整理记忆时，顶栏可能一直显示“工作中”的问题。只在临时任务明确没有会话记录且位于 Codex 记忆根目录时应用这项新过滤。
- 本机诊断日志用 `codex_memory` 标记这类事件，省略目录和对话内容。正常长任务没有新增超时限制。

- Ignore transcript-free Codex hooks in the exact memory directory so background consolidation cannot leave the indicator working after its last tool call.
- Record the reason as `codex_memory` without paths or conversation text. Long-running tasks keep their existing behavior.

## 0.39.1 — 2026-12-14

- 修复状态未变时“立即刷新”无法触发顶栏图标更新的问题。现在每次点击都会按最新状态重新请求图标，并继续刷新 Codex 和 Gemini 额度。
- 如果仍有待处理请求，黄色感叹号会保留。“清除错误状态”仍只清除失败记录。

- Fix manual refresh when the monitor state is unchanged. Each click now reissues the current top-bar icon and refreshes both Codex and Gemini quotas.
- Pending actions keep their yellow indicator. Clearing errors still acknowledges only failed sessions.

## 0.39.0 — 2026-12-09

- 增加本地状态诊断日志，串联 Hook 接收/投递、后台判定与顶栏显示请求，帮助定位工作中却显示蓝色等问题；未将此前误报宣称为已修复。
- 记录手动刷新、清除错误、事件拒绝原因和一分钟显示心跳，时间为 UTC+8；会话使用散列代号，不写入对话、工具参数、项目路径或账户凭据。
- 日志最多约 8 MiB，自动轮转，私有权限与并发写入保护；日志失败不阻断 Hook 或状态监控。

- Add local diagnostics connecting hook receipt/delivery, daemon decisions and indicator display requests to investigate incorrect status colors. The earlier intermittent blue status is not claimed fixed.
- Record manual refresh, error clearing, event rejection reasons and a one-minute display heartbeat, using UTC+8 timestamps and hashed session references without conversation text, tool arguments, project paths or credentials.
- Bound logs to about 8 MiB with rotation, private permissions and concurrent-writer protection. Logging failures do not stop hooks or status monitoring.

## 2026-12-09 — 源码可用与商业授权 / Source-available and commercial licensing

- 主分支采用 Vibe Monitor Source-Available License 1.0：个人和公司内部使用免费，转售或收费集成需另行购买商业授权；免费分享与修改保留许可及版权声明。
- 新增中英文商业授权说明和公开联系入口，同步介绍及打包许可元数据；价格与具体授权范围另行书面约定。
- 保留历史 MIT 文本和第三方许可。已发布的 10 个标签、安装包、旧版代码及其既有授权不变；本次不发布新应用版本或重装本机程序。

- Adopt Vibe Monitor Source-Available License 1.0 on main: personal and internal business use remain free; resale and paid-product integration require a separately purchased commercial license. Free sharing and modification retain license and copyright notices.
- Add bilingual commercial-licensing guidance and a public contact route; align the guides and packaging license metadata. Fees and the specific grant are agreed separately in writing.
- Preserve the original MIT text and third-party licenses. The ten published tags, installers, earlier code, and existing grants remain unchanged. No new application release or local reinstall is included.

## 2026-12-09 — 介绍图片尺寸 / README image sizing

- 缩小中英文介绍中的额度管理图片，与下拉菜单示例保持相同宽度；点击可查看原尺寸。
- Reduce the quota-management image to the dropdown example's width in both guides, with a link to the full-size image.

## 2026-12-09 — Ubuntu 顶栏示意图 / Ubuntu top-bar illustrations

- 在中英文介绍中加入单个 AI 工作及 Codex + Antigravity 同时工作的顶栏示意图。
- 图片独立生成并明确标注为示意，不使用私人桌面截图；未修改运行代码。

- Add single-agent and simultaneous Codex + Antigravity top-bar illustrations to both language guides.
- Clearly label the independently generated illustrations; no private desktop screenshots or runtime changes are included.

## 2026-12-09 — 首次 GitHub 发布 / First GitHub publication

- 新增中文与英文使用说明、原生组件示例图、架构图和历史来源说明。
- 为最近 10 个历史版本补齐双语更新记录、标签和原始安装包。
- 本次只整理文档和发布历史，不改变 0.38.0 的运行代码或重新安装本机应用。

- Add Chinese and English guides, native UI examples, architecture diagrams, and release provenance.
- Import ten historical versions with bilingual notes, tags, and original installers.
- Documentation and publication only; the 0.38.0 runtime and installed local application are unchanged.

## 0.38.0 — 2026-12-09

### 中文：Gemini 账户排序

- 新增“上移 / 下移”，保存后同步顶栏和设置卡片。
- 保持各账户的额度、名称、档位及隐藏状态。

### English: Gemini account ordering

- Add move-up/down controls with persistent order shared by the menu and settings cards.
- Preserve each account’s quotas, name, tier label, and hidden state.

## 0.37.0 — 2026-12-09

### 中文：Gemini 自定义名称与 Ultra 档位

- 支持 Gemini 自定义名称和 Ultra 5x / 20x 手动标注。
- 本机显示偏好与官方额度导出及登录分开保存。

### English: Gemini names and Ultra tier labels

- Add custom Gemini account names and manual Ultra 5x / 20x labels.
- Keep local display preferences separate from official quota exports and logins.

## 0.36.3 — 2026-12-04

### 中文：实际额度周期与简洁 Gemini 标题

- Codex 没有 5 小时窗口时，按官方实际返回的周期显示。
- Gemini 一级摘要显示套餐、5 小时和每周剩余额度。

### English: Actual quota periods and concise Gemini titles

- Show the actual reported Codex period when no five-hour window is available.
- Show the Gemini plan plus five-hour and weekly remaining quotas in a concise summary.

## 0.36.2 — 2026-12-04

### 中文：Antigravity 单行摘要

- 将每个 Antigravity 账户的一级摘要合为单行。
- 完整额度与过期说明保留在子菜单。

### English: Single-row Antigravity summaries

- Use one top-level summary row for each Antigravity account.
- Keep complete quota details and stale-data explanations in the submenu.

## 0.36.1 — 2026-12-02

### 中文：补全 Antigravity 完成摘要

- 飞书发送前复查当前回合，补取缺失的最终回复。
- 没有可核实正文时明确提示。

### English: Recover Antigravity completion summaries

- Recheck the current turn for a missing final answer before Feishu delivery.
- Explicitly report when no verifiable final reply is available.

## 0.36.0 — 2026-12-02

### 中文：项目群机器人与 worktree 发现

- 邀请已配置的 AI 机器人加入项目群，并核对应用 ID。
- 在首次通知前发现新增 Orca 项目和已登记的 Git worktree。

### English: Project-group bots and worktree discovery

- Invite configured AI bots to project groups and verify app IDs.
- Discover new local Orca projects and registered Git worktrees before their first notification.

## 0.35.2 — 2026-12-01

### 中文：Antigravity 完成正文与图标

- 完成通知使用当前 Antigravity 回合的最终回复。
- 飞书卡片显示 Antigravity 图标。

### English: Antigravity completion text and icon

- Use the current Antigravity turn’s final answer in completion notifications.
- Show the Antigravity logo on Feishu cards.

## 0.35.1 — 2026-12-01

### 中文：Antigravity 本轮结束识别

- 识别官方 Stop 原因，正确处理本轮结束和失败。

### English: Recognize Antigravity turn completion

- Recognize native Stop reasons for turn completion and failure.

## 0.35.0 — 2026-12-01

### 中文：DeepSeek Harness 接入

- 新增 DeepSeek Harness / DSH NEXT 的本地状态与待处理事件监控。
- 向选定桌面配置增量接入 Observer。

### English: DeepSeek Harness integration

- Observe local DeepSeek Harness / DSH NEXT turns and pending user actions.
- Incrementally install the observer in the selected desktop profile.

## 0.34.4 — 2026-11-25

### 中文：Antigravity 额度左对齐

- 将 Antigravity 的 5 小时额度文字与其他菜单项左对齐。

### English: Align Antigravity quota labels

- Left-align Antigravity five-hour quota rows with other menu labels.

