# 通知与普通文字回复设置

[返回中文说明](../README.md) · [Integration reference](integrations.md)

以下介绍可选通知和普通文字回复。权限、选择题与计划批准始终在原 AI 客户端处理。

## 企业微信

推荐在顶栏菜单选择 **设置… → 企业微信** 完成配置。下面的 TOML 仅作为高级
用户的手工配置参考：

```toml
[notifications]
completion_delay_seconds = 5

[notifications.desktop]
enabled = true
include_summary = false

[notifications.wecom]
enabled = true
webhook_url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=REPLACE_ME"
mention_user_ids = []
timeout_seconds = 5
include_summary = false
```

手工运行时也可以通过 `VIBE_MONITOR_WECOM_WEBHOOK` 提供 Webhook。使用 systemd 包时，可创建权限为 `0600` 的 `~/.config/vibe-monitor/environment`：

```text
VIBE_MONITOR_WECOM_WEBHOOK="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=REPLACE_ME"
```

修改后执行 `systemctl --user restart vibe-monitor-daemon.service`。完整 URL 是密钥，不应提交到 Git、截图或日志。

`include_summary=false` 是隐私默认值。只有确定错误或助手摘要允许离开本机时才应开启。

开启 `include_summary` 后，短完成摘要仍直接显示在通知正文中。摘要超过 500
个字符，或企业微信完整通知超过 2048 UTF-8 字节时，Vibe Monitor 会先发送
简短完成提示，再通过机器人文件上传接口发送包含完整结论的 `.md` 附件。附件
直接在内存中生成，不会写入本地临时文件，也只记录项目目录名而非完整路径；
如果上传或文件消息失败，则改为按 UTF-8 安全边界发送完整分段文本。

本机状态恢复文件同样采用隐私默认值：不会写入助手摘要、源码、metadata、turn ID 或完整项目路径。不同 Linux boot、过期或损坏的状态文件会被自动删除。

## 飞书通知与普通对话回复

### 完成推送开关

在 **设置 → 飞书 / Lark** 中切换 **默认推送完成通知和摘要**；在
**设置 → 项目群** 中为已配置的项目或 worktree 选择 **跟随上级 / 推送 / 不推送**。
点击 **保存并应用** 生效。默认开启，升级不会自动静音已有项目。

项目设置优先于默认开关；目录越具体优先级越高。选择“跟随上级”的 worktree
继承主项目设置，包括自动建群后已保存的 worktree。主项目未单独设置时使用默认开关。
没有配置项目群的目录也受默认开关控制。

关闭后，该范围的本轮回复、进度摘要、完成卡片和摘要附件不再推送到飞书，
也不会仅因完成事件创建新 worktree 群。待处理、报错、顶部状态、桌面和企业微信通知照常。
普通飞书回复入口保持启用，已有通知仍可引用；但新回答的推送同样遵守此开关。

### 项目群与多个机器人

在 **设置 → 项目群** 中填写项目完整目录和群 Chat ID，并为 Codex、Claude、Cursor、Devin、Hermes 分别填写机器人凭据。各项目群需要加入对应通知机器人，以及“飞书 / Lark”页中的默认通知机器人。

目录及其子目录匹配同一个群；嵌套配置优先匹配更具体的目录，不会把 `project-backup` 当成 `project` 的子目录。没有匹配目录的事件先尝试继承 Git 主项目群，仍未匹配时发往默认接收者；项目匹配但未配置该 AI 时，由默认机器人发往项目群。已配置的机器人发送失败会报错，不会转发到另一个群。HTML 附件和通知卡片使用同一个机器人、同一个群。

