# xiaoai-speaker

Control Xiaomi XiaoAi (小爱) smart speakers from [Hermes Agent](https://github.com/NousResearch/hermes-agent) — sign in with a Xiaomi account (password plus an optional SMS verification code), list speakers, play an audio URL, speak text with the native XiaoAi voice, stop playback, and read playback status. No Home Assistant required.

This is a community plugin. It is an **unofficial** client: it talks to the same Xiaomi endpoints the official XiaoAi / Xiaomi Home apps use, and it is not affiliated with Xiaomi.

## What it does

Six tools in the `xiaoai` toolset:

| Tool | What it does |
|---|---|
| `xiaoai_login` | Sign in with the configured Xiaomi account. Tries a silent token refresh first; if Xiaomi triggers an SMS security check, sends a code to the bound phone and returns — you call the tool again with `sms_code`. |
| `xiaoai_devices` | List the speakers on the account (`did`, `name`, `online`). Speaker-type devices only. |
| `xiaoai_play` | Play a direct http(s) audio URL on a speaker. The URL is fetched by the **speaker**, not this machine. |
| `xiaoai_say` | Speak text (≤1000 chars) with the native XiaoAi voice (TTS). |
| `xiaoai_stop` | Stop playback. Stop is the reliable method (pause is model-dependent). |
| `xiaoai_status` | Read playback status (`status`, `loop_type`, `volume`). |

## Requirements

- Hermes Agent **≥ 0.21.5**
- A Xiaomi XiaoAi speaker (LX05/LX06 and similar MiNA-capable models)
- A Xiaomi account with the speaker bound to it
- Python **≥ 3.10** on the Hermes host (the plugin is pure standard library — no third-party runtime dependencies)

## Setup

1. **Configure the credentials** through the Hermes config route (Desktop → Settings → Plugins, or `hermes plugins config`):
   - `xiaomi_account` — your Xiaomi account (phone number or email). Stored as a **config secret**.
   - `xiaomi_password` — your Xiaomi account password. Stored as a **config secret**.
   - `xiaoai_default_did` *(optional)* — default speaker device id; when unset, the first online speaker is used.

   Credentials are held by Hermes and read only through `agent.secret_scope.get_secret`; the plugin never reads `.env` or any other credential file itself.

2. **Log in** — ask the agent to run `xiaoai_login`, or call it directly:
   - The plugin first tries a **silent refresh** of a cached `passToken` (the normal daily path).
   - Otherwise it does a full password login.
   - If Xiaomi demands an **SMS verification code**, the code is sent to the phone bound to your account and the tool returns `{"status": "sms_code_sent", ...}`. Call `xiaoai_login` again with `sms_code` **within 5 minutes**. The plugin never blocks waiting for the code.
   - On success, session tokens and a stable device fingerprint are persisted to the plugin data directory with `0600`/`0700` permissions.

3. **Use the other tools** — they are gated on a valid session; if you are logged out they return a clear, actionable error.

## Tool reference

### `xiaoai_login`
Params: `sms_code` (string, optional).

Without `sms_code`: ensures the account/password secrets exist, tries a silent refresh, else does a password login. If Xiaomi sends an SMS code, returns `sms_code_sent` and a hint. With `sms_code`: completes OTP verification and persists the tokens. Failures return clean errors (wrong password → check your secrets; rate limit → the wait seconds).

### `xiaoai_devices`
No params. Returns `{devices: [{did, name, online}]}`. Speaker-type devices only.

### `xiaoai_play`
Params: `url` (required, http/https), `did` (optional), `title` (optional).

Flow: resolve the speaker → `player_set_loop` → `player_play_music` (the exact payload the official clients use) → status readback → `{ok, did, status, url, title}`. The URL is **not** fetched from the Hermes host; the speaker fetches it, so it must be directly reachable by the speaker (HTTP 200, no redirect chains).

### `xiaoai_say`
Params: `text` (required, ≤1000 chars), `did` (optional).

Native XiaoAi TTS via the mibrain `text_to_speech` scope. **TTS playback is not visible via `xiaoai_status`.**

### `xiaoai_stop`
Params: `did` (optional).

`player_play_operation {"action": "stop"}`. Stop is the reliable method — pause behaviour is model-dependent.

### `xiaoai_status`
Params: `did` (optional).

Returns `{status, loop_type, volume}` where `status` is `idle` / `playing` / `paused` / `stopped`.

The `did` parameter on `xiaoai_devices`–`xiaoai_status` is optional and resolved as: explicit `did` → `xiaoai_default_did` setting → the first online speaker from `device_list` (cached in memory for ~5 minutes).

**Session recovery:** every MiNA failure carries the API `code`, request path and a `requestId`. Session rejections are classified explicitly: HTTP 401/403 or the rejected-session envelope code (`-1`) raise `MinaAuthError` (confirmed), and a non-JSON body raises `MinaAuthError(suspected=True)` (a suspected session rejection — one controlled recovery, marked as suspected); any OTHER non-zero envelope code, valid JSON that is not an object, or a malformed payload is a plain `MinaApiError` and is reported as-is **without** refreshing. Only `MinaAuthError` (or a client-side `LoginError`) triggers ONE silent token refresh, after which the operation — including device discovery — is retried with the refreshed token. A rejected `device_list` call is reported as an error and is never returned as an empty speaker list; failed discovery results never enter the cache (only successful `device_list` answers do, including a genuine empty list; 5-minute TTL). A genuinely empty speaker list is returned as `{"devices": []}` by `xiaoai_devices`, and auto-selection reports "no online XiaoAi speakers found" without spending a refresh. If the silent refresh fails too, the session is marked dead and `xiaoai_login` runs the recovery chain (refresh once → password login). Every error also carries a recovery category (`auth_confirmed`, `auth_suspected`, `api_business`, `transport_failure`, `login_failure`; see `xiaoai.client.error_category`) so the refresh policy is driven by category, not by message text.

## Limitations

- `device_list` returns **speaker-type devices only**; other Xiaomi device types are not listed.
- **TTS is not visible in `xiaoai_status`** — the status readback reflects music/media playback, not mibrain TTS.
- **Pause is unreliable** — there is no dependable pause method across models; use `xiaoai_stop`.
- **`player_play_url` does not work** on LX05/LX06 (returns `code=1`); playback of an arbitrary URL goes through `player_play_music` with the official payload envelope instead.
- **URLs must be directly reachable by the speaker** (HTTP 200, no redirect chains) — the speaker, not the Hermes host, fetches the audio.
- The `online` field is derived from whatever status fields the response carries (`online`/`isOnline`, defaulting to `true` when absent).
- This is an **unofficial API**; Xiaomi may change or block these endpoints without notice.

## Disclosures

- **Network:** the plugin talks **only** to Xiaomi official hosts — `account.xiaomi.com` (account login, OTP, token exchange) and `api2.mina.mi.com` (MiNA device list, ubus mediaplayer operations, and mibrain TTS). No other domain is ever contacted.
- **Stored credentials:** your Xiaomi account and password are held by Hermes as config secrets (they never touch the plugin's own files). Session tokens (`passToken` / `serviceToken`), the pending OTP state, and the device fingerprint are stored in the plugin's data directory with `0600` file / `0700` directory permissions. On POSIX systems (Linux/macOS) the plugin enforces `0600` file / `0700` directory modes with `os.chmod`. On Windows POSIX mode bits are not honoured; the store lives inside the per-user Hermes profile plugin data directory, whose NTFS ACL inherits from the user's profile — keep that profile directory private to your user account.
- **Unofficial client:** this plugin uses the same API endpoints as the official XiaoAi / Xiaomi Home apps. It is **not affiliated with Xiaomi**, and Xiaomi may change or block these endpoints at any time.
- **SMS OTP:** login may trigger an SMS verification code (valid for 5 minutes); resends are rate-limited by Xiaomi.
- **No telemetry, no background processes, no self-update, no bundled audio sources** — playback is limited to user-supplied URLs.

## Permissions, capability model, audit & reliability

- **Capability / permission model** (plugin-internal; no Hermes host capabilities are requested — only public `ctx.register_tool` + `ctx.register_hook`): every tool belongs to a scope — `read` (`xiaoai_devices`, `xiaoai_status`), `auth` (`xiaoai_login`), `control` (`xiaoai_play`, `xiaoai_say`, `xiaoai_stop`). `xiaoai_permissions` (default `read,auth,control`) is the comma-separated grant list; set it to `read` for an observe-only setup. Unknown scopes fail closed.
- **Fine-grained authorization:** `xiaoai_allowed_dids` optionally restricts every operation (device listing, explicit/default/auto did resolution, and the approval hook) to a comma-separated speaker did allowlist.
- **Sensitive operation approval:** `xiaoai_login`, `xiaoai_play`, `xiaoai_say` and `xiaoai_stop` are escalated to Hermes' approval gate by a `pre_tool_call` hook. The approval prompt shows the exact target and content (speaker did / login account action, the audio URL or the text to be spoken); the returned `rule_key` is scoped to that exact action — `xiaoai_say:<did>:<sha256(text)>`, `xiaoai_play:<did>:<sha256(url)>`, `xiaoai_stop:<did>`, `xiaoai_login:<sha256(account)>` — so a remembered Session/Always approval never covers a different text, URL, speaker or account. Invalid calls (bad URL, empty/too-long text, non-allowlisted speaker, disabled scope) are blocked before any prompt; read-only tools are not gated.
- **Tool-call idempotency:** the mutating tools accept an optional `idempotency_key` (≤128 chars). Repeating the same call with the same key and identical arguments within 10 minutes returns the original result (`idempotent_replay: true`) without touching the speaker — and the approval hook skips re-prompting for that replay. Errors are never cached; reusing a key for different arguments is refused.
- **Timeout & failure recovery:** `xiaoai_timeout_seconds` (5–120 s, default 30) sets the HTTP timeout for every Xiaomi request; auth failures still get at most one silent-refresh retry and everything else fails cleanly with a categorized error.
- **Execution audit:** when `xiaoai_audit_log` is enabled (default), every tool call and approval decision appends a JSONL record to `audit.jsonl` in the plugin data dir (0600, rotated at 1 MB): tool, action class, target did, outcome, duration, and only *hashes* of spoken text / audio URLs / idempotency keys — tokens, passwords, SMS codes and raw text never enter the log.

## 中文简介

这是一个 Hermes 社区插件，用于控制小米小爱音箱（无需 Home Assistant）。支持：小米账号登录（密码 + 短信验证码）、列出音箱、播放音频 URL、小爱原生语音播报（TTS）、停止播放、查询播放状态。

- 本插件为**非官方**客户端，使用与官方小爱/米家 App 相同的接口，与小米公司无关联；小米可能随时变更或封锁这些接口。
- 账号密码由 Hermes 作为配置机密（secret）保管；会话令牌与设备指纹保存在插件数据目录中（POSIX 系统上用 `os.chmod` 强制 `0600`/`0700`；Windows 不识别 POSIX 权限位，数据位于当前用户 Hermes profile 的插件数据目录，依赖该 profile 目录继承的用户 ACL 保护，请保持该目录仅本人可访问）。
- 仅访问小米官方域名：`account.xiaomi.com` 与 `api2.mina.mi.com`。无遥测、无后台进程、无内置音源（仅播放用户提供的 URL）。
- 登录可能触发短信验证码（5 分钟有效），重复发送受小米频率限制。
- TTS 播报不会出现在 `xiaoai_status` 状态回读中；暂停行为因机型而异，请使用停止。

### 权限、审计与可靠性

- **能力权限模型**：不向 Hermes 申请任何宿主 capability（只用公开的 `ctx.register_tool` / `ctx.register_hook`）。每个工具归属一个 scope：`read`（`xiaoai_devices`、`xiaoai_status`）、`auth`（`xiaoai_login`）、`control`（`xiaoai_play` / `xiaoai_say` / `xiaoai_stop`）；`xiaoai_permissions` 默认 `read,auth,control`，设为 `read` 即只读模式；未知 scope 直接拒绝。
- **细粒度授权**：`xiaoai_allowed_dids` 可把设备列表、显式/默认/自动 did 解析、审批 hook 全部限制在音箱 did 白名单内。
- **敏感操作审批**：`xiaoai_login`、`xiaoai_play`、`xiaoai_say`、`xiaoai_stop` 通过 `pre_tool_call` hook 升级到 Hermes 审批门控；提示里显示精确目标与内容（音箱 did、音频 URL 或要播报的文字），`rule_key` 精确到该次动作（`xiaoai_say:<did>:<sha256(text)>` / `xiaoai_play:<did>:<sha256(url)>` / `xiaoai_stop:<did>` / `xiaoai_login:<sha256(account)>`），「始终允许」不会覆盖不同文字/URL/音箱/账号；非法调用（错误 URL、空/过长文本、白名单外音箱、未授权 scope）在审批前 block；只读工具不询问。
- **工具调用幂等性**：会改变状态的工具支持可选 `idempotency_key`（≤128 字符）；同 key 同参数 10 分钟内重复调用直接返回原结果（`idempotent_replay: true`）而不再操作音箱，审批 hook 对缓存重放也不再询问；错误结果不缓存，同 key 换参数被拒绝。
- **超时与失败恢复**：`xiaoai_timeout_seconds`（5–120 秒，默认 30）控制所有小米 HTTP 请求超时；鉴权失败仍最多一次静默刷新重试，其余错误按类别干净返回。
- **执行审计**：`xiaoai_audit_log` 默认开启，每次工具调用与审批决定以 JSONL 追加到插件数据目录 `audit.jsonl`（0600，1MB 轮转）：工具、动作类别、目标 did、结果、耗时，以及播报文本/URL/idempotency key 的**哈希**——token、密码、短信验证码与原始文本永不入日志。

## Project files

- [CHANGELOG.md](CHANGELOG.md) — release history.
- [SECURITY.md](SECURITY.md) — how to report a vulnerability privately.
- [RELEASING.md](RELEASING.md) — release checklist and the official catalog pin decision rule.
