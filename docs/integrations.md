# AI agent integrations

`vibe-monitor` converts provider-specific lifecycle input into the shared
`AgentEvent` model:

```python
from vibe_monitor.integrations import normalize_hook

events = normalize_hook("claude", hook_stdin_json)
```

The function returns a list so unknown and display-only events can safely produce
no state change. Supported provider names are `cursor`, `codex`, `claude`,
`devin`, `hermes`, and `antigravity`; common CLI aliases such as `claude-code` also work.
Current Devin Local/CLI hooks return in 0.28.0; legacy Cascade and Devin Cloud hooks remain unsupported.

Generic ACP support, including `acp-proxy`, was removed in 0.11.0. Devin is
notification-only as of 0.28.1; only Codex and Claude support Feishu text replies.

As of 0.31.0 all choices, tool approvals and plan approvals are notification-only.
Answer in the original AI client. There is no phone takeover mode, decision
callback to an AI, or 600-second phone wait. Ordinary quoted follow-ups remain.
Old decision cards can only be replaced by a retirement notice when clicked.

## DeepSeek Harness / DSH NEXT Desktop (0.35.0)

The installed DSH NEXT 2.0.24 desktop host exposes Cordis lifecycle events.
During automatic setup, Vibe Monitor adds one observer to the selected
`profiles/desktop/cordis.patch.yml` and places its standalone ES module beside
that file. The default home is `~/.dsh`. Open DSH NEXT once to create a desktop
profile. Run `vibe-monitor integrations --install`, then reopen DSH NEXT.
The troubleshooting panel and `vibe-monitor integrations` show configuration
status. To suspend observation, set `disabled: true` on the
`vibe-monitor-observer` entry and reopen the application.

The observer consumes new `session/event` records and agent lifecycle events.
It sends session ID, workspace path, status and a deduplication ID to the local
`vibe-monitor emit` command. A completed turn, a cancelled or blocked turn,
and an error or token limit map to completion, idle and failure respectively.
Approval requests and active `ask_user_question` calls raise attention. When
all pending calls resolve the session resumes working. Subagent turns are
excluded. Only status information enters notifications. Choices and approvals
remain in DSH NEXT. This integration targets the desktop profile.

## Google Antigravity (0.33.0)