**项目与 worktree 自动建群。** 在设置 → 项目群中开启「自动建立项目及 worktree 群并邀请全部 AI 机器人」（`auto_worktree_groups=true`）。后台每约 30 秒检查新登记的本机 Orca 主项目和已配置主项目的新 Git worktree。首次盘点记录已有目录，随后新增的目录即使尚未产生任务通知也会建立私有群。已配置项目的 worktree 同时保留首次通知建群入口。
默认机器人以应用 ID 邀请所有已配置的 AI 机器人。手动绑定的群需先加入默认机器人，并允许它邀请成员。群创建、成员邀请、读取群信息和列出所在群需要相应的飞书权限。不同目录绑定同一群时合并邀请。飞书拒绝或要求审批时后台会记录原因并重试。
普通通知、HTML 附件和待处理提醒共用独立群。新群即时加入已启用的全项目 Codex/Claude 回复白名单；不重启 AI 会话，不扩大旧的单目录回复限制。待办优先与原会话的实际目录校验继续生效。
群映射保存在现有的私有项目路由配置中；并发通知只建一次，重启继续复用。若建群后保存失败，下次按群描述中的不含路径的唯一标记找到同一群。创建或保存失败会明确报错，不把这次消息转投主群。设置窗口打开期间后台新增了群时，保存会要求重新打开设置，避免覆盖新路由。
关闭自动建群只停止创建新群，已保存的独立群路由仍保留。worktree 移动到新路径后视为新的路由；如需沿用旧群，可在设置中修改该群对应的目录。Git 查询失败会记录警告并保留已有目录/默认路由。
开启自动建群期间，后台约每 30 秒读取本机 Orca 的 worktree 显示名，并同步为“显示名 · AI 通知”。只改由本工具自动创建且仍由配置操作人拥有的私有群；主项目群和手动配置群不改名。只改 Orca 显示名不会改变目录、原群或引用关联。Orca 未运行、名称查询不完整或飞书改名失败时保留旧名，记录警告并继续通知。默认机器人还需群信息更新权限。此功能不自动迁移实际文件夹路径。
旧项目群的消息不搬移，已有有效引用仍可回到原会话；之后的新通知进入独立群。未启用 Channels 的 Claude 会话仍需按下节配置 Channels。

仅用于通知的新机器人只需发送消息、上传文件权限；使用 SDK 的 HTTPS 发送能力，无需长连接或公网回调服务。待处理提醒与普通通知使用同一机器人和项目群路由，不提供答案或审批按钮。完整项目目录用于本机路由；通知和持久化状态仍只保留项目目录名。Devin Local 的通知使用已配置的 Devin 机器人；未分群项目继续使用默认入口。

凭据和路由都保存在当前用户的 `0600` 配置中，设置窗口保存其他选项时也会保留这些配置。

### Claude 飞书文字回复

在 **设置 → 项目群 → Claude 飞书回复** 勾选 **允许已配置项目群中的 Claude 回复**，
或设置 `claude_reply_all_project_groups=true`。填写 **Claude 机器人自己的操作人 Open ID**
（`claude_reply_operator_open_ids`）。未勾选时可用 `claude_reply_project` 限定一个项目；
未勾选且目录留空则关闭项目群回复。默认关闭。
没有配置项目群的 Claude 目录沿用默认通知入口；勾选 **允许默认通知入口中的 Claude 回复（未分群项目）**
或设置 `claude_reply_default_enabled=true` 后，也可以引用回复新通知。这个开关与项目群回复独立，
使用默认机器人的 `allowed_operator_open_ids`，不使用 Claude 独立机器人的 Open ID。
默认机器人需具备对应的单聊消息或群内 @ 消息权限，并订阅 `im.message.receive_v1`。
同一个默认机器人通过引用关联选择 Codex 或 Claude，保留一条长连接；私聊无需 @，群内保留自动 @。
`claude-default-reply-bindings.json` 单独保存默认入口的 Claude 关联，原 Codex 关联文件继续沿用。
配置项目群后，新通知进入项目群；已经绑定的默认入口旧通知仍可回复，升级前未绑定的通知不能自动恢复。
Claude 机器人需开通群内 @ 消息读取权限，订阅 `im.message.receive_v1`，选择长连接并发布。
获取操作人身份时可用 `im:chat.members:read`；不同应用的 Open ID 不能混用。

在该项目目录运行：

