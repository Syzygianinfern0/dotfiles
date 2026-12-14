// Status line for the OpenCode TUI, mirroring the Claude Code ccstatusline setup
// (~/.config/ccstatusline/settings.json): same three rows, labels and 256-color palette.
//
//   Model: <model>  Thinking: <variant>  cwd: <dir>  ⎇ <branch>  (+ins,-del)
//   ↻ <compactions>  Context: ▓▓▓░░░░░░░ 50k/262k (19%)  Cost: $0.00
//   Skill: <last skill>  Session ID: <id>
//
// Rendered as a full-width bar at the bottom of the window. Git change counts come from `git diff HEAD --shortstat`,
// refreshed every 5 seconds (ccstatusline's gitCacheTtlSeconds), since OpenCode's data API
// only exposes the branch.
import { Plugin } from "@opencode/plugin/tui"
import { spawn } from "node:child_process"

// xterm 256-color values ccstatusline uses for cyan, magenta, brightBlue, yellow, green, brightBlack.
const COLOR = {
  model: "#008787", // 30
  cwd: "#875f87", // 96
  git: "#87afff", // 111
  context: "#d7af00", // 178
  cost: "#5faf00", // 70
  meta: "#5f5f5f", // 59
}

const GIT_REFRESH_MS = 5000
const BAR_CELLS = 10

function shortstat(directory: string): Promise<{ ins: number; del: number } | undefined> {
  return new Promise((resolve) => {
    let out = ""
    const child = spawn("git", ["diff", "HEAD", "--shortstat"], { cwd: directory, stdio: ["ignore", "pipe", "ignore"] })
    child.stdout.on("data", (chunk) => (out += chunk))
    child.on("error", () => resolve(undefined))
    child.on("close", (code) => {
      if (code !== 0) return resolve(undefined)
      const ins = Number(/(\d+) insertion/.exec(out)?.[1] ?? 0)
      const del = Number(/(\d+) deletion/.exec(out)?.[1] ?? 0)
      resolve({ ins, del })
    })
  })
}

function kilo(tokens: number): string {
  return tokens >= 1000 ? `${Math.round(tokens / 1000)}k` : `${tokens}`
}

