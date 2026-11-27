<p align="center">
  <img src="assets/banner.png" alt="Hermes Agent" width="100%">
</p>

# Hermes Agent ☤ — Interstellar fork
<p align="center">
  <a href="https://hermes-switchui.zi0n.space/">Hermes SwitchUI</a> |
  <a href="https://hermes-switchui.zi0n.space/docs/welcome/">SwitchUI Docs</a> |
  <a href="https://github.com/NousResearch/hermes-agent">Upstream Hermes</a>
</p>
<p align="center">
  <a href="https://hermes-switchui.zi0n.space/"><img src="https://img.shields.io/badge/SwitchUI-Live%20Site-18A558?style=for-the-badge" alt="Hermes SwitchUI website"></a>
  <a href="https://github.com/Interstellar-code/hermes-agent"><img src="https://img.shields.io/badge/Fork-Interstellar--code-7B61FF?style=for-the-badge&logo=github" alt="Interstellar-code Hermes Agent fork"></a>
  <a href="https://hermes-agent.nousresearch.com/docs/"><img src="https://img.shields.io/badge/Core%20Docs-Upstream-FFD700?style=for-the-badge" alt="Upstream Hermes documentation"></a>
  <a href="https://discord.gg/NousResearch"><img src="https://img.shields.io/badge/Discord-5865F2?style=for-the-badge&logo=discord&logoColor=white" alt="Discord"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="License: MIT"></a>
</p>