```bash
vibe-monitor claude
# 已退出的旧对话，可由本人显式打开：
vibe-monitor claude -- --resume SESSION_UUID
```

这是 Claude Code 官方 Channels 研究预览功能，需要支持 Channels 的 CLI、账号与组织策略。
启动时确认 Claude 显示的本地开发通道提示。已有运行中的会话无法补接；先正常结束同一会话，
再通过上面的入口打开。该启动器沿用原工具权限和用户设置，没有跳过权限审批。

收到橙色 Claude 通知后，引用回复并保留飞书自动带出的 @Claude。
只接收白名单真人的 1–4000 字文字，不接收附件，不猜测“最近一个”对话。
正常提交不另发回执，没有重复尾注；完成结果继续由原 Stop Hook 发往当前项目群或默认入口。
本地仅持久保存引用关联与去重 ID，不保存输入正文，关联不自动过期。

原 Claude 进程必须保持打开。每次转发核对原 PID、会话 UUID 和项目；
`/clear`、切换会话或退出后关闭旧入口，需重新连接目标会话。
Channels 提供原进程内的消息排队，没有模型已处理的确认；异常或超时不会自动重试。
建议收到本轮结果后再回复：实测当前 Claude Code 在工具运行中收到的新文字可能将其作为外部参考，
未必执行其中的指令。送达原进程不等于已执行；本轮结束后的正常回复往返已验证。

**先处理待办，再发新指令。** 权限确认、选择题、计划批准或 MCP 输入未处理时，
该会话的飞书新文字不会进入 Channels，也不留待之后自动补发；机器人提示处理完后重新发送。
其他会话不受影响。所有待办在原 Claude 客户端处理；文字“同意”不会代替选择或审批。

发送前同时检查 Claude 原进程的实时 `waiting` 状态与仍在执行的审批 Hook。
Hook 在状态上报前登记，只在内存中保留进程身份；确认处理完毕后，不必等待获批工具运行结束即可发送后续指令。
电脑拒绝或取消即使缺少结束 Hook，也不会留下阻塞回复的标记。状态无法确认时拒绝发送。
这不改变 Claude 的工具权限。

### Devin Local 完成通知与摘要

Devin、Cursor 和 Hermes 只发送状态、完成通知及摘要；飞书文字互动仅用于 Codex 和 Claude。
Devin 沿用原来的桌面入口和登录，不需要新增 ACP Agent，也不需要为通知功能另行登录。
安装时增量加入原生 Hook；已有会话可在下一次正常打开时加载新配置。

本轮结束后，根据原会话 ID 和实际目录读取最终助手正文，再使用已配置的 Devin 机器人发到对应项目或 worktree 群；未分群目录沿用默认入口。摘要遵守现有隐私开关，长内容以 HTML 附件发送。不使用其他会话或旧分支的正文替代缺失摘要。

### Codex 飞书文字回复

在 **设置 → 项目群 → Codex 飞书回复** 勾选 **允许所有本机 Codex 项目回复**，
或设置 `codex_reply_all_projects=true`。有项目群的 Codex 通知由 Codex 机器人发送和接收回复；
其他目录继续使用默认通知机器人与接收者。后来配置的新项目群也会使用同一规则。
未勾选时仍可填写一个限定项目目录；未勾选且目录留空才完全关闭回复。

项目群使用 Codex 机器人对应的操作人 Open ID；默认入口使用默认机器人的
`allowed_operator_open_ids`。Open ID 因应用而异，两套白名单不能混用。
每条通知关联准确的机器人、聊天窗口、项目和原 Codex 对话，不按最新活跃对话猜测。

Codex 机器人需 `im:message.group_at_msg:readonly` 权限；默认机器人需接收单聊消息的权限
（例如 `im:message.p2p_msg:readonly`），默认接收者为群时则需群内 @消息权限。
两者都需订阅 `im.message.receive_v1`，以长连接接收事件并发布配置。
只接受白名单真人用户引用 Codex 完成通知的 1–4000 字纯文字或不带附件的富文本。
群内保留自动带出的 @机器人，私聊无需 @。单独 @机器人、回复其他 AI、旧的未关联通知、
跨聊天窗口的引用、其他群、机器人消息及附件都不会选取或启动另一个对话。

