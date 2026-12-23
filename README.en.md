# Vibe Monitor

**AI coding-agent status, account quotas, and action-needed alerts in the Ubuntu top bar.**

[中文](README.md) · [Releases](https://github.com/z429565955/vibe-monitor/releases) · [Changelog](CHANGELOG.md) · [Integration reference](docs/integrations.md)

Vibe Monitor is for Ubuntu users who work with several AI coding tools, projects, or subscription accounts. It brings scattered terminal and editor activity into one place so you can see **which agents are working, which need your attention, which turns have finished, and how much account quota remains**.

Current application version: **0.46.0**. The native interface is primarily in Chinese. Both README files describe the same features.

**Current main uses a source-available license: personal and internal business use are free; resale or inclusion in paid products requires a paid commercial license.** Published version 0.38.0 and earlier versions retain their original MIT rights. See [usage and commercial licensing](COMMERCIAL_LICENSE.md#english).

## A quick look

### Ubuntu top bar: one agent working

![Illustration of Codex working in the Ubuntu top bar](docs/images/ubuntu-topbar-single.png)

Vibe Monitor sits on the right of the top bar. Its icon color represents the current state, and the adjacent label identifies the relevant AI tool. The green play icon here means Codex is working, visible without opening the menu.

### Two different agents working together

![Illustration of Codex and Antigravity working together in the Ubuntu top bar](docs/images/ubuntu-topbar-multi.png)

When Codex and Antigravity are both working, one shared green status icon appears alongside `Codex + Antigravity`.

The panel counts sessions in the highest-priority state only. One or two tools use full names. Three or more show abbreviations and session counts, such as `GPT 5 · CC 1 · AGY 2`. The fixed display order is Codex (GPT), Claude (CC), Antigravity (AGY), Devin (DV), Cursor (CUR), Hermes (HM), and DeepSeek Harness (DS). Only the icon remains when all sessions are idle.

These two top-bar images are **AI-generated illustrations** with a fictional clock and sample task states. They contain no real desktop or private account data. Actual appearance varies with GNOME themes and display scaling.

### Top-bar dropdown: status and quota at a glance

![Vibe Monitor dropdown example](docs/images/menu-demo.png)

### Quota management: names, plans, balances, and account order

<a href="docs/images/quota-demo.png"><img src="docs/images/quota-demo.png" alt="Vibe Monitor quota management example" width="420"></a>

Click the image to view it at full size.

The dropdown comes from an isolated GNOME Shell 50 test desktop. The quota-management image uses GTK widgets. Both use **fictional accounts and sample balances**.

## What it helps with

| Situation | What Vibe Monitor does |
| --- | --- |
| Several agents are working on different projects | Combines their activity into a top-bar state and identifies the relevant agents. |
| You are working in another window | Sends desktop alerts for turn completion, failures, or actions that need your attention. |
| You use multiple Codex or Gemini accounts | Shows quotas in the dropdown, with naming, hiding, and ordering controls in settings. |
| You want updates on your phone | Optionally sends notifications through WeCom or Feishu / Lark. Summaries are off by default. |
| Notifications need to stay organized by project | Routes notifications to configured project or Git worktree groups in Feishu. |

**Four states:** 🔵 Ready · 🟢 Working · 🟡 Needs your action · 🔴 Failed. When sessions overlap, failure takes priority over pending action, working, and ready. “Turn finished” means a response has ended, not that the entire project is complete.

The monitor only observes permission requests, questions, and plan approvals. You handle them in the original AI client; Vibe Monitor does not approve execution or choose answers. Optional ordinary text replies through Feishu are a separate feature and are disabled by default.

## Supported tools

| Tool | Task status / notifications | Account quota |
| --- | --- | --- |
| Codex CLI / Desktop | Lifecycle hooks | Official local `codex app-server` queries |
| Claude Code | Native hooks | Not provided |
| Cursor Agent | Native hooks | Not provided |
| Hermes Agent | Observer hooks | Not provided |
| Devin Local / CLI | Native hooks | Not provided |
| Google Antigravity | Native hooks | Official `agy` CLI `statusLine` exports and manual `agy usage` queries |
| DeepSeek Harness / DSH NEXT | Local observer integration | Not provided |

See the [integration reference](docs/integrations.md) for event mappings and setup requirements. Each client must support its documented integration. Legacy Cascade, Devin cloud hooks, and unverified clients are not claimed as supported.

## Install and get started

The product targets **Ubuntu GNOME desktops**. The current release has been verified on Ubuntu 26.04.1, GNOME 50.1, and Wayland. Ubuntu 24.04 is a compatibility target, not a claimed completed desktop validation for this release. Windows is used only for some development tests.

1. Download the Debian package from [Releases](https://github.com/z429565955/vibe-monitor/releases/latest).
2. In the download directory, run:

   ```bash
   sudo apt install ./vibe-monitor_0.46.0_all.deb
   ```

3. Open **Vibe Monitor** from the application menu, then open the top-bar icon → **Settings / 设置…**.
4. Restart the AI clients you want to monitor so newly added hooks take effect.

On startup, Vibe Monitor detects supported local tools and incrementally adds missing integrations while preserving existing configuration. You can inspect them under **Settings → General → Troubleshooting / 设置 → 常规 → 故障排查**, or run:

```bash
vibe-monitor integrations
vibe-monitor integrations --install
```

If the icon is missing, check that GNOME's AppIndicator extension is enabled. The `.deb` declares desktop runtime dependencies. The wheel is intended for Python development and does not replace GTK, GNOME, or systemd setup.

## Account quotas

The panel keeps the status icon and tool names. Click the icon for account balances and expand an account for usage, resets and updates by window. Account details are read-only. Open **Settings → Quota management → •••** on an account card to rename, change login, hide, remove or edit its tier as applicable.

Codex shows the account, plan, window and remaining quota above the usage bar. Gemini groups five-hour and weekly readings under one account heading.

On GNOME Shell 50 with Ubuntu AppIndicators, the indicator automatically enables **Vibe Monitor Quotas** from the Debian package for the current user. While the extension awaits discovery, the menu shows numbers. Sessions with an older extension keep their native bars and weekly balance until the new layout loads on the next login.

Turn off **Vibe Monitor Quotas** in GNOME Extensions to use text readings in the dropdown. The indicator respects that choice and the bars in Settings remain available.

The menu, account details and quota cards compare **expected usage, actual usage and remaining quota**. Expected usage follows elapsed time in the current window. Two hours into a five-hour window, expected usage is 40%. At 55% actual usage, you are 15 percentage points ahead of that pace with 45% remaining.

The filled bar shows actual usage. A vertical mark shows expected usage and the orange segment highlights any excess. The estimate updates locally every minute. Actual usage comes from the last official reading. Missing or inconsistent timing shows an em dash for the estimate.

### Codex

Open **Settings → Quota management → Add account / 设置 → 额度管理 → 添加账户…** and complete the official browser login. The list adapts to the number of signed-in accounts.

The menu and settings use [Codex's own labels](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/subscription.rs) for Pro 100, Pro 200 and Pro 500. Vibe Monitor reads `planType` automatically and never accesses billing records.

- Rename, move up/down, hide/restore, or remove an account's Vibe Monitor login.
- Quotas refresh at startup and every **hour**. “Refresh now” updates them too.
- [Codex Pro has a weekly allowance](https://help.openai.com/en/articles/20001516-managing-usage-with-gpt-6-astra-in-chatgpt-and-codex). Its summary shows weekly usage or an unknown balance if the weekly reading is missing. Separate model limits appear in the details. Other plans prefer a reported five-hour window and otherwise show the available periods.
- Details and account cards show all reported windows, reset times, and update times in UTC+8.

The official Codex CLI must be installed. Each monitor slot uses a separate official login directory, leaving your normal Codex client's login in place.

### Gemini / Antigravity

After restarting the official `agy` CLI, accounts appear when its `statusLine` exports their quotas. The dropdown shows separate **five-hour and weekly bars** with expected usage, actual usage and remaining quota. Missing or disabled periods are marked individually. Click the account once for reset times and third-party model quotas.

- Use **Name and tier / 名称与档位…** to set a custom name and choose Ultra 5x or Ultra 20x.
- **Move up / down / ↑ 上移 / ↓ 下移:** save order immediately and update the top-bar menu. Hidden accounts keep their position.
- **Hide / restore:** keep an account card in settings while hiding its menu row.
- **Remove from list / 从列表移除…** clears the local quota, name, tier, hidden preference and order entry after confirmation. Only a marker keyed by the email hash remains to prevent automatic reappearance. The Google account and agy sign-in stay intact.
- **Add current account again / 重新添加当前账户** appears after removal. Sign in to that account in agy, then click this button to fetch fresh quotas. Set the name and tier again if needed.

The Ultra exports currently observed only identify `Google AI Ultra`, so the price tier cannot be detected automatically. Manual labels follow [Google's published tiers](https://blog.google/products-and-platforms/products/google-one/google-ai-subscriptions/); they do not represent a reading of your bill or actual payment.

“Refresh now” in the top bar or quota settings runs the [official `agy usage --json` command](https://antigravity.google/docs/cli/commands/usage/) for **the Google account currently signed in to agy**. Use **刷新当前账户** to refresh Antigravity alone. This requires agy 1.5.22 or later and a Google sign-in. Vibe Monitor checks the login before and after the query. If the request fails or the login changes, the previous data and timestamp stay intact.

Other accounts update through their own `statusLine` exports. Entries older than one hour are marked stale. Manual queries omit the plan, so the last plan for the same account is kept until the CLI supplies it. App/IDE-only quota collection has not been verified.

Quota monitoring does not rotate accounts, send inference requests to probe balances, or bypass provider limits.

## Notifications and privacy

Expand **Status** in the panel menu for session state, project basename and last activity. Switch between **All notifications** (default) and **Smart notifications** there without restarting the daemon, or use **Settings → General → Notification mode**.

Smart mode silences only verified internal Orca replies on this machine. Direct replies, coordinator reports, requests for action, failures and uncertain cases still follow the usual channel settings. It requires no additional agent prompts or model calls.

Desktop notifications work locally. WeCom and Feishu / Lark are optional and require your own bot configuration in settings.

- Assistant summaries are off by default. Enabling them may send assistant output; long Feishu summaries can be delivered as HTML attachments.
- Configure project groups, per-agent notification bots, and project/worktree completion-notification switches.
- Ordinary quoted replies for Codex and Claude require separate opt-in and an operator allowlist. Permissions and choices still remain in the original client.

See the [integration reference](docs/integrations.md) and the [detailed Chinese notification guide](docs/notifications.zh-CN.md).

Configuration defaults to `~/.config/vibe-monitor/`; private account state defaults to `~/.local/state/vibe-monitor/`. Account directories use `0700`; sensitive configuration and display preference files use `0600`. Codex credentials are maintained by its official client. Antigravity collection stores identity, plan, quota, and receipt time without copying its login tokens.

Do not commit or share your configuration, webhooks, app secrets, or account-state directories. Vibe Monitor is an independent project; using official client mechanisms is not an endorsement or blanket authorization from service providers.

## Diagnosing an incorrect status

If the icon disagrees with the menu, click **立即刷新** (Refresh now). This rereads the daemon state and requests the current icon again even if the state has not changed. It also refreshes both quota views. If the menu still shows a pending action, respond in the original AI client. **清除错误状态** (Clear errors) only acknowledges failed sessions.

On Linux, if `agy` exits without a final hook, Vibe Monitor returns its working and pending sessions to idle once it confirms that process has exited. Other processes, sessions without a known owner and failures keep their existing status.

Starting with 0.39.0, local diagnostics are recorded automatically in `~/.local/state/vibe-monitor/diagnostics/status.log`. A custom `VIBE_MONITOR_STATE_DIR` or `XDG_STATE_HOME` moves the log with the state directory.

- Records hook receipt/delivery, accepted or rejected state updates with reasons, and the status requested by the indicator.
- Manual refresh and error clearing are recorded even if the state stays the same. An unchanged display has one heartbeat per minute. Timestamps use UTC+8.
- Each file is limited to 2 MiB, with three backups (`.1` newest, `.3` oldest): about 8 MiB total. Retention depends on activity, not a fixed number of days.
- The directory uses `0700` and files use `0600`. Sessions use hashed references. Logs exclude conversation text, tool arguments, project paths, account emails, tokens and webhooks, and are never uploaded automatically.

If the icon still looks wrong, note the time and inspect this file and its backups. A `display_requested` entry records the icon request. It cannot confirm the pixels GNOME rendered. If the file cannot be written, the error type is reported to the system journal and monitoring continues.

## How it works

```mermaid
flowchart LR
    A[AI client hooks] --> B[Local Vibe Monitor daemon]
    B --> C[Ubuntu top-bar status]
    B --> D[Desktop notifications]
    B --> E[Optional WeCom / Feishu]
    F[Official local Codex interface] --> G[Account quota view]
    H[Antigravity statusLine and manual usage queries] --> G
    G --> I[Dropdown menu / settings cards]
    J[Permissions, questions, plan approvals] --> K[User acts in the original AI client]
```

## Run and test from source

```bash
sudo apt install $(grep -Ev '^(#|$)' packaging/ubuntu-packages.txt)
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e .
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
```

Run `.venv/bin/vibe-monitor daemon` and `.venv/bin/vibe-monitor indicator` in separate terminals. Avoid running duplicate instances alongside the installed services.

For a Debian build, install the dependencies listed in `packaging/ubuntu-build-packages.txt`, then run `dpkg-buildpackage -us -uc -b`. The local package archive includes `VALIDATION.txt`, distinguishing source tests, isolated package checks and local installation status.

## History and licenses

The first public import includes **10 archived versions, 0.34.4–0.38.0**. These are release snapshots checked against their archived packages, not invented original development commits. The earliest five have incomplete development files; see [release provenance](docs/release-history.md).

Current main uses the [Vibe Monitor Source-Available License 1.0](LICENSE). This is source-available, not an OSI-approved open-source license:

| Use | Licensing rule |
| --- | --- |
| Personal or internal business use | Free |
| Using it to help develop a paid product without including its code or program in that product | Free |
| Sharing original or modified copies free of charge, outside a paid product | Free; retain applicable licenses and notices |
| Reselling the original or a modified version, or including its code or program in a paid product | Separate paid commercial license required |

Paid integration does not depend on whether Vibe Monitor is the main feature or has an itemized price. See [usage and commercial licensing](COMMERCIAL_LICENSE.md#english) for contact details, boundaries, and earlier licenses.

**Existing MIT permissions are not withdrawn.** Published `v0.34.4`–`v0.38.0`, earlier main-branch history, and code already licensed under MIT retain those rights; see the [original MIT license](docs/legacy-mit-license.txt). The 0.39.0 package carries the current source-available license; original 0.38.0 downloads retain their original license.

The bundled Lark Channel SDK and Protocol Buffers retain their MIT and BSD-3-Clause licenses, respectively; see [vendor/lark-channel-sdk](vendor/lark-channel-sdk/).