export default Plugin.define({
  id: "me.statusline",
  setup(context) {
    const [git, setGit] = context.storage.memory("git", {
      initial: { directory: "", ins: 0, del: 0, repo: false },
    })
    const synced = new Set<string>()

    const directoryOf = (sessionID?: string) =>
      (sessionID && context.data.session.get(sessionID)?.location.directory) ||
      (context.location ?? context.data.location.default()).directory

    let watched = directoryOf()
    const refreshGit = async () => {
      const directory = watched
      const stat = await shortstat(directory)
      setGit((draft) => {
        draft.directory = directory
        draft.repo = stat !== undefined
        draft.ins = stat?.ins ?? 0
        draft.del = stat?.del ?? 0
      })
    }
    void refreshGit()
    const timer = setInterval(refreshGit, GIT_REFRESH_MS)

    const Segment = (props: { color: string; text: string }) => <text fg={props.color}>{` ${props.text} `}</text>

    const StatusLine = (props: { sessionID?: string }) => {
      const sessionID = () => props.sessionID
      const location = () => {
        const id = sessionID()
        const directory = id ? context.data.session.get(id)?.location.directory : undefined
        return directory ? { directory } : (context.location ?? context.data.location.default())
      }
      const session = () => (sessionID() ? context.data.session.get(sessionID()!) : undefined)
      const messages = () => {
        const id = sessionID()
        if (!id) return []
        if (!synced.has(id)) {
          synced.add(id)
          void context.data.session.message.sync(id)
        }
        return context.data.session.message.list(id) ?? []
      }

      // Model and thinking variant: what the prompt has selected (variant undefined = the model's default).
      const modelRef = () => {
        const picked = context.ui.model.current()
        if (picked) return { providerID: picked.providerID, id: picked.modelID, variant: picked.variant }
        return session()?.model
      }
      const modelInfo = () => {
        const ref = modelRef()
        if (!ref) return undefined
        const models = context.data.location.model.list(location()) ?? []
        return models.find((m) => m.providerID === ref.providerID && (m.id === ref.id || m.modelID === ref.id))
      }

      // A picked variant shows as is. With none picked, show the effort the model's own config
      // sends (e.g. body.reasoning_effort in opencode.jsonc) as "xhigh (default)".
      const thinking = () => {
        const variant = modelRef()?.variant
        if (variant) return variant
        const body = modelInfo()?.body ?? {}
        const effort = body.reasoning_effort ?? body.reasoningEffort ?? body.reasoning?.effort
        return typeof effort === "string" ? `${effort} (default)` : "default"
      }

      const directory = () => {
        const dir = location().directory
        if (dir !== watched) {
          watched = dir
          void refreshGit()
        }
        return dir
      }
      const branch = () => context.data.location.vcs.info(location())?.branch.current

      const contextUsed = () => {
        const list = messages()
        for (let i = list.length - 1; i >= 0; i--) {
          const m = list[i]
          if (m.type === "assistant" && m.tokens) return m.tokens.input + m.tokens.cache.read + m.tokens.cache.write
          if (m.type === "compaction" && m.status === "completed") return 0
        }
        return 0
      }
      const contextBar = () => {
        const limit = modelInfo()?.limit.context
        const used = contextUsed()
        if (!limit) return `Context: ${kilo(used)}`
        const pct = Math.min(100, Math.round((used / limit) * 100))
        const filled = Math.min(BAR_CELLS, Math.round((used / limit) * BAR_CELLS))
        return `Context: ${"▓".repeat(filled)}${"░".repeat(BAR_CELLS - filled)} ${kilo(used)}/${kilo(limit)} (${pct}%)`
      }
      const compactions = () => messages().filter((m) => m.type === "compaction" && m.status === "completed").length
      const cost = () => (sessionID() ? context.data.session.cost(sessionID()!) : 0)
      const lastSkill = () => {
        const list = messages()
        for (let i = list.length - 1; i >= 0; i--) {
          const m = list[i]
          if (m.type === "skill") return m.skill
        }
        return "none"
      }

      return (
        <box flexDirection="column" flexShrink={0}>
          <box flexDirection="row" flexWrap="wrap">
            <Segment color={COLOR.model} text={`Model: ${modelInfo()?.name ?? modelRef()?.id ?? "default"}`} />
            <Segment color={COLOR.model} text={`Thinking: ${thinking()}`} />
            <Segment color={COLOR.cwd} text={`cwd: ${directory()}`} />
            {branch() ? <Segment color={COLOR.git} text={`⎇ ${branch()}`} /> : null}
            {git.repo && git.directory === directory() ? (
              <Segment color={COLOR.git} text={`(+${git.ins},-${git.del})`} />
            ) : null}
          </box>
          <box flexDirection="row" flexWrap="wrap">
            <Segment color={COLOR.context} text={`↻ ${compactions()}`} />
            <Segment color={COLOR.context} text={contextBar()} />
            <Segment color={COLOR.cost} text={`Cost: $${cost().toFixed(2)}`} />
          </box>
          <box flexDirection="row" flexWrap="wrap">
            <Segment color={COLOR.meta} text={`Skill: ${lastSkill()}`} />
            {sessionID() ? <Segment color={COLOR.meta} text={`Session ID: ${sessionID()}`} /> : null}
          </box>
        </box>
      )
    }

    const currentSession = () => {
      const route = context.ui.router.current()
      return route.type === "session" ? route.sessionID : undefined
    }
    const dispose = context.ui.slot({
      append: "app",
      render: () => <StatusLine sessionID={currentSession()} />,
    })

    return () => {
      clearInterval(timer)
      dispose()
    }
  },
})
