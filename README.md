# Sheltie server

Server for the **Sheltie** app (iPhone; Android in closed testing). It runs on a Mac or a Windows PC. Sheltie lets you answer your coding agents from your phone: permission prompts, questions and plan approvals show up as notifications with Allow / Always allow / Deny buttons, so you can reply from the lock screen without opening the app.

It works two ways:

- **Without herdr-core (default).** The installer adds Sheltie hooks to Claude Code and Codex. Run `claude` or `codex` as usual in Terminal, iTerm, VS Code or Windows Terminal, and approvals, questions and plan approvals reach your phone. Without `hc`, you can also read conversations, check subscription limits, start new sessions from your phone (Claude Code, Codex, Antigravity, Gemini CLI, Copilot, Cursor, OpenCode, Qwen Code, Grok; started over ACP), send messages to or stop those sessions, and open the PC browser view (`localhost:8790`).
- **With [herdr-core](https://herdr.dev) (`hc`, optional).** Adds the live terminal screen and key input and `sheltie run`. Amp sessions also need it.

**Get the iPhone app:** [Sheltie on the App Store](https://apps.apple.com/app/id6837271201)

**Android:** closed testing on Google Play. [How to join](https://hyperfocuslab.app/en/sheltie/#android)

Not affiliated with herdr or Anthropic.

## Requirements

- The [Sheltie app](https://apps.apple.com/app/id6837271201) on your iPhone (iOS 18+), or the Android app from the [closed test](https://hyperfocuslab.app/en/sheltie/#android)
- macOS with `python3` (3.9+), or Windows 10/11 (x64) with Python 3.9+ from [python.org](https://www.python.org/downloads/)
- At least one supported agent CLI (Claude Code and Codex for hooks; the agents listed above for sessions started from your phone). herdr-core (`hc`) is optional and not installed by default, see above
- **[Tailscale](https://tailscale.com) installed on both the PC and the phone, signed in to the same account.** The app cannot reach the server without it. The server listens on `127.0.0.1` and is exposed only inside your tailnet with `tailscale serve`. It never uses Funnel.

## Install

### Step 0: install Tailscale on both

Install [Tailscale](https://tailscale.com/download) on the PC and on the phone, and sign in to the same account on both. Then continue with your OS below.

### macOS

```sh
curl -fsSL https://raw.githubusercontent.com/hyperfocuslab/sheltie/main/install.sh | sh
```

The installer copies the server to `~/.local/share/sheltie/`, creates a token in `~/.config/sheltie/` (mode 0600), registers a launchd agent, runs `tailscale serve --bg --https=8790 http://127.0.0.1:8790`, checks `/api/health`, and prints a QR code. Scan it with the Sheltie app.

Options: `--with-hc` (when piping `curl` to `sh`, set the variable on `sh`: `curl ... | SHELTIE_WITH_HC=1 sh`) downloads a pinned version of herdr-core (`hc`), verifies its hash, and installs it; by default `hc` is not installed. `--dry-run` prints what it would do. `--uninstall` removes the launchd agent, the `tailscale serve` entry and the Sheltie hooks, and keeps your config. `--no-hooks` skips the Claude Code and Codex hooks.

Show the pairing QR again:

```sh
python3 ~/.local/share/sheltie/sheltie.py pair
```

### Windows

Run this in PowerShell as your normal user. herdr-core (`hc`) is not installed by default. If you need it, set `$env:SHELTIE_WITH_HC=1` before running the command below (or pass `-WithHc` to a local `install.ps1`); the installer downloads a pinned version, verifies its hash, and installs it.

```powershell
irm https://raw.githubusercontent.com/hyperfocuslab/sheltie/main/install.ps1 | iex
```

The installer copies the server to `%LOCALAPPDATA%\sheltie\`, creates a token in `%USERPROFILE%\.config\sheltie\`, registers a Task Scheduler task (`Sheltie`, runs at logon without a console window), runs the same `tailscale serve` command, checks `/api/health`, and prints a QR code.

To uninstall, set `$env:SHELTIE_UNINSTALL=1` before the same command. With a local copy, run `powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall` (or `-DryRun`, `-WithHc`).

Show the pairing QR again:

```powershell
python "$env:LOCALAPPDATA\sheltie\sheltie.py" pair
```

## Hooks

The installer adds a hook block to `~/.claude/settings.json` and `~/.codex/hooks.json`, backs up the original, and leaves your other hooks alone. Uninstalling removes only Sheltie's block.

- Restart sessions that were already running. Hooks are read when a session starts.
- Codex asks you to trust new hooks once: run `/hooks` in Codex and choose Trust all.
- Codex has no Always allow, so the phone shows Allow and Deny only.
- If you don't answer within about 9 minutes, the prompt falls back to the terminal.
- Hook sessions are answer-only. To send messages to or stop a session without herdr-core, start a new session from your phone (over ACP); the live terminal screen and key input need herdr-core (`hc`).

## What it can do

The server calls `hc` with fixed argument lists and answers the hooks above. It has no endpoint that runs arbitrary shell commands. The phone can:

- list terminals and read their screens
- answer permission, question and plan menus (the menu is re-read right before any key is sent; a changed menu returns 409)
- send text and a fixed set of keys
- read the Claude Code session transcript (`~/.claude/projects/*.jsonl`, read-only)
- start `claude` in a folder under your home directory

Every request needs the bearer token.

## Tests

```sh
cd server && python3 -m unittest discover -s tests
```

## License

MIT