This is [Interstellar-code's](https://github.com/Interstellar-code) maintained fork of
[Hermes Agent](https://github.com/NousResearch/hermes-agent), the open-source AI agent
built by [Nous Research](https://nousresearch.com). It tracks the upstream runtime while
adding the self-hosted [Hermes SwitchUI](https://hermes-switchui.zi0n.space/), multi-agent
coordination, visual workflows, projects, personas, and fork-specific operational plugins.

---

## Hermes Agent + SwitchUI

[Hermes SwitchUI](https://hermes-switchui.zi0n.space/) is the self-hosted browser
workspace for this fork. It is a separate frontend repository, not a replacement for
the Hermes runtime.

| Layer | Responsibility |
| --- | --- |
| **Hermes Agent fork** | Models, conversations, tools, memory, sessions, gateway, scheduling, and persistence |
| **Hermes SwitchUI** | Browser chat and workspace, files, terminal, projects, boards, workflows, operations, and plugin views |
| **Plugins** | Interstellar capabilities such as A2A fleet coordination, visual workflows, projects, personas, and Matrix Memory |

- **Website:** [hermes-switchui.zi0n.space](https://hermes-switchui.zi0n.space/)
- **Documentation:** [hermes-switchui.zi0n.space/docs](https://hermes-switchui.zi0n.space/docs/welcome/)
- **Source:** [Interstellar-code/hermes-switchui](https://github.com/Interstellar-code/hermes-switchui)

### Hermes Agent capabilities
<table>
<tr><td><b>A real terminal interface</b></td><td>Full TUI with multiline editing, slash-command autocomplete, conversation history, interrupt-and-redirect, and streaming tool output.</td></tr>
<tr><td><b>Lives where you do</b></td><td>Telegram, Discord, Slack, WhatsApp, Signal, and CLI — all from a single gateway process. Voice memo transcription, cross-platform conversation continuity.</td></tr>
<tr><td><b>A closed learning loop</b></td><td>Agent-curated memory with periodic nudges. Autonomous skill creation after complex tasks. Skills self-improve during use. FTS5 session search with LLM summarization for cross-session recall. <a href="https://github.com/plastic-labs/honcho">Honcho</a> dialectic user modeling. Compatible with the <a href="https://agentskills.io">agentskills.io</a> open standard.</td></tr>
<tr><td><b>Scheduled automations</b></td><td>Built-in cron scheduler with delivery to any platform. Daily reports, nightly backups, weekly audits — all in natural language, running unattended.</td></tr>
<tr><td><b>Delegates and parallelizes</b></td><td>Spawn isolated subagents for parallel workstreams. In Desktop, choose their provider, model, and limits under Settings → Model → Subagents, then Apply the complete route. Write Python scripts that call tools via RPC, collapsing multi-step pipelines into zero-context-cost turns.</td></tr>
<tr><td><b>Runs anywhere, not just your laptop</b></td><td>Six built-in terminal backends — local, Docker, SSH, Modal, Daytona, and Vercel Sandbox — plus plugin backends such as Singularity/Apptainer. Daytona and Modal offer serverless persistence — your agent's environment hibernates when idle and wakes on demand, costing nearly nothing between sessions. Run it on a $5 VPS or a GPU cluster.</td></tr>
<tr><td><b>Research-ready</b></td><td>Batch trajectory generation, trajectory compression for training the next generation of tool-calling models.</td></tr>
</table>

---

## Quick Install

### SwitchUI + this Hermes fork (recommended)

The SwitchUI installer installs the required Interstellar Hermes fork first, then sets
up the browser workspace. Supported by the installer on Linux, macOS, and WSL2.

```bash
curl -fsSL https://raw.githubusercontent.com/Interstellar-code/hermes-switchui/main/install.sh | bash
```

### Hermes Agent fork only

#### Linux, macOS, WSL2, Termux

```bash
curl -fsSL https://raw.githubusercontent.com/Interstellar-code/hermes-agent/main/scripts/install.sh | bash
```

#### Windows (native, PowerShell)

Run this in PowerShell:

```powershell
iex (irm https://raw.githubusercontent.com/Interstellar-code/hermes-agent/main/scripts/install.ps1)
```

The source installer delegates Python 3.14, Node.js, npm, pnpm, ripgrep, FFmpeg,
and Python dependencies to PM. If Git is absent, it stages the verified Git
for Windows archive in Hermes' tool store. It does not replace your system Git.
See [installation methods](https://hermes-agent.nousresearch.com/docs/getting-started/installation)
for the separate MSIX/App Installer package and its update ownership.

> **Android / Termux:** A signed APT repository is available for aarch64 devices, with a `stable` channel (tagged releases) and a prerelease `canary` channel. The package includes Python, Node.js, and the TUI. Use the [Termux guide](https://hermes-agent.nousresearch.com/docs/getting-started/termux), not the desktop/server installer script.
>
> **Windows:** Native Windows is fully supported — the PowerShell one-liner above installs everything. If you'd rather use WSL2, the Linux command works there too. Native Windows install lives under `%LOCALAPPDATA%\hermes`; WSL2 installs under `~/.hermes` as on Linux.

After installation:

```bash
source ~/.bashrc    # reload shell (or: source ~/.zshrc)
hermes              # start chatting!
```

---

## Getting Started

```bash
hermes              # Interactive CLI — start a conversation
hermes model        # Choose your LLM provider and model
hermes tools        # Configure which tools are enabled
hermes config set   # Set individual config values
hermes config get   # Print individual config values
hermes gateway      # Start the messaging gateway (Telegram, Discord, etc.)
hermes setup        # Run the full setup wizard (configures everything at once)
hermes update       # Update to the latest version
hermes doctor       # Diagnose any issues
```

📖 **[SwitchUI documentation](https://hermes-switchui.zi0n.space/docs/welcome/)** ·
**[Upstream Hermes documentation](https://hermes-agent.nousresearch.com/docs/)**

---

## Interstellar extensions

These are additions maintained in this fork. They build on Hermes' plugin and service
surfaces so the upstream core can continue to move forward without turning every
extension into a permanent model-tool cost.

### Supported extensions

| Extension | What it adds |
| --- | --- |
| [**Hermes SwitchUI bridge**](plugins/hermes-switch-ui/README.md) | Authenticated frontend registration, heartbeat/status, settings sync, agent tools, and the backend API used by the separate SwitchUI workspace. |
| [**Projects**](plugins/projects/) | Named multi-folder workspaces, CLI and REST management, project activity, and explicit per-session project binding. |
| [**A2A Fleet**](plugins/a2a_fleet/README.md) | Hermes-to-Hermes peering plus managed Claude Code, OpenCode, Codex, and Antigravity executor deployment. Executor capabilities depend on the installed CLI and its authentication. |
| [**Workflow Engine**](plugins/workflow-engine/README.md) | YAML-defined DAG workflows with branching, parallel nodes, approval gates, cron polling, events, agent tools, and Kanban dispatch. The visual editor lives in SwitchUI. |
| [**Personas**](plugins/personas/README.md) | A canonical library of 20 personas, runtime list/get/apply tools, trusted `persona_ref` overlays, and a read API. SwitchUI wizard migration and write-side promotion remain follow-up work. |
| **Kanban extensions** | Board templates, scheduled tasks and board creation, project-linked tasks, dispatcher workflows, and restored dashboard APIs on top of Hermes Kanban. |

### Optional and transitional

| Extension | Status |
| --- | --- |
| [**Matrix Memory**](plugins/memory/matrix-memory/) | Optional Mnemosyne-backed vector, knowledge-graph, temporal, and wiki-bridge memory provider. Requires its pinned engine dependency and deliberate per-profile data-path configuration. |
| [**MCP Lazy**](plugins/mcp_lazy/README.md) | Fork-local compatibility layer that defers MCP schemas and promotes them on demand. Savings are workload-dependent; prefer upstream `tool_search` when it works for your provider configuration. |

`karpathy-self-improve` and `matrix_coder` have been retired and are no longer shipped.

---

## Documentation

### Interstellar fork and SwitchUI

| Resource | What's covered |
| --- | --- |
| [SwitchUI website](https://hermes-switchui.zi0n.space/) | Product overview, architecture, and the self-hosted browser workspace |
| [SwitchUI documentation](https://hermes-switchui.zi0n.space/docs/welcome/) | Installation, chat, files, terminal, projects, boards, workflows, operations, plugins, and troubleshooting |
| [Fork issues](https://github.com/Interstellar-code/hermes-agent/issues) | Bugs and feature requests specific to this repository |
| [Plugin READMEs](plugins/) | Implementation, configuration, limitations, and operational guidance for fork extensions |

### Upstream Hermes

| Section                                                                                             | What's Covered                                             |
| --------------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| [Quickstart](https://hermes-agent.nousresearch.com/docs/getting-started/quickstart)                 | Install → setup → first conversation in 2 minutes          |
| [CLI Usage](https://hermes-agent.nousresearch.com/docs/user-guide/cli)                              | Commands, keybindings, personalities, sessions             |
| [Configuration](https://hermes-agent.nousresearch.com/docs/user-guide/configuration)                | Config file, providers, models, all options                |
| [Messaging Gateway](https://hermes-agent.nousresearch.com/docs/user-guide/messaging)                | Telegram, Discord, Slack, WhatsApp, Signal, Home Assistant |
| [Security](https://hermes-agent.nousresearch.com/docs/user-guide/security)                          | Command approval, DM pairing, container isolation          |
| [Tools & Toolsets](https://hermes-agent.nousresearch.com/docs/user-guide/features/tools)            | 40+ tools, toolset system, terminal backends               |
| [Skills System](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills)              | Procedural memory, Skills Hub, creating skills             |
| [Memory](https://hermes-agent.nousresearch.com/docs/user-guide/features/memory)                     | Persistent memory, user profiles, best practices           |
| [MCP Integration](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)               | Connect any MCP server for extended capabilities           |
| [Cron Scheduling](https://hermes-agent.nousresearch.com/docs/user-guide/features/cron)              | Scheduled tasks with platform delivery                     |
| [Context Files](https://hermes-agent.nousresearch.com/docs/user-guide/features/context-files)       | Project context that shapes every conversation             |
| [Architecture](https://hermes-agent.nousresearch.com/docs/developer-guide/architecture)             | Project structure, agent loop, key classes                 |
| [Contributing](https://hermes-agent.nousresearch.com/docs/developer-guide/contributing)             | Development setup, PR process, code style                  |
| [CLI Reference](https://hermes-agent.nousresearch.com/docs/reference/cli-commands)                  | All commands and flags                                     |
| [Environment Variables](https://hermes-agent.nousresearch.com/docs/reference/environment-variables) | Complete env var reference                                 |

---

## Migrating from OpenClaw or another agent

If you're coming from OpenClaw, Claude Code, Codex CLI or Cursor, Hermes can import your settings, memories and skills (and, for OpenClaw, API keys when you ask for them).

**During setup:** `hermes setup` asks whether to import from another agent, pre-selects the ones it finds (`~/.openclaw`, `~/.claude`, `~/.codex`, `~/.cursor`), installs the official `agent-importers` plugin and runs the import with a preview first.

**Anytime after install:**

```bash
hermes plugins install agent-importers          # once per profile
hermes import-agent openclaw                    # interactive migration (full preset)
hermes import-agent openclaw --dry-run          # preview what would be migrated
hermes import-agent openclaw --migrate-secrets  # also bring allowlisted API keys
hermes import-agent claude-code                 # or codex / cursor
```

What gets imported from OpenClaw:

- **SOUL.md** — persona file
- **Memories** — MEMORY.md and USER.md entries
- **Skills** — user-created skills → `~/.hermes/skills/openclaw-imports/`
- **Command allowlist** — approval patterns
- **Messaging settings** — platform configs, allowed users, working directory
- **API keys** — allowlisted secrets (Telegram, OpenRouter, OpenAI, Anthropic, ElevenLabs), only with `--migrate-secrets`
- **TTS assets** — workspace audio files
- **Workspace instructions** — AGENTS.md (with `--workspace-target`)

`hermes claw migrate` still works as the older spelling. See the [OpenClaw migration guide](https://hermes-agent.nousresearch.com/docs/guides/migrate-from-openclaw) and [Import from Other Agents](https://hermes-agent.nousresearch.com/docs/user-guide/import-from-other-agents).

---

## Contributing

We welcome contributions to this fork. Search the
[fork issues](https://github.com/Interstellar-code/hermes-agent/issues) and
[pull requests](https://github.com/Interstellar-code/hermes-agent/pulls) first.

Start with the [PM developer workflow](website/docs/reference/package-management.md#developer-workflow)
for activation, daily use, dependency changes, and leaving the environment.
[Development Setup](CONTRIBUTING.md#development-setup) covers the separate test environment and verification commands.

---

## Community

- 🌐 [Hermes SwitchUI website](https://hermes-switchui.zi0n.space/)
- 📚 [SwitchUI documentation](https://hermes-switchui.zi0n.space/docs/welcome/)
- 🐛 [Interstellar fork issues](https://github.com/Interstellar-code/hermes-agent/issues)
- 💬 [Nous Research Discord](https://discord.gg/NousResearch) — upstream/community discussion

---

## License

MIT — see [LICENSE](LICENSE).

Based on [Hermes Agent](https://github.com/NousResearch/hermes-agent) by
[Nous Research](https://nousresearch.com). This fork and its extensions are maintained
by [Interstellar-code](https://github.com/Interstellar-code).