回复使用当前官方 Codex 的 `thread/read` 校验会话项目，再通过
`thread/queue/add` 排队。发送端不调用 `thread/resume`、`turn/start` 或审批接口；
由原来持有会话的 Codex 处理，运行中等待本轮结束，空闲时通常在约 10 秒内发现
队列。需保持电脑及该 Codex 对话打开；已卸载的会话需在电脑重新打开后才会处理。
这是基于实验性 app-server 的试用入口，当前实际验证版本为 CLI 0.163.0 /
桌面内置 0.163.0-alpha.11.1；旧版本应先确认队列兼容性。

在群里对 Codex 消息点“回复”时，飞书会自动 @发送者，保留自动带出的 @即可，
无需手动重复输入。普通群消息仍不自动选择对话。成功入队后不另发确认消息，
最终结果照常通知；引用无效、提交失败或状态未知等情况仍会提示。
通知末尾不再重复附带回复说明；是否显示说明不影响消息与原会话的关联。

启用后新发出的完成卡片、HTML 附件及可关联的异常反馈都关联到同一个会话；
此前仍保留关联的入队回执也可继续回复。
消息与会话关联以及提交去重记录不自动过期，不按时间或数量清理，daemon 重启后保留。状态文件
`codex-reply-bindings.json` 与 `codex-default-reply-bindings.json` 分别保存 Codex 和默认机器人的
关联，权限为 0600，仅保存消息/会话/聊天 ID、聊天类型、时间与项目散列，
不保存提问正文、摘要、凭据或完整目录。入队前记录去重 ID；超时或错误不会
自动重试，提交状态未知时须先到电脑检查。飞书结果仍按原有摘要隐私设置发送。
已有单项目关联直接沿用，扩展后仍可回复；旧版本已清理或从未建立的关联不会恢复。
未关联的旧通知需要在电脑继续原对话一轮，再引用新通知。删除本地关联记录、原 Codex 对话，
或更换机器人、限制允许的群和项目后，原通知可能无法继续对话。
“不自动过期”不替代原对话的存在和加载要求。
这项功能不替代电脑端的选择或权限确认。

### 默认通知

飞书与企业微信是并行通道。保留上面的 `[notifications.wecom]` 配置并同时启用
`[notifications.feishu]`，同一个事件可以送达两个平台。Vibe Monitor 使用官方
`lark-channel-sdk` 主动建立长连接，不需要公网服务器或回调端口。

先在飞书开发者后台创建企业自建应用、启用机器人，并按后台提示开通发送机器人
消息和上传文件所需权限；启用普通文字回复的机器人另需对应消息接收权限。事件接收方式选择长连接，发布应用后确保目标
用户或群聊可以接收机器人消息。App Secret 不要写入源码或聊天记录。

飞书普通通知使用彩色卡片，标题为“工具名称 · 状态”，不显示 Vibe Monitor 副标题，正文分为项目、事件时间和任务摘要。时间使用本机时区，项目只显示目录名。固定配色如下：

| AI | 标题栏颜色 |
| --- | --- |
| 🟦 Codex | 蓝色 |
| 🟧 Claude | 橙色 |
| 🟪 Cursor | 紫色 |
| 🟩 Hermes | 绿色 |

完成、失败和待处理通过图标及文字区分；标题栏始终保留该 AI 的颜色。附件提示、上传失败预览和待处理提醒使用同一套配色。摘要仅在 `include_summary=true` 时显示；关闭时不发送摘要或附件。正文摘要按纯文本显示，避免 AI 输出中的卡片标记或提及被执行。桌面顶栏仍用四态颜色表达总体状态。