Antigravity provides [official lifecycle Hooks](https://antigravity.google/docs/hooks)
for its App, CLI and IDE. Vibe Monitor detects `agy`, `antigravity`, or their
application data directories and incrementally adds a `vibe-monitor` group to
`~/.gemini/config/hooks.json`. Existing groups, including `orca-status`, stay intact.
An explicitly disabled Vibe Monitor group is never re-enabled automatically.
Do not place these hooks in `~/.gemini/antigravity-cli/settings.json`.
The example is `examples/hooks/antigravity-hooks.json`; merge its named group,
never replace the whole configuration. Restart the Antigravity session after setup.
Check configuration in Vibe Monitor settings under General / Troubleshooting,
or with `vibe-monitor integrations`, and inspect native registration with `/hooks`.

The command supplies `--event` because native stdin does not identify the event:

```sh
vibe-monitor hook antigravity --event Stop
```

| Native event | Observed state |
| --- | --- |
| `SessionStart` | Ready |
| `PreInvocation` | Working |
| `PreToolUse` for `ask_question` / `ask_permission` | Needs action in the original client |
| Other `PreToolUse`, all `PostToolUse` | Working, including recoverable tool errors |
| `Stop`, `fullyIdle=false` | Background work remains active |
| `Stop`, `fullyIdle=true`, `terminationReason=NO_TOOL_CALL` or legacy `model_stop` | Turn ended |
| `Stop`, `ERROR`, `MAX_INVOCATIONS`, `MAX_FORCED_INVOCATIONS`, `MAX_TOKEN_BUDGET_EXCEEDED`, raw error or legacy error/step limit | Failed |
| `Stop`, idle with another reason | Idle without a completion announcement |

Missing or invalid `fullyIdle` cannot produce a successful completion.
On Linux, Vibe Monitor also checks the `agy` process that launched each active
hook, directly or through a command shell. The private same-boot state file
keeps its PID and start time while the session is working or awaiting input.
If that process exits or its PID is reused, the daemon returns the session to
idle and logs `agy_process_exited` without sending a completion notification.
Newer hooks replace the previous binding. Missing owner information, unreadable
process metadata and elapsed time alone do not trigger cleanup. Other clients
and failed sessions keep their normal hook behavior.

Tool permission prompts that are not represented by `ask_permission` have no
separate documented permission-wait hook, so they cannot reliably turn the lamp yellow.
On successful completion, the hook accepts the visible last assistant message or reads the final record of the current conversation’s local transcript. A completed model reply supplies the summary to channels with summaries enabled. If the compact transcript marks the text as truncated, the same step in the full transcript supplies the answer. If the hook returns no summary, the Feishu worker checks the UUID-specific conversation log near the stop time and allows a brief flush delay. The local Orca host can also supply a visible reply for an identified completion with the same session, host turn and stop time. A missing or ambiguous reply is identified on the card. The service logs the lookup outcome, source and character count for diagnosis. The adapter omits prompts, reasoning, tool arguments and raw errors.
Hooks leave stdout empty, use the existing 0.75-second local IPC timeout and never
return an approval, inject a prompt, resume a session or handle Feishu text replies.

### Quota monitoring, updated 2026-12-22

Click the existing panel icon to view balances. Both providers' submenus are
read-only. Quota windows, reset times, last readings and query warnings appear
there. Open **设置 → 额度管理** for account identities and use **•••** on the
card for account actions.

The Debian package includes `vibe-monitor-quotas@vibe-monitor.local` for
GNOME Shell 50 with Ubuntu AppIndicators. The indicator adds the bundled
extension to the current user's enabled list at startup. It respects explicit
disables, global extension settings and locked preferences. If the running
Shell has not discovered the extension yet, the menu shows numbers.
Sessions with renderer versions 2–5 keep one bar per Gemini account
until the next login. Version 6 adds separate 5h and weekly bars under
a shared account heading. The extension draws rounded bars from
the existing menu labels without reading account files or contacting providers.
Disabling it restores the text labels. Multiple windows on one line keep
their original labels.

The menu and cards compare both providers on a linear time scale.
Expected use is 100 times the elapsed fraction of a window, using its reset
timestamp and duration. Codex supplies `windowDurationMins`. Antigravity's
`gemini-5h` and `3p-5h` span 300 minutes. The two weekly windows span 10,080
minutes. Unknown windows, missing reset times and timestamps outside the
current window have no marker. Disabled and amount-only windows have no
percentage bar. The local clock advances the estimate every minute without
querying a provider. Actual use is based on the last official reading.

The [official CLI status line](https://antigravity.google/docs/cli/statusline/)
can invoke a local command with JSON stdin containing `quota`, `plan_tier` and
`email`. Quota buckets expose `remaining_fraction` or `remaining_amount`,
`reset_time` / `reset_in_seconds`, and sometimes `disabled`. This is separate from
`context_window`, which measures context usage rather than subscription quota.
`/usage` (alias `/quota`) is the [official interactive refresh/view](https://antigravity.google/docs/cli/commands/usage/).

On this machine, `agy 1.5.16 --settings <temporary-json>` invoked a temporary
status-line reader without a model prompt. It exported `gemini-5h`, `gemini-weekly`,
`3p-5h` and `3p-weekly` buckets. The callback was observed during initialization;
this proves field availability, not that the backend had just refreshed every value.
Persistent settings and login credentials were not changed. A reset timestamp of
1970 must be treated as unspecified, not displayed as a real reset date.

Version 0.34.0 adds passive collection via `vibe-monitor antigravity-usage`
and the unified quota settings page. Automatic setup merges `statusLine` with
`stack_with_default=true`, preserving the built-in CLI status line. A different
custom command is never overwritten. No login stores or OAuth tokens are read.

Only account identity, plan, sanitized quota windows and receipt time are stored
in the private local `antigravity-accounts` directory. Identical exports are
coalesced for up to a minute; file monitoring updates the UI without API polling.
Initialization, missing values, disabled buckets and snapshots older than one
hour cannot show current available percentage bars. Reset values of zero remain
unknown. Receipt time records when Vibe Monitor received the official output.

Since 0.40.0, manual refresh uses [`agy usage --json`](https://antigravity.google/docs/cli/commands/usage/)
in a background worker. Google documents this command for agy 1.5.22 and later
with a Google login. On agy 1.6.1, `command.data.groups[].buckets` supplies the
quota windows without an account or plan. The monitor verifies the same Google
identity through `agy login --status` before and after the query and preserves the
last plan for that identity. Failed requests and login changes leave the previous
snapshot intact. Other accounts keep their own timestamps. File events, expiry
checks and preference edits only reload local data.

Codex and Antigravity both support hiding an account from the top-bar menu while
keeping its management card and restore button. Preferences persist separately
from credentials, names and ordering. Validation uses synthetic accounts only.
Antigravity summaries omit the `Google AI` plan prefix. Details and cards show
third-party model quotas and timestamps. Missing or stale Gemini windows remain
explicitly unknown. Each Gemini account card offers **名称与档位…**.
Names follow the Codex limit of 32 printable characters; clearing restores the
default title. Ultra accounts can be marked locally as **5x** or **20x**.
The current exports do not distinguish these tiers. The monitor keeps the
chosen label and does not infer the tier from percentages or account names.
The [official Google announcement](https://blog.google/products-and-platforms/products/google-one/google-ai-subscriptions/)
documents the two tiers; these are reference tiers, not a reading of the account's bill.
Preferences are kept separately in private `display-<account-key>.json` files,
survive incoming quota exports, and update both the menu and management card.
Manual Ultra labels are not applied if the official plan changes to another plan.
Version 0.38.0 adds **↑ 上移 / ↓ 下移** to Gemini cards, matching Codex.
The private `display-order.json` records stable account keys; the menu and cards
share this order, while quota exports, names, tiers and hidden states stay intact.
New accounts append after a saved order. Hidden accounts retain their position
and remain movable in settings; unavailable boundary moves are disabled.
Since 0.40.0, **从列表移除…** clears one local snapshot, name, tier, visibility
preference and order entry. A private `removed-<account-key>.json` marker uses
the hashed email key and contains no email or quota. The writer checks it under
the same lock as removal, including after a manual query. **重新添加当前账户**
requires a successful query with the matching agy login. Removal never signs
out of agy or changes a Google account. App/IDE-only collection remains unverified.

This route does not extract OAuth tokens or call private service endpoints.
Google's [additional terms](https://antigravity.google/terms) prohibit using third-party
tools to access the service with Antigravity OAuth. Using the documented local
customization interface is the supported technical route identified here, not a
blanket compliance guarantee for other implementations or quota circumvention.

## Local status diagnostics (0.39.0)

The hook CLI, daemon and indicator append allowlisted status metadata to
`~/.local/state/vibe-monitor/diagnostics/status.log` (or the configured state
directory). Match hashed session references and UTC+8 timestamps across
`hook/received`, `hook/normalized`, `hook/delivered`, `daemon/event_applied`
and `indicator/display_requested`. Hook failures record the exception type;
ignored hooks and rejected state events retain their reason. Antigravity
receipt records also retain valid invocation/execution/step numbers,
`fullyIdle` and recognized termination reasons, excluding tool arguments.

From 0.39.1, each manual refresh switches between two paths for the same SVG.
This triggers Ayatana's `NewIcon` signal even on an unchanged state. The
`alternate_icon` flag in `display_requested` identifies which path was used.
Ordinary polls keep the selected path until the next manual refresh.

Indicator records are emitted on changes, manual refresh/error clearing and
once per minute while unchanged. They describe the requested icon, not an
independent observation of GNOME rendering. Files rotate at 2 MiB with three
backups; concurrent local writers share a bounded lock. If logging fails or
the lock remains busy for 50 ms, a warning goes to stderr/the journal and
monitoring continues. Hook stdout remains empty. No diagnostic upload occurs.

## Normalized semantics

| Normalized event | Meaning | Status color |
| --- | --- | --- |
| `RUN_STARTED` | A prompt/turn is actively progressing | green |
| `USER_ACTION_REQUIRED` | A structured permission or input request is pending | yellow |
| `RUN_COMPLETED` | Turn/session ended normally; Claude/Codex label this "Turn ended", not overall task success | blue/ready plus reply notification |
| `RUN_PROGRESS` | Claude replied while background work remains in flight | green plus progress notification |
| `RUN_WAITING` | Claude replied with no in-flight work but a scheduled wakeup remains | blue/ready plus waiting notification |
| `REPLY_RECEIVED` | Claude replied without enough structured background state | blue/ready plus neutral reply notification |
| `RUN_FAILED` | The whole turn failed or stopped abnormally | red |
| `SESSION_IDLE` | A session exists but no turn is running | blue |

A tool can fail while the agent is still recovering. `PostToolUseFailure`, a
and false `tool_response.success` therefore
remain `RUN_STARTED`; only a turn-level failure becomes `RUN_FAILED`.

Missing optional fields are tolerated. If a provider omits `session_id`, the
normalizer uses the transcript filename when available, otherwise a deterministic
`unknown-*` ID and sets `metadata.session_id_inferred=true`.

Reply events retain the provider's full assistant message so outbound
channels can deliver it without truncation. When summary sharing is enabled, a
reply summary over 500 characters (or a WeCom message over its 2048-byte
text limit) is delivered as a short notice plus an in-memory attachment.
WeCom uploads Markdown through the group-robot media endpoint; Feishu renders
Markdown into a standalone HTML file and uses its existing file sender.
Attachment names use `Codex-20261008120000.html` for Feishu and
`Codex-20261008120000.md` for WeCom, without the application prefix.
Document headings and Feishu cards use `Codex`, `Claude`, `Cursor`, and `Hermes` casing.

Feishu HTML uses `markdown-it-py` with tables and strikethrough enabled, raw HTML
disabled, and image references rendered as text links. Inline CSS provides cell
borders, header/alternating-row colors, wrapped cell text, locally scrollable wide
tables, and code blocks that retain indentation. Tables with extra cells beyond
the header are preserved literally rather than losing those cells during GFM
rendering. No JavaScript or external resources are required; a restrictive CSP
also prevents automatic resource loading. The complete reply remains governed
by the existing `include_summary` option.
WeCom falls back to lossless UTF-8 text chunks when upload fails.
Feishu first confirms that the file message is visible before sending the short
attachment notice; a failed file is replaced by one explicitly truncated preview
of at most 500 summary characters, avoiding a misleading notice and a burst of
full-text chunks. Other event summaries remain capped at 500 characters, and no
summary or attachment is sent while the channel's `include_summary` option is
disabled.

Feishu renders ordinary notifications, attachment notices, bounded failure previews,
and pending-action notices with fixed provider headers: Codex blue, Claude orange,
Cursor purple, and Hermes green. Cards omit the application-name subtitle. Status uses a separate icon and label;
Project basenames, local event time,
and opt-in summaries occupy separate sections. Summary text stays literal inside the
card; custom diagnostic providers use a neutral grey header.

Feishu supports `[[notifications.feishu.bots]]` entries (`provider`, `app_id`,
`app_secret`) and `[[notifications.feishu.projects]]` entries (`path`, `chat_id`).
The graphical Settings window's 项目群 page edits both lists. Project matching
uses absolute directory boundaries, including descendants, with the longest root
winning. Linked worktrees may get their own groups as described below;
otherwise the original bot/recipient remains. Matched projects
use the provider bot, or the default bot when none is configured. A configured
bot's delivery error never redirects the notification elsewhere. Attachments and
notices retain the same bot and group throughout delivery.

Provider bots use the existing SDK's outbound HTTPS sender in webhook mode;
Vibe Monitor does not host a webhook server or open a new listening port.
The default bot and explicitly enabled reply bots use WebSocket connections.
Pending-action notices use the same provider identity and project routing as
other notifications. The status adapter discards question input, options and
plan content; ordinary replies retain their app-specific operator allowlists.
With automatic group management enabled, the default bot invites configured provider app IDs to bound chats. It must already belong to manually bound chats and have permission to invite. Failed or pending invitations are retried by the background worker.

### Smart notifications (0.45.0)

`notifications.smart_notifications` defaults to `false`. The status submenu
saves the preference with the existing configuration lock and asks the daemon
to reload only that flag. The menu reflects the active daemon setting.

In smart mode, native reply-bearing Stop events share one decision across
delivery workers and retries. State updates, hook timing, pending actions and
failures keep their original paths. The daemon opens the local Orca
`agent-hooks/last-status.db` and `orchestration.db` read-only. It matches the
provider, session, completed host turn, end time and available turn ID.
Only the known terminal mail wake-up with a matching return message or a
verified worker dispatch with a successful worker_done can be silenced.
Coordinator Run wake-ups, unmatched turns, missing or incompatible records
and inaccessible databases keep normal delivery. No agent mailbox is consumed.

The filter checks machine-generated prompt headers and message metadata.
It does not consult mail bodies, alter skills, call models or infer progress
from elapsed time. The local diagnostic action `orca_internal_reply` records
a suppression without prompt, message, project or terminal details.

### Completion push preferences (0.32.0)

`notifications.feishu.completion_notifications` defaults to `true`. Each existing
`[[notifications.feishu.projects]]` route can override it with `true` or `false`;
omitting that project field means inherit. The nearest explicit directory setting
wins, followed by the linked worktree's main checkout and then the global default.
Auto-created routes omit the override so later main-project changes still apply.

Feishu filters `REPLY_EVENTS` before creating a worktree chat or selecting a bot:
`RUN_COMPLETED`, `RUN_PROGRESS`, `RUN_WAITING`, and `REPLY_RECEIVED`. A disabled
completion sends neither a card nor an attachment. `USER_ACTION_REQUIRED` and
`RUN_FAILED` still use normal routing. This does not change local state, other
notifiers, inbound reply checks or existing quote bindings. Responses to Feishu
follow-ups also obey the outbound preference. Saving settings uses the existing
compare-and-save check and daemon restart; it never overwrites concurrently
created routes. Missing preferences keep the previous send behavior.

### Automatic project and worktree groups (0.36.0)

With `notifications.feishu.auto_worktree_groups=true`, the daemon checks local Orca main projects and registered worktrees of bound Git projects about every 30 seconds. The first complete inventory establishes a baseline. Later additions get their own group, including additions discovered after a restart. Existing worktrees still support creation on the first eligible notification. Explicit directory bindings take precedence. Other directories keep the configured default destination. Git discovery uses its NUL-delimited worktree listing.
The default bot creates the chat, invites its configured human operators (first
operator owns it), and the configured provider bots. This requires chat creation,
chat info and bot chat-list scopes on the default app. Existing reply permissions
on Codex/Claude do not need expansion. Group descriptions contain a hashed routing
marker, not the full path; visible names contain the worktree basename.

A lock serializes notification-driven group creation in the daemon. Feishu's create
UUID also de-duplicates requests for ten hours. Exact description lookup recovers
a group after a crash between creation and saving, including beyond that window.
The existing private `projects` configuration persists the mapping. Compare and
save under a file lock prevents a stale settings window or concurrent edit from
removing it. No extra route database, Git hooks or per-worktree config is created.
Creation, membership validation or persistence failure stops delivery with an
error; it does not send the event to the parent chat. Group creation runs in the
notification worker; the AI Hook does not wait for Feishu or group creation.

New groups enter the enabled all-project reply bridges and SDK allowlists before
sending the first notification. Notifications, attachments and attention notices
share the group. Exact provider, session, human operator, quoted chat and actual
cwd checks remain unchanged, including Claude pending-first handling. Restricted
single-directory reply mode is not expanded. Old group/default quote bindings
remain valid; old messages are not moved. Disabling automatic creation retains
saved routes. Moving a checkout to another path creates a new route; edit its
saved path to reuse the prior chat.

References: https://git-scm.com/docs/git-worktree and
https://open.feishu.cn/document/server-docs/group/chat/create .

### Orca display names (0.28.0)

While automatic worktree groups are enabled, a background worker checks local
Orca display names every 30 seconds through `orca-ide worktree list --json`.
It never runs Linux's bare `orca` screen reader, launches Orca, or edits a
checkout. Only local linked worktrees with complete unambiguous results qualify.
It changes the name of an existing private chat only when its description still
matches the exact Vibe Monitor worktree marker and its owner is allowlisted.
Manual routes and main groups are untouched. The default bot needs chat update
permission. A successful unchanged name is cached in memory to avoid repeated
HTTP calls; changed names and daemon restarts trigger verification again.
Errors keep the old name and are logged without blocking notification routing.
Orca display-name edits preserve the same path, chat and exact quote bindings.
Actual filesystem moves retain the separate path-routing behavior above.

### Devin Local / CLI observer hooks (0.28.0)

Devin Desktop's current Local agent shares the CLI hook format. Automatic setup
incrementally merges seven observer events into `~/.config/devin/config.json`:
SessionStart, UserPromptSubmit, PreToolUse, PermissionRequest, PostToolUse, Stop,
and SessionEnd. Other hooks, settings and permissions survive unchanged.
Restart an existing Devin Local connection to load updated hooks; Restricted
Mode does not load hooks. No permission grants or workspace-trust bypasses are added.

Events use the native `session_id`, per-turn `prompt_id` and `DEVIN_PROJECT_DIR`.
Missing IDs are warned about and ignored rather than merging concurrent sessions.
Work/tool events are green, PermissionRequest is a computer-handled yellow wait,
Stop is "Turn ended", and an explicit SessionEnd error is red. Imported Claude
hooks from the same Devin host stay suppressed to prevent duplicate notifications.

Stop does not document assistant text. The observer opens the native local SQLite
store read-only and selects only the exact session's current main-chain leaf,
checking the working directory and requiring a final assistant message without
tool calls. Other sessions, abandoned branches, user text, tool output, thoughts
and metadata are never used as the reply. Missing/incompatible data produces a
visible log warning and a generic completion notice, never a guessed summary.
The existing summary privacy switch and HTML attachment rules continue to apply.
This native Hook entry observes notifications; it cannot inject a follow-up into
an idle local session or answer permissions from Feishu.

Official references: https://docs.devin.ai/desktop/devin-local/customizations
and https://docs.devin.ai/cli/extensibility/hooks/overview .

## Codex text replies across projects (0.22.0)

`notifications.feishu.codex_reply_all_projects=true` enables replies to all
monitored Codex completions, including projects without a group. Configured
groups keep the Codex bot and its `codex_reply_operator_open_ids`; unmatched
directories keep the default bot/recipient and `allowed_operator_open_ids`.
Each bot retains one WebSocket connection and its own private binding file.
With the option off, `codex_reply_project` still limits replies to one configured
project root; an empty project disables them. All-project mode defaults off.
The settings page edits the mode and preserves both app-scoped operator lists.

The Codex bot needs `im:message.group_at_msg:readonly`. The default bot needs
the appropriate group-mention or private-message receive permission, such as
`im:message.p2p_msg:readonly`, for its destination. Both need the
`im.message.receive_v1` subscription and WebSocket delivery. Claude can separately enable the single-project trial below; other provider bots
stay outbound-only. Reading group membership for setup requires
`im:chat.members:read` (or an existing equivalent scope).

Only allowlisted humans quoting a bound notification in its original chat are
accepted. Group messages require a bot mention; private messages do not.
Quoted IDs identify exact Codex conversation UUIDs and project hashes. Raw
message metadata is available only in this reply channel's memory to retain
`parent_id == root_id` references omitted by the SDK's normalized ReplyRef.
Text batching and busy-queue merging are disabled to preserve separate targets.
No message content or raw event is logged or saved by the bridge.
Successful queue submissions produce no acknowledgement message; final results
use normal completion notifications. Invalid quotes, failures and uncertain
submissions still get explicit feedback. Previously retained acknowledgement IDs
remain usable. Feishu group replies automatically
mention the original sender; keep that mention when replying to a Codex message.
Notifications omit the repetitive reply-instructions footer while retaining
their quote bindings to the original conversation.

The restricted stdio client uses `thread/read` with `includeTurns=false` to
verify the current absolute project directory against the bound project hash,
then `thread/queue/add`. It never
loads/resumes a thread or starts/steers a turn, handles approvals, or reads/copies
authentication files. The normal Codex home is selected by the official binary.
The owning Codex process consumes the official durable queue when idle; if it
has unloaded the conversation, the user must reopen it. The experimental queue
was verified on CLI 0.163.0 and desktop 0.163.0-alpha.11.1 with isolated homes
and a local mock model; platform end-to-end results are recorded separately.

Private `codex-reply-bindings.json` and `codex-default-reply-bindings.json` keep
quote bindings and attempt IDs without age/count eviction, separately scoped
to each bot. Each binding retains its chat ID/type and project hash. The former seven-day,
1000-entry and 512-KiB load limits no longer apply. Legacy single-project records
inherit their exact old chat/project scope on load, preserving existing quotes
and deduplication; their scope is not guessed from current activity. Files contain
no prompt or full path. Attempt IDs are saved
before RPC; errors and ambiguous timeouts are reported without retrying.
Existing notification/attachment privacy and local permission policies remain unchanged.
Previously pruned or pre-feature notifications are not recovered or guessed from
the latest active session. Removing the local records or original Codex thread,
or restricting the configured bot/chat/project scope, can invalidate old replies.
No automatic expiration does not remove the original conversation's availability
and loading requirements.

## Installing command hooks

At daemon or desktop-launcher startup, Vibe Monitor detects installed Cursor,
Codex, Claude Code, Devin Local, and Hermes Agent installations. It
atomically adds only missing Vibe Monitor hook groups to the user configuration.
Existing hooks and unrelated settings are preserved; invalid JSON and symbolic
links are reported and left untouched. Expand **Settings → General → Troubleshooting → Integration status**
(**设置 → 常规 → 故障排查 → 接入状态**) to inspect Codex, Claude Code, Hermes Agent, Cursor, and Devin Local.
The **Re-detect and configure** button uses the same incremental setup. This
section and the adjacent icon demo are collapsed by default; neither occupies
a separate panel menu or settings page. The icon demo only changes the display
and can be returned to live status without sending notifications.

The installed application performs this step automatically. For diagnosis, the
same operation and status report are available as:

```text
vibe-monitor integrations --install
```

Each command hook reads one JSON object from stdin:

```text
vibe-monitor hook codex
vibe-monitor hook claude
vibe-monitor hook cursor
vibe-monitor hook hermes
vibe-monitor hook devin
```

Hook stdout is part of each agent's control protocol. `vibe-monitor hook` always
keeps stdout empty and returns after bounded local status delivery. Diagnostic
output belongs on stderr; no failure or user reply becomes an allow/deny answer.
The former 620-second Claude interaction hooks are shortened to a five-second
observer timeout; unrelated commands and custom timeouts are preserved. Existing
Codex definitions retain their timeout to preserve native Hook trust. The new
observer executable returns immediately regardless of that old upper bound.
These limits apply to hook reporting, not the original client's wait for the user.

### Codex Desktop, CLI and Orca

All use the native state Hooks below; no Vibe Monitor launcher or question bridge
is needed. Orca account selection, environment, cwd and CLI startup stay intact.
Hook trust is still the client's responsibility; existing trusted definitions are
preserved during this upgrade.

### Codex CLI

The dropdown shows the account name, official plan and current allowance.
[Pro plans](https://help.openai.com/en/articles/20001516-managing-usage-with-gpt-6-astra-in-chatgpt-and-codex)
use the weekly Codex allowance. For `pro`, `prolite` and `promax`, a missing
weekly reading stays unknown. Separately named model limits remain in the
details and cards. Other plans prefer a reported five-hour window and
otherwise show the available periods. Account details retain normal menu contrast.
**设置… → 额度管理**, a separate tab beside **常规**, contains live account cards with usage bars, reset/update times, rename/login actions, refresh and
add-account buttons, which take effect immediately without saving notification settings.
There is no separate quota window. Only official login stores appear; empty/name-only
directories are omitted, and cancelling a new login removes its pending row.
There is no three-account cap. Existing stores and names are discovered in place. Each launches the installed official `codex app-server` over stdio with
its own private data directory under `state_dir()/codex-accounts/account-N`.
Browser authentication is handled by `account/login/start`; normal polling uses
only `account/read` and `account/rateLimits/read`. No thread or turn is created,
and no reset/credit-purchase or active-client account switching is performed.
Quotas refresh once at startup and then every hour. The top-bar **立即刷新**
action refreshes both monitor state and all saved account quotas; the settings
window also offers **立即刷新额度**. Settings opened from the indicator share
its existing quota controller and do not start another timer. Standalone settings
start their own hourly polling and stop it on close. Cards use parsed official
numbers; missing/failed/in-flight/restricted values never become available bars.
The app follows the [Codex CLI subscription labels](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/subscription.rs).
The `planType` values `prolite`, `pro` and `promax` map to Pro 100, Pro 200 and Pro 500.
Each Codex summary places the remaining quota above the bar and usage values. All quota update,
last-success and reset timestamps use fixed UTC+8 with an explicit label,
independent of the system timezone. Unknown plans remain explicitly unknown. Each slot has a local, editable name in
`display-name.txt` (0600); blank restores the default, and renaming leaves
official credentials unchanged. Names stay with their slot after login changes.
Account cards in settings provide move-up/down buttons. The shared top-bar menu
and cards use the same display order, retained across refreshes and restarts.
`codex-accounts/display-order.json` (0600) stores only slot IDs; account directories,
names and credentials never move. New logins append after existing accounts;
deleting an account preserves the remaining relative order. Invalid or unwritable
order data produces a visible error without hiding existing quota accounts.
Account cards in settings offer confirmed local removal (删除账号…). Confirmation
removes only that monitor slot directory, including its login, name and cache;
cancel preserves it. Active requests block deletion, failures remain visible, and
the menu/cards update after success. Other slots and the normal Codex client
login remain intact; this never deletes the ChatGPT account. Deleted slots can
be added again with a fresh official login. Quota labels
follow `windowDurationMins`, multi-bucket results take precedence, and failed
reads suppress old percentages. Missing values stay unknown. Snapshots and
masked account labels are local and in memory; notification channels do not
receive them. Official Codex retains its own credentials in the private slot
directory; Vibe Monitor never parses or copies authentication tokens.

Current Codex lifecycle hooks provide the reliable baseline:

| Codex input | Normalized event |
| --- | --- |
| `UserPromptSubmit` | `RUN_STARTED` |
| `PermissionRequest` | `USER_ACTION_REQUIRED` |
| `PreToolUse(request_user_input)` | `USER_ACTION_REQUIRED` |
| accepted `PostToolUse(request_user_input_async)` | `USER_ACTION_REQUIRED` (question displayed, not answered) |
| `PostToolUse` | `RUN_STARTED` (also clears an answered approval state) |
| `Stop` | `RUN_COMPLETED` |
| `SessionStart` | `SESSION_IDLE` |
| `Interrupt`, `SessionEnd` | `SESSION_IDLE` (clears cancelled questions; existing failure remains visible) |

The automatic setup merges [codex-hooks.json](../examples/hooks/codex-hooks.json)
semantics into `~/.codex/hooks.json`. Start an interactive Codex session and open
`/hooks` to review and trust the exact command hook when Codex requests it. The
application never bypasses or forges this trust decision. If `/hooks` or the
`hooks` feature is absent, upgrade Codex.

Codex question hooks are observer-only. The normalizer retains neither question text
nor answers and emits no control output. Native blocking questions remain paused
until Codex receives a response or cancellation. The async tool returns an
`accepted` acknowledgement immediately: it means the question was displayed,
not that the user selected the first option. Its reminder does not pause Codex;
subsequent tool activity updates the working state. Strict waiting belongs to
the original Codex client's input/approval flow, not the notification transport.
New `PreToolUse`, `Interrupt` and `SessionEnd` entries need the normal Codex hook
trust review. No trust bypass or blanket approval is installed.

`PermissionRequest` is observer-only on direct CLI, desktop app-server and Orca
sessions. It emits an attention event, returns with empty stdout, and leaves the
native approval prompt available immediately. The desktop pilot and its
`codex-desktop` / `vibe-monitor-codex` launchers were removed in 0.31.0.

Codex has no documented stable `StopFailure` hook. The normalizer additionally
understands documented `codex exec --json` and app-server events
(`turn.started`, `turn.failed`, `turn/completed`, approval requests, and `error`),
but app-server is still marked experimental. A process supervisor may pass a
non-zero top-level `process_exit_code` envelope as a medium-confidence fallback.
Never use a nested command exit code as the run result.

Codex `Stop`, successful `turn/completed`, and `agent-turn-complete` mean the
turn ended. Their cards say "本轮结束" and document headings say "Turn ended".
Ordinary commentary items do not generate completion events. Codex's current
Stop schema has no Claude-style background registry, so those fields are not
inferred or borrowed from Claude.

The legacy `notify` command currently receives only `agent-turn-complete`; it can
supplement completion alerts but cannot replace `PermissionRequest`.

Vibe Monitor ignores native hooks when the nearest Codex process is `app-server`
and the payload explicitly contains `transcript_path: null`. The desktop app's
ephemeral background checks (such as `ambient_suggestion_safety`) use this path
and can otherwise send internal JSON as a task-completion notification. Filtering
happens before state updates, across the full lifecycle.
This also excludes manually created transcript-free app-server sessions.

Codex can run [memory consolidation](https://github.com/openai/codex/blob/main/codex-rs/memories/write/src/phase2.rs)
outside the desktop app. These background hooks can stop after a tool call and
leave the indicator working indefinitely. From 0.39.2, a native Codex hook with
an explicit `transcript_path: null` and a `cwd` equal to the absolute
`$CODEX_HOME/memories` directory (default `~/.codex/memories`) is ignored
regardless of ancestry. Diagnostics record `codex_memory` without the path.
This also covers manually started transcript-free CLI tasks in that exact directory.
Other CLI tasks, including nested ephemeral sessions, remain monitored.

A missing field, an inaccessible/nonexistent transcript file, or a JSON-looking
final answer alone does not trigger filtering. No transcript contents or
internal Codex databases are read. There is no inactivity timeout for live tasks.

Feishu's default notification timeout is 30 seconds for the combined file upload
and message-delivery operation. Existing explicit timeout values remain in force;
the settings UI can raise an overly short value without changing credentials or
summary-sharing preferences.

Official references:

- [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- [Codex notifications](https://learn.chatgpt.com/docs/config-file/config-advanced#notifications)
- [`codex exec --json`](https://learn.chatgpt.com/docs/noninteractive#make-output-machine-readable)
- [Codex app-server events and approvals](https://learn.chatgpt.com/docs/app-server#events)

### Cursor Agent

Cursor loads global user hooks from `~/.cursor/hooks.json` using its native
version-1 schema. Automatic setup adds only missing direct command entries and
preserves existing hooks, custom fields, file permissions, and tools such as
Orca that already use the same file. Cursor watches this configuration and
reloads changes automatically.

Vibe Monitor installs these observer hooks:

| Cursor input | Normalized event |
| --- | --- |
| `sessionStart` | `SESSION_IDLE` |
| `beforeSubmitPrompt` | `RUN_STARTED`; prompt text is discarded |
| `preToolUse`, `postToolUse` | `RUN_STARTED`; tool input and output are discarded |
| `postToolUseFailure` | `RUN_STARTED`; an individual tool failure remains recoverable |
| `afterAgentResponse` | `RUN_COMPLETED` with the complete final assistant text for channel-controlled summary delivery |
| `stop(status=error)` | `RUN_FAILED` |
| `stop(status=aborted)` | `SESSION_IDLE` |
| `stop(status=completed)` | ignored because `afterAgentResponse` is the authoritative successful completion |
| `sessionEnd(reason=error)` | `RUN_FAILED`; other reasons become `SESSION_IDLE` |

`conversation_id` is the stable session identity, `generation_id` is the turn
identity, and only the first `workspace_roots` entry is used as the project path.
Prompts, attachments, tool inputs, tool outputs, thoughts, transcripts, user
email, and model parameters are not retained. Final assistant text follows the
same `include_summary=false` privacy default as every other provider.

Cursor's current Hook surface can return permission decisions from pre-execution
hooks, but it does not expose a separate event saying that the IDE's native
approval UI is waiting. Vibe Monitor therefore does not infer yellow from every
tool call and does not route Cursor decisions through Feishu. This integration
covers local Cursor Agent sessions that load the user-level file; Cursor Cloud
Agents do not load `~/.cursor/hooks.json`.

Official references:

- [Cursor Hooks](https://cursor.com/docs/hooks)
- [Cursor Hook configuration and user-level location](https://cursor.com/docs/hooks#configuration)
- [Cursor Cloud Agent Hook support](https://cursor.com/docs/hooks#cloud-agent-support)

### Claude Code

The automatic setup merges [claude-settings.json](../examples/hooks/claude-settings.json)
semantics into `~/.claude/settings.json`, then Claude Code's `/hooks` screen can
be used to verify the loaded source. Project-local settings remain untouched.

`PermissionRequest`, `PreToolUse(AskUserQuestion/ExitPlanMode)` and `Elicitation`
only report attention. Hooks never return `updatedInput`, permission decisions,
or persistent permissions, and never wait for a Feishu answer. Original question
text, options and plan content are not retained by the status adapter.
Imported Claude hooks inherited by Devin or Hermes remain suppressed.

CLI sessions in ordinary terminals and Orca use the same observer commands.
The official Claude Desktop application's local Code tab shares the user settings
and Hooks with CLI (see https://code.claude.com/docs/en/desktop#shared-configuration).
Automatic detection also recognizes an existing `~/.claude` directory without a
standalone CLI executable. This prepares the shared configuration for Desktop;
the current workstation has no official Claude Desktop app, so its GUI lifecycle
still requires target-machine validation. Chat and Cowork are separate surfaces.
No CLI wrapper, account route, MCP configuration or native permission mode is changed.

| Claude input | Normalized event |
| --- | --- |
| `UserPromptSubmit` | `RUN_STARTED` |
| `PreToolUse(AskUserQuestion/ExitPlanMode)` | `USER_ACTION_REQUIRED`; question and plan content are not retained |
| `PermissionRequest`, `Elicitation` | `USER_ACTION_REQUIRED` |
| `Notification(permission_prompt/elicitation_dialog/agent_needs_input)` | `USER_ACTION_REQUIRED` |
| `ElicitationResult`, `PostToolUse`, `PostToolUseFailure` | `RUN_STARTED` |
| `Stop` | Classified as progress, waiting, turn ended, or new reply from structured background state |
| `StopFailure` | `RUN_FAILED` using the structured API error category |

A Claude `Stop` ends a foreground reply, not necessarily the larger task. A
non-empty structured `background_tasks` array produces `RUN_PROGRESS`; the
indicator remains working and the reply is still sent. Empty background tasks
with non-empty `session_crons` produce `RUN_WAITING`. Scheduled wakeups are not
active computation or permission requests, so the indicator is idle, not green
or yellow. Both arrays explicitly empty produce `RUN_COMPLETED`. Missing or
malformed registry data produces `REPLY_RECEIVED`; the foreground has stopped,
but the notification makes no overall completion claim. Task commands,
descriptions, and cron prompts are not retained or forwarded. No message-word
heuristics or transcript scanning are used. Long replies in all four cases keep
the existing attachment and privacy behavior; existing notification delay and
cancellation settings also apply.

`Notification(agent_completed)` combines background success and failure. Without
an explicit structured `status`/`success` field it is recorded as a
medium-confidence completion, never guessed from message prose. The
`agent_needs_input` and `agent_completed` notification types require Claude Code
2.1.198 or later and fire only while agent view is open. The baseline example
registers only `Notification(agent_needs_input)`, because it covers a background
agent signal that has no equivalent foreground lifecycle hook. It deliberately
does not register `permission_prompt` or `elicitation_dialog`, which would
duplicate `PermissionRequest` and `Elicitation`. `ElicitationResult` clears the
yellow state after the user accepts, declines, or cancels the MCP request. The
normalizer still accepts the dialog Notification types for older custom configs,
but a config should select either the dedicated hook or its Notification fallback.

Official references:

- [Claude Code hook lifecycle](https://code.claude.com/docs/en/hooks#hook-lifecycle)
- [PreToolUse structured answers](https://code.claude.com/docs/en/hooks#pretooluse-decision-control)
- [PermissionRequest](https://code.claude.com/docs/en/hooks#permissionrequest)
- [Notification](https://code.claude.com/docs/en/hooks#notification)
- [Elicitation and ElicitationResult](https://code.claude.com/docs/en/hooks#elicitation)
- [Stop and StopFailure](https://code.claude.com/docs/en/hooks#stop)

### Hermes Agent

Hermes Agent 0.18 and later exposes observer-grade Shell Hooks in
`~/.hermes/config.yaml`. Automatic setup round-trip edits this YAML file and
preserves comments, unrelated settings, ordering, and file permissions. It
registers only these lifecycle events:

| Hermes input | Normalized event |
| --- | --- |
| `pre_llm_call` | `RUN_STARTED` |
| `pre_approval_request` | `USER_ACTION_REQUIRED` |
| `post_approval_response` | `RUN_STARTED` |
| `post_llm_call` | `RUN_COMPLETED` |
| incomplete `on_session_end` | `RUN_FAILED` or `SESSION_IDLE` when interrupted |

Hermes approval hooks expose a surface-specific `session_key`, while turn hooks
expose the conversation session. Vibe Monitor correlates all turn-scoped events
with Hermes' stable observer `turn_id`, so CLI, TUI, ACP, and Gateway approvals
cannot leave a duplicate working session behind.

Hermes intentionally requires first-use consent for each `(event, command)`
pair. The panel reports **需在 Hermes 中确认 Hook** until those exact commands
are trusted. Vibe Monitor does not set `hooks_auto_accept` or edit Hermes'
allowlist. A Gateway process that predates the configuration must be restarted
after consent; the panel reports this separately.

The normalizer retains IDs, project directory and state. On `post_llm_call` it
also retains only the non-empty string `extra.assistant_response`, as supplied by
the official Hermes shell-hook envelope, for the final summary. Short text and
long attachments use the existing per-channel `include_summary` privacy switch;
disabled channels send neither the final text nor an attachment. Missing, blank
or non-string final text produces a warning and the existing status-only notice;
the adapter does not guess from conversation history. It does not retain
`user_message`, commands, tool input or conversation history. State persistence
continues to omit final text.

When Hermes launches Claude CLI as a managed child process, that process inherits
the user's Claude hooks. Vibe Monitor detects the Hermes process ancestry and
suppresses the nested Claude copy, including duplicate attention notifications. The
outer Hermes Observer hooks remain authoritative, so a finished child cannot
leave a misleading sticky Claude session in the panel.

Official reference:

- [Hermes Agent Event Hooks](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/hooks.md)
- [Hermes Observer Hooks](https://github.com/NousResearch/hermes-agent/blob/main/docs/observability/README.md)

## Claude quoted replies via native Channels (0.25.0)

Set `claude_reply_all_project_groups=true` for configured project groups, or
leave it false and set `claude_reply_project` to one configured group root. Set
`claude_reply_operator_open_ids` to the Claude application's own human allowlist.
The Claude bot needs `im:message.group_at_msg:readonly`, WebSocket subscription
`im.message.receive_v1`, and a published version; group-member reads used during
setup require `im:chat.members:read`. These group settings do not enable replies
through the default recipient.

Separately enable `claude_reply_default_enabled=true` for unmatched projects sent
by the default bot. This uses that app's `allowed_operator_open_ids` and existing
message-receive permission/subscription; it also works without a dedicated Claude
bot or any project groups. Private replies need no mention, while a default group
destination requires one. The default bot retains one WebSocket connection and
selects the provider from the exact quoted message's binding, never its text or
the latest active session. Unknown or ambiguous quotes cannot submit; a Claude
failure never falls back to Codex. Both providers keep independent state files:
existing `codex-default-reply-bindings.json` remains unchanged, while new Claude
notifications use `claude-default-reply-bindings.json`. Bindings and deduplication
still have no automatic expiry and never store prompt content. Adding a project
group changes future notification routing, preserving previously bound default
quotes. Pre-feature unbound messages are not reconstructed. The option defaults
off so upgrades preserve existing reply scope; Settings exposes it independently.

Start the interactive session with `vibe-monitor claude`, or explicitly reopen
an exited session with `vibe-monitor claude -- --resume <UUID>`. The helper adds
only the local stdio MCP server and the official development-channel flag;
it keeps normal settings and permissions. Existing sessions cannot be attached.
Channels is an official research preview subject to CLI/account/org eligibility
and Claude's native startup confirmation. A socket alone does not prove native
Channels was accepted: confirm startup and test delivery in the actual session.

The server advertises only `experimental["claude/channel"]`, no tools or remote
permission capability. It declines the modern `server/discover` probe so Claude
negotiates the legacy MCP notification transport. After initialization it opens a
0600 Unix socket in a 0700 directory named by `CLAUDE_CODE_SESSION_ID`. Before each
notification it uses the official read-only `claude agents --json` to verify the
original parent PID, exact session UUID and working directory/project hash.
Missing, switched or ambiguous owners fail closed. `SessionEnd` invalidates the
endpoint before exit or `/clear`; MCP can otherwise retain its old environment
across `/clear`. Reconnect the intended conversation after a switch.

All Claude reply-bearing Stop classifications can bind their delivered message
IDs. Quote/operator/chat checks and persistent no-expiry dedup are shared with
Codex but each provider has a separate state file. Successful handoff stays
silent. The native notification API has no model-processing acknowledgement;
uncertain writes are not retried. Normal Stop hooks send results to Feishu.
Prefer replies after the foreground turn ends. In a live busy-tool test, the
channel text arrived but Claude treated it as external context and did not carry
out its instruction. Native delivery is not an execution acknowledgement;
the tested ordinary follow-up flow starts from an idle owner.
No prompt text or authentication data is stored by this adapter, and it never
starts/resumes a Claude process in response to Feishu or changes approval policy.

Pending actions take precedence over new text in that exact session. Before
writing a notification, the server rejects the native owner's `waiting` status
and unknown status values. Hooks also register pending attention before the
status event, covering the short interval while Claude can still report `busy`.
Only each blocking Hook's PID and Linux process start time are held in channel
memory. Each live Hook blocks its exact session; other tool completions cannot
release it. Process exit, interruption and PID reuse release that record without
waiting for a tool-completion event. Native waiting continues to block terminal
permissions, choices, plans and elicitation after the Hook exits. An approved
but still-running tool may accept follow-ups. This also handles native manual
rejection, which can return to idle without PostToolUse or Stop. Hook registration
and delivery share the channel lock. No tool inputs or prompt text are retained.

A rejected text is never queued or replayed after approval: fixed feedback asks
the operator to handle the original client prompt and send a new message.
Other sessions remain available. Quoted prose never answers an approval or
structured question. All choices and approvals stay in the original client.

Official protocol and eligibility: https://code.claude.com/docs/en/channels
and https://code.claude.com/docs/en/channels-reference .
