# Vibe Monitor

**在 Ubuntu 顶栏查看 AI 编程任务状态、账户额度和待处理提醒。**

[English](README.en.md) · [下载 Releases](https://github.com/z429565955/vibe-monitor/releases) · [更新记录](CHANGELOG.md) · [接入文档](docs/integrations.md)

Vibe Monitor 适合同时使用多个 AI 编程工具、多个项目或多个订阅账户的 Ubuntu 用户。它把分散在终端与编辑器里的状态汇总到一个顶栏入口，帮助你知道：**谁还在工作、谁在等你操作、哪一轮已经结束，以及账户还剩多少额度。**

当前应用版本：**0.46.0**。界面主要使用中文，本文和英文说明介绍的是同一套功能。

**当前主分支采用源码可用许可：个人及公司内部使用免费，转售或集成到收费产品需购买商业授权。** 已发布的 0.38.0 及更早版本保留原有 MIT 授权，见 [使用范围与商业授权](COMMERCIAL_LICENSE.md)。

## 看起来是什么样

### Ubuntu 顶栏：单个 AI 工作中

![Ubuntu 顶栏中 Codex 工作状态的示意图](docs/images/ubuntu-topbar-single.png)

Vibe Monitor 位于顶栏右侧：图标颜色表示状态，旁边显示对应的 AI 名称。这里的绿色播放图标表示 Codex 正在工作，无需展开菜单即可看到。

### 两个不同 AI 同时工作

![Ubuntu 顶栏中 Codex 与 Antigravity 同时工作的示意图](docs/images/ubuntu-topbar-multi.png)

当 Codex 和 Antigravity 都在工作时，共用一个绿色状态图标，旁边显示 `Codex + Antigravity`。

顶栏只统计当前最高优先级状态下的会话。只有一两种工具时显示完整名称，三种及以上时显示简称和会话数。例如 `GPT 5 · CC 1 · AGY 2` 表示 5 个 Codex、1 个 Claude 和 2 个 Antigravity 会话。排列顺序固定为 Codex（GPT）、Claude（CC）、Antigravity（AGY）、Devin（DV）、Cursor（CUR）、Hermes（HM）、DeepSeek Harness（DS）。全部待机时只显示图标。

这两张顶栏图是 **AI 生成的示意图**，时钟和任务状态均为示例，不包含真实桌面或私人账户数据；实际外观会随 GNOME 主题和缩放设置变化。

### 顶栏下拉菜单：先看状态，再看额度

![Vibe Monitor 顶栏下拉菜单示例](docs/images/menu-demo.png)

### 额度管理：账户名称、套餐、剩余比例与排序

<a href="docs/images/quota-demo.png"><img src="docs/images/quota-demo.png" alt="Vibe Monitor 额度管理示例" width="420"></a>

点击图片可查看原尺寸。

下拉菜单图来自隔离的 GNOME Shell 50 测试桌面，额度管理图来自 GTK 组件。两图均使用**虚构账户和示例额度**。

## 它能帮你做什么

| 使用场景 | Vibe Monitor 的作用 |
| --- | --- |
| 同时让几个 AI 处理不同项目 | 在顶栏汇总工作状态，并显示当前相关的 AI 名称。 |
| 切到别的窗口，不想反复看终端 | 本轮结束、失败或需要操作时，通过桌面通知提醒。 |
| 有多个 Codex 或 Gemini 账户 | 在下拉菜单查看额度，在设置里命名、隐藏和调整账户顺序。 |
| 需要在手机上接收任务进展 | 可选接入企业微信或飞书 / Lark；摘要默认不发送。 |
| 希望按项目区分通知 | 将项目或 Git worktree 的通知发往各自配置的飞书群。 |

**四种状态：** 🔵 就绪 · 🟢 工作中 · 🟡 等待你操作 · 🔴 失败。多个会话同时存在时，优先显示失败，其次是待处理、工作中、就绪。“本轮结束”表示一次回复结束，不代表整个项目已经完成。

监视器只观察权限请求、选择题和计划批准。你仍在原 AI 客户端操作；它不会代替你批准执行或选择答案。可选的飞书普通文字回复是单独功能，默认关闭。

## 支持哪些工具

| 工具 | 任务状态 / 通知 | 账户额度 |
| --- | --- | --- |
| Codex CLI / Desktop | 生命周期 Hook | 官方本机 `codex app-server` 查询 |
| Claude Code | 原生 Hook | 未提供 |
| Cursor Agent | 原生 Hook | 未提供 |
| Hermes Agent | Observer Hook | 未提供 |
| Devin Local / CLI | 原生 Hook | 未提供 |
| Google Antigravity | 原生 Hook | 官方 `agy` CLI 的 `statusLine` 和手动 `agy usage` 查询 |
| DeepSeek Harness / DSH NEXT | 本地 Observer 接入 | 未提供 |

接入范围、事件映射和所需设置见 [接入文档](docs/integrations.md)。不同客户端须支持文档中的对应机制；不将旧 Cascade、Devin 云端或未验证的客户端视为已支持。

## 安装与开始使用

产品目标是 **Ubuntu GNOME 桌面**。目前实机验证环境为 Ubuntu 26.04.1、GNOME 50.1、Wayland；Ubuntu 24.04 是兼容目标，当前发布不声称已完成该环境的实机验收。Windows 仅用于部分开发测试。

1. 在 [Releases](https://github.com/z429565955/vibe-monitor/releases/latest) 下载 Debian 安装包。
2. 在下载目录执行：

   ```bash
   sudo apt install ./vibe-monitor_0.46.0_all.deb
   ```

3. 从应用菜单启动 **Vibe Monitor**，然后打开顶栏图标 → **设置…**。
4. 重启需要接入的 AI 客户端，使新增 Hook 生效。

首次启动会检测受支持的本机工具，并增量补齐可接入的 Hook，保留已有配置。也可在 **设置 → 常规 → 故障排查** 中重新检测，或执行：

```bash
vibe-monitor integrations
vibe-monitor integrations --install
```

如果看不到顶栏图标，请检查 GNOME 的 AppIndicator 扩展是否已启用。`.deb` 包会声明桌面运行依赖；wheel 适合 Python 开发使用，不替代 GNOME、GTK 和 systemd 安装配置。

## 账户额度怎么用

点顶栏图标查看各账户的额度，点账户展开各周期的用量、重置时间和更新时间。额度详情只读，重命名、更换登录、隐藏、移除和档位设置都在 **设置 → 额度管理 → 对应账户的 •••**。

Codex 摘要分两行，第一行显示名称、档位、周期和剩余，第二行显示进度条、预计和已用。Gemini 每个账户只显示一次名称和档位，下方分两行对比 5 小时和每周的用量。

在 GNOME Shell 50 和 Ubuntu AppIndicators 上，顶栏程序启动时会为当前用户自动启用 `.deb` 随附的 **Vibe Monitor Quotas**。当前桌面尚未发现扩展时，菜单先显示数字。已经载入旧版扩展时，会保留原有的彩色条和周剩余数字。下次正常登录后自动切换到新版布局。

在 GNOME 的“扩展”应用中手动关闭 **Vibe Monitor Quotas** 后，菜单恢复文字显示。程序会保留这个选择，设置页的进度条不受影响。

顶栏摘要、账户详情和额度管理会对比 **预计已用、实际已用和剩余**。预计已用按当前周期已经过的时间占比计算。例如 5 小时过去 2 小时，预计已用 40%。若实际已用 55%，就比预计多用 15 个百分点，剩余 45%。

进度条的填色总长代表实际已用，竖线标记预计位置，超出部分为橙色。预计值每分钟在本地更新，实际值来自最近一次官方数据。周期或重置时间无法确定时，预计值显示“—”。

### Codex

在 **设置 → 额度管理 → 添加账户…** 中完成官方浏览器登录。列表只显示已登录的账户，数量不限。

顶栏和设置按 [Codex 官方客户端的对应关系](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/subscription.rs) 自动显示 Pro 100、Pro 200 或 Pro 500。档位来自 `planType`，无需手动选择，也不会读取账单。

- 支持自定义名称、上移 / 下移、隐藏 / 恢复，以及删除 Vibe Monitor 中保存的该账户登录。
- 启动时查询，随后每 **1 小时**更新；“立即刷新”也会刷新额度。
- [Codex Pro 的通用额度按周计算](https://help.openai.com/en/articles/20001516-managing-usage-with-gpt-6-astra-in-chatgpt-and-codex)。摘要只显示每周用量，模型的独立限额在详情中分列。没有周数据时显示“每周额度未知”。其他套餐优先显示官方返回的 5 小时窗口，否则显示实际周期。
- 完整窗口、重置时间和更新时间放在详情及账户卡片中，时间统一为 UTC+8。

需要已安装官方 Codex CLI。每个监控位置使用独立的官方登录目录，不会替换日常 Codex 客户端的登录。

### Gemini / Antigravity

重启官方 `agy` CLI 后，账户会随其 `statusLine` 输出自动出现在额度管理中。顶栏摘要为 **5h 和每周** 分别显示进度条、预计、已用和剩余。没有读数的周期会显示未知或暂不可用。点击账户一次即可展开重置时间和第三方模型额度。

- 在 **名称与档位…** 中自定义名称，并手动区分 Ultra 5x 和 Ultra 20x。
- **↑ 上移 / ↓ 下移**：即时保存顺序，同步顶栏；隐藏账户保留其排序位置。
- **从顶栏隐藏 / 恢复显示**：管理页始终保留账户卡片。
- **从列表移除…** 会在确认后清除本机的额度、名称、档位、隐藏状态和排序项。Vibe Monitor 只留下一个基于邮箱哈希的标记，防止自动加回。此操作不会退出 agy 或更改 Google 账户。
- **重新添加当前账户** 会在有记录被移除后出现。先在 agy 登录对应账户，再点此按钮获取最新额度。原先的自定义名称和档位需要重新设置。

当前接收到的 Ultra 数据只有 `Google AI Ultra`，无法自动判定价格档位。手动标签依据 [Google 公布的档位](https://blog.google/products-and-platforms/products/google-one/google-ai-subscriptions/)，不代表工具读取了账单或实际付款金额。

顶栏“立即刷新”和额度管理的“立即刷新额度”都会通过[官方 `agy usage --json`](https://antigravity.google/docs/cli/commands/usage/) 查询 **agy 当前登录的 Google 账户**。只想更新 Antigravity 时，点该区域的“刷新当前账户”。需要 agy 1.5.22 或更新版本并使用 Google 账户登录。查询前后会核对身份，失败或切号时保留原数据和接收时间。

其他账户随各自的 `statusLine` 更新，超过 1 小时未更新会标为过期。手动查询未提供套餐，已有账户沿用该账户上次上报的套餐，新添加的账户等待官方 CLI 提供。只使用 App / IDE 的额度采集尚未验证。

额度功能不自动切换账户，不发起推理任务来探测余额，也不绕过服务方限制。

## 通知和隐私

在顶栏菜单展开 **状态**，可以查看各会话的工具、项目目录名和最近活动时间，也可以即时切换 **全部通知**（默认）和 **智能通知**。主菜单仍保留原有的状态统计和额度入口。

智能通知只静音本机 Orca 中能核实的 AI 内部回信。直接对话、协调者汇报、待处理、失败以及归属不明的回复仍按原设置提醒。它不要求 AI 写额外报告，也不调用模型。也可以在 **设置 → 常规 → 通知模式** 中选择。

桌面通知可直接使用。企业微信和飞书 / Lark 是可选功能，需要在设置中填写你自己的机器人配置。

- 摘要发送默认关闭；开启后，通知可能包含助手输出。长飞书摘要可作为 HTML 附件发送。
- 可配置项目群、各 AI 的通知机器人，以及项目 / worktree 的完成通知开关。
- Codex 与 Claude 的普通飞书引用回复需要单独启用并设置操作人白名单。权限和选择仍在原客户端完成。

详细设置见 [中文通知指南](docs/notifications.zh-CN.md) 和 [接入文档](docs/integrations.md)。

配置默认位于 `~/.config/vibe-monitor/`，私有账户数据位于 `~/.local/state/vibe-monitor/`。账户目录使用 `0700`，敏感配置及显示偏好文件使用 `0600`。Codex 凭据由官方客户端维护；Antigravity 采集只保留身份、套餐、额度与接收时间，不复制其登录令牌。

不要提交或分享自己的配置、Webhook、App Secret 或账户状态目录。Vibe Monitor 是独立项目，使用官方客户端提供的机制并不构成服务方对任何用法的授权。

## 状态异常时怎么排查

顶栏图标和下拉菜单里的状态不一致时，点一次 **立即刷新**。它会重新读取后台状态，即使状态没变也会请求桌面更新图标，同时刷新两种额度。若菜单仍显示“待判断”，请回到对应的 AI 客户端处理请求。**清除错误状态** 只清除失败记录。

在 Linux 上，如果 `agy` 退出时没有发出结束事件，Vibe Monitor 会在确认对应进程已退出后，自动把该进程的工作中或待判断会话转为待机。其他进程、无法确认归属的会话和失败记录保持原状态。

从 0.39.0 起，自动在本机记录 `~/.local/state/vibe-monitor/diagnostics/status.log`。使用自定义 `VIBE_MONITOR_STATE_DIR` 或 `XDG_STATE_HOME` 时，日志随状态目录移动。

- 记录 Hook 接收和投递、后台接受或拒绝事件的原因、状态变化，以及顶栏请求显示的状态。
- “立即刷新”和“清除错误状态”会留下操作记录；显示不变时每分钟记录一次，时间统一为 UTC+8。
- 每个文件最多 2 MiB，保留当前文件和 3 个轮转文件（`.1` 最新、`.3` 最旧），共约 8 MiB；不按天数保证留存。
- 目录权限 `0700`、文件 `0600`。会话使用散列代号；不记录对话正文、工具参数、项目路径、账户邮箱、令牌或 Webhook，也不会自动上传日志。

如果刷新后图标仍然不对，记下发生时间，查看该文件及轮转文件。`display_requested` 表示顶栏程序已请求相应图标，无法据此确定 GNOME 最终画出的颜色。日志不可写时会向系统日志报告错误类型，继续原有状态监控。

## 工作方式

```mermaid
flowchart LR
    A[AI 客户端 Hooks] --> B[本机 Vibe Monitor 后台]
    B --> C[Ubuntu 顶栏状态]
    B --> D[桌面通知]
    B --> E[可选：企业微信 / 飞书]
    F[Codex 官方本机接口] --> G[账户额度视图]
    H[Antigravity statusLine 和手动 usage 查询] --> G
    G --> I[顶栏下拉菜单 / 设置卡片]
    J[权限、选项、计划确认] --> K[用户在原 AI 客户端处理]
```

## 从源码运行与测试

```bash
sudo apt install $(grep -Ev '^(#|$)' packaging/ubuntu-packages.txt)
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e .
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
```

在两个终端分别运行 `.venv/bin/vibe-monitor daemon` 和 `.venv/bin/vibe-monitor indicator`。不要与已安装的后台服务重复运行。

构建 Debian 包需要 `packaging/ubuntu-build-packages.txt` 中的依赖，然后执行 `dpkg-buildpackage -us -uc -b`。本地安装包归档中的 `VALIDATION.txt` 分别记录源码测试、隔离包验证和本机安装状态。

## 历史版本与许可证

本仓库首次公开时，按原有归档导入了 **0.34.4–0.38.0 的 10 个版本**。它们是可核对发布包的历史快照，不是伪造的原始开发提交。较早 5 个版本的开发文件并不完整，详情见 [历史来源说明](docs/release-history.md)。

当前主分支采用 [Vibe Monitor Source-Available License 1.0](LICENSE)，属于源码可用许可，不是标准开源许可证：

| 使用方式 | 授权规则 |
| --- | --- |
| 个人自用或公司内部使用 | 免费 |
| 用它辅助开发收费产品，但不将其代码或程序包含在产品中 | 免费 |
| 免费分享原版或修改版，且不作为收费产品的一部分 | 免费，保留相关许可与声明 |
| 转售原版或修改版，或将其代码、程序集成到收费产品中 | 需要另行购买商业授权 |

收费集成不以本项目是否为主要功能或是否单独标价为条件。联系入口、具体边界和历史授权说明见 [使用范围与商业授权](COMMERCIAL_LICENSE.md)。

**新许可不收回既有 MIT 授权。** 已发布的 `v0.34.4`–`v0.38.0`、变更前的主分支历史及原已按 MIT 授权的代码保留相关权利；原文见 [历史 MIT 许可](docs/legacy-mit-license.txt)。0.39.0 安装包携带当前源码可用许可；原 0.38.0 下载仍按原许可提供。

内置 Lark Channel SDK 和 Protocol Buffers 保留各自的 MIT、BSD-3-Clause 许可，详见 [第三方目录](vendor/lark-channel-sdk/)。