飞书 HTML 附件名采用 `Codex-20261008120000.html` 这样的“AI 名称-时间戳.html”格式，不再带 `vibe-monitor-` 前缀；Codex、Claude、Cursor、Hermes 采用首字母大写。例如 Codex 文档标题为 `Codex · Turn ended`，卡片标题为 `🟦 Codex · ✅ 本轮结束`。

飞书使用与企业微信相同的 500 字附件规则。Markdown 正文由 `markdown-it-py` 解析为独立 HTML，使用内置样式，不依赖外部资源。表格有边框、表头底色和交替行底色；单元格长文本自动换行，宽表在表格区域内横向滚动。代码块保持原始缩进并可滚动。列数超过表头的异常表格按原文保留，避免解析时丢失多余单元格；原始 HTML 作为文字显示，图片保留为文字链接。

HTML 直接以内存文件上传；只有
飞书确认文件消息成功后才会发送附件提示。如果应用尚未获得文件上传权限或文件
消息失败，通知只发送一条最多 500 字的明确截断预览，不会再把完整结论拆成多条
文本刷屏。企业微信仍使用无损分段文本作为附件失败时的保底。

飞书默认网络超时为 30 秒，包含上传附件和发送文件消息的总等待时间。
已有配置的显式超时值会保留；若日志出现 `Feishu notification timed out`，
可在“设置 → 飞书 / Lark → 网络超时”调整。1 秒通常不足以完成两个请求。

推荐在顶栏菜单选择 **设置… → 飞书 / Lark** 完成配置；图形窗口会把凭据保存
到权限为 `0600` 的用户配置文件。高级用户也可以把凭据放在权限为 `0600` 的
`~/.config/vibe-monitor/environment`：

```text
VIBE_MONITOR_FEISHU_APP_ID="cli_REPLACE_ME"
VIBE_MONITOR_FEISHU_APP_SECRET="REPLACE_ME"
VIBE_MONITOR_FEISHU_RECEIVE_ID="ou_REPLACE_ME"
```

然后在 `~/.config/vibe-monitor/config.toml` 中启用通道：

```toml
[notifications.feishu]
enabled = true
receive_id_type = "open_id"
allowed_operator_open_ids = ["ou_ALLOWED_OPERATOR"]
timeout_seconds = 30
include_summary = false
domain = "https://open.feishu.cn"
```

`receive_id` 是通知接收者；`allowed_operator_open_ids` 是默认入口普通回复的用户
白名单，同时用于自动 worktree 群的成员配置，两者可以相同，也可以不同。国际版 Lark 使用
`domain = "https://open.larksuite.com"`。修改后执行：

个人 Open ID 可在与当前 App ID 相同的飞书自建应用中查询：打开飞书开放平台的
**API 调试台**，选择通讯录接口“通过手机号或邮箱获取用户 ID”
（`contact/v3/users/batch_get_id`），将 `user_id_type` 设为 `open_id`，返回的
`user_id`（形如 `ou_xxx`）即可填写。若接口提示无权限，需要为应用增加读取用户
ID 的通讯录权限并重新发布版本。

```bash
chmod 600 ~/.config/vibe-monitor/config.toml ~/.config/vibe-monitor/environment
systemctl --user restart vibe-monitor-daemon.service
```

Claude Code 和 Codex 使用自动安装的状态 Hook。选择题、权限请求、计划确认和 MCP 输入只触发待处理提醒；Hook 标准输出始终为空，不输出答案或许可。原客户端决定何时继续，Vibe Monitor 不会替用户选择，也不会附加 600 秒手机等待。

旧配置中的 `remote_approval_enabled`、`remote_claude_questions_enabled`、`codex_question_project` 和 `approval_timeout_seconds` 不再生效，保存设置时不再写入。历史卡片没有可回传的待办；点击后只显示停用提示。自动接入会将本工具原先的 Claude 620 秒交互 Hook 改为 5 秒上报时限，保留其他 Hook 与用户设置。现有 Codex Hook 定义保持不变，避免使原生信任失效；即使配置仍保留旧的超时上限，新程序也只上报状态后立即退出。这些时限均不限制用户在原客户端答题的时间。

