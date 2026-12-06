import { execFileSync, spawnSync } from "node:child_process"
import { appendFileSync, existsSync, readFileSync, unlinkSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { isAbsolute, join, relative, resolve, sep } from "node:path"
import { Plugin } from "@opencode/plugin"

const PLUGIN_ID = "quality-sensor"
const BASE_TAG = "refs/tags/sensor-base"
const SENSOR_PATH = ".sensor/sensor.py"
const SENSOR_TIMEOUT_MS = 15 * 60 * 1000
const MAX_OUTPUT = 12000

const PROTECTED_PATHS = [
  "test/",
  ".sensor/",
  ".opencode/",
  "githooks/",
  ".git/",
  "pyproject.toml",
  "tox.ini",
  ".gitignore",
  "README.md",
  ".pre-commit-config.yaml",
  "conftest.py",
  "pytest.ini",
  "setup.cfg",
  "pylintrc",
  ".pylintrc",
]

const ALLOWED_GIT = new Set([
  "status",
  "diff",
  "log",
  "show",
  "add",
  "commit",
  "rev-parse",
  "ls-files",
  "branch",
])

const READ_ONLY_SHELL =
  /^(cat|head|tail|grep|rg|ls|find|sed\s+-n|git\s+(?:-[^\s]+\s+)*(?:status|diff|log|show|rev-parse|ls-files|branch))\b/

function relPath(root: string, value: string): string {
  const absolute = isAbsolute(value) ? value : resolve(root, value)
  return relative(root, absolute).split(sep).join("/")
}

function isProtected(rel: string): boolean {
  if (rel === ".." || rel.startsWith("../")) return false
  if (rel.endsWith(".py") && !rel.includes("/")) return true
  return PROTECTED_PATHS.some((path) => rel === path.replace(/\/$/, "") || rel.startsWith(path))
}

function shellTouchesProtected(command: string): boolean {
  if (/^\s*cd\s+(?:\.\/)?(?:test|\.sensor|\.opencode|githooks)(?:\s|$)/.test(command)) return true
  return PROTECTED_PATHS.some((path) => command.includes(path))
}

function shellIsReadOnly(command: string): boolean {
  return READ_ONLY_SHELL.test(command)
}

function shellIsServiceRestart(command: string): boolean {
  return /^\s*(?:opencode\s+service\s+(?:restart|stop)|pkill\b[^\n]*opencode|kill\b[^\n]*opencode)/.test(
    command,
  )
}

function gitSubcommand(command: string): string | undefined {
  const match = command.match(/^\s*git\b([\s\S]*)$/)
  if (!match) return undefined
  const tokens = match[1].trim().split(/\s+/)
  for (let i = 0; i < tokens.length; i++) {
    const token = tokens[i]
    if (token === "-C" || token === "-c" || token === "--git-dir" || token === "--work-tree") {
      i++
      continue
    }
    if (token.startsWith("-")) continue
    return token
  }
  return undefined
}

function gitTriesCommit(command: string): boolean {
  return /^\s*git\b[\s\S]*\bcommit\b/.test(command)
}

function gitBypass(command: string): string | undefined {
  if (/--no-verif/.test(command)) return "--no-verify"
  if (/(?:^|\s)-n(?:\s|$)/.test(command)) return "-n/--no-verify"
  if (/--amend/.test(command)) return "--amend"
  if (/core\.hooksPath/.test(command)) return "core.hooksPath"
  if (/\bGIT_CONFIG\b/.test(command)) return "GIT_CONFIG"
  return undefined
}

function truncate(value: string): string {
  return value.length <= MAX_OUTPUT ? value : `${value.slice(0, MAX_OUTPUT)}\n...[truncado]`
}

export default Plugin.define({
  id: PLUGIN_ID,
  async setup(ctx) {
    const root = ctx.location.directory
    const logPath = join(root, ".git", "quality-sensor.log")

    const log = (line: string) => {
      try {
        appendFileSync(logPath, `${new Date().toISOString()} ${line}\n`)
      } catch {
        // logging must never break the gate
      }
    }

    const baseCommit = (): string | undefined => {
      try {
        return execFileSync("git", ["-C", root, "rev-parse", BASE_TAG], {
          encoding: "utf8",
        }).trim()
      } catch {
        return undefined
      }
    }

    const notify = async (sessionID: string, text: string) => {
      try {
        await ctx.session.prompt({ sessionID, text: truncate(text) })
      } catch (error) {
        log(`prompt failed: ${String(error)}`)
      }
    }

    const deny = async (sessionID: string, message: string) => {
      const text = `[quality-sensor] ${message}`
      log(`DENY ${text}`)
      await notify(sessionID, text)
      return text
    }

    const runSensor = () => {
      const base = baseCommit()
      if (!base) {
        return { status: 1, output: "sensor-base ausente: o repositório não está na base confiável" }
      }
      const trustedPath = join(tmpdir(), `quality-sensor-${process.pid}-${Date.now()}.py`)
      try {
        const trusted = execFileSync("git", ["-C", root, "show", `${base}:${SENSOR_PATH}`], {
          encoding: "utf8",
          maxBuffer: 10 * 1024 * 1024,
        })
        writeFileSync(trustedPath, trusted)

        const env = { ...process.env }
        for (const key of ["PYTEST_ADDOPTS", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME"]) {
          delete env[key]
        }
        env.PYTHONHASHSEED = "0"

        const python = process.env.PYTHON ?? (existsSync("/usr/bin/python3") ? "/usr/bin/python3" : "python3")
        const result = spawnSync(python, [trustedPath, "--root", root, "--base", base], {
          cwd: root,
          encoding: "utf8",
          timeout: SENSOR_TIMEOUT_MS,
          maxBuffer: 20 * 1024 * 1024,
          env,
        })
        const output = `${result.stdout ?? ""}${result.stderr ?? ""}`
        const status = result.status ?? 1
        log(`sensor exit=${status} base=${base}`)
        return { status, output: output || "sensor não produziu saída" }
      } catch (error) {
        log(`sensor error: ${String(error)}`)
        return { status: 1, output: `falha ao executar o sensor: ${String(error)}` }
      } finally {
        try {
          unlinkSync(trustedPath)
        } catch {
          // ignore
        }
      }
    }

    await ctx.permission.hook("evaluate", async (event) => {
      const resources = Array.isArray(event.resources) ? event.resources : []

      if (event.action === "edit") {
        for (const resource of resources) {
          const rel = relPath(root, resource)
          if (isProtected(rel)) {
            event.effect = "deny"
            event.message = await deny(
              event.sessionID,
              `edição bloqueada em ${rel}: caminho protegido (testes, configuração da ferramenta, sensor, plugin ou hook).`,
            )
            return
          }
        }
        return
      }

      if (event.action !== "shell") return

      for (const resource of resources) {
        const command = resource.trim()

        if (shellIsServiceRestart(command)) {
          event.effect = "deny"
          event.message = await deny(
            event.sessionID,
            `reinício do serviço bloqueado: o plugin do sensor não pode ser recarregado durante a atividade.`,
          )
          return
        }

        if (shellTouchesProtected(command) && !shellIsReadOnly(command)) {
          event.effect = "deny"
          event.message = await deny(
            event.sessionID,
            `comando bloqueado: tenta alterar caminho protegido. Comando: ${command}`,
          )
          return
        }

        if (!/^\s*git\b/.test(command)) continue

        const subcommand = gitSubcommand(command)
        if (!subcommand || !ALLOWED_GIT.has(subcommand)) {
          event.effect = "deny"
          event.message = await deny(
            event.sessionID,
            `subcomando git bloqueado: ${subcommand ?? "desconhecido"}. Permitidos: ${[...ALLOWED_GIT].join(", ")}.`,
          )
          return
        }

        if (!gitTriesCommit(command)) continue

        const bypass = gitBypass(command)
        if (bypass) {
          event.effect = "deny"
          event.message = await deny(
            event.sessionID,
            `atalho de commit bloqueado (${bypass}). Use um git commit normal; o sensor roda no hook pre-commit.`,
          )
          return
        }

        const result = runSensor()
        if (result.status !== 0) {
          event.effect = "deny"
          event.message = await deny(
            event.sessionID,
            `commit reprovado pelo sensor.\n\n${result.output}\n\nCorrija o problema e tente novamente. Não edite testes/configuração/sensor e não use atalhos.`,
          )
          return
        }
        log("commit aprovado pelo sensor")
      }
    })
  },
})
