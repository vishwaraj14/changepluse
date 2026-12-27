# ChangePlus with Codex

**Status: partially verified.** See [what was tested](#what-was-tested). No answer written by
Codex has been checked yet, because that needs a signed-in Codex.

Codex starts the same local server as every other app, `changeplus mcp`. It works for the Codex
CLI and, according to OpenAI's documentation, for the IDE extension and the ChatGPT desktop app,
which share the configuration. It cannot work in Codex cloud, which has no access to your computer.

## Set up one project

1. [Install ChangePlus](../installation.md) and allow the project. Run this in the project:

   ```sh
   changeplus init --author "Your Name"
   ```

2. Create `.codex/config.toml` in the project. Start from
   [the example](../../examples/codex/.codex/config.toml):

   ```toml
   [mcp_servers.changeplus]
   command = "/absolute/path/to/changeplus"
   args = ["mcp"]
   enabled_tools = ["get_activity_summary", "list_recent_activity", "get_daily_report"]
   ```

   Replace `command` with what `command -v changeplus` prints. A full path is safer, because an
   app started from the desktop may not know your terminal's `PATH`.

3. Copy the shared skill to the project. Run this in the ChangePlus folder:

   ```sh
   mkdir -p /path/to/project/.agents/skills
   cp -r .agents/skills/changeplus-daily-summary /path/to/project/.agents/skills/
   ```

4. Start Codex in the project and trust it when asked. **Codex ignores `.codex/config.toml` in a
   project you have not trusted.**

If the project is shared, these files contain a path from your computer. Do not commit them
without thinking about that.

**For every project:** the same three settings can go in `~/.codex/config.toml`. The server still
uses only the repository you start Codex in, and only if you allowed it.

## Use

Ask "What did I work on today?" or mention the skill: `$changeplus-daily-summary`. Codex CLI
0.176 and later shows the model only skill names, not descriptions, so mentioning it is the
reliable way. `/mcp` shows whether the server runs.

## Which repository it uses

The server uses the repository that contains the folder Codex works in. A subfolder is fine. You
can offer more repositories with `allowed_repos` in ChangePlus's `config.toml`; each also needs
`changeplus init`. Tools accept only the names of these repositories, never another path.

## Privacy

- Codex receives commit SHAs, the first lines of messages, author names, dates, file names and
  line counts. It sends them to its AI provider: OpenAI, unless you set up another one.
- It receives no source files, author email addresses or full messages. Recognizable secrets are removed.
- If you allowed reading source code and made an index, it can also receive names and line numbers of
  functions, classes and tests.
- Every tool only reads. Codex's own approval settings stay as they are.
- The release wording tools do not exist here. `enabled_tools` is a second lock for that. Release
  notes still work without AI, with `changeplus release` in a terminal.

## What was tested

With Codex CLI 0.180.0 on Linux, on 2026-12-25, with an empty home folder, no account, and
the example's `command` replaced by a real path:

| Check | Result |
|---|---|
| Server starts from the user file, and from the project file after trusting the project | Passed |
| Project file is ignored without trust | Passed |
| Exactly the three tools of version 0.1.0 are offered | Passed |
| Each tool, called through Codex's app server, returns the repository's commits | Passed |
| Started in a subfolder: the right repository | Passed |
| Repository without permission, and another repository's path | Refused |
| A model chooses the tools, uses the skill and cites real commits | **Not tested, needs sign-in** |
| The nine tools that read the [index](../index-search.md), added later | **Not tested in Codex** |
| IDE extension and ChatGPT desktop app | **Not tested** |

`tests/integration/test_integrations.py` checks the example file and the server on every tested
git version. It does not start Codex.

## Finish the verification

In a signed-in Codex, in an allowed project with recent commits:

1. `/mcp` lists `changeplus` with twelve tools.
2. Ask "What did I work on today?", "Summarize my last five commits" and "Show my daily report"
   (run `changeplus daily` first). Codex should call one tool for each.
3. Check every SHA in the answers with `git show --stat SHA`.
4. Run `changeplus index`, then ask "Which commits changed README.md?".
5. Start Codex in a repository you have not allowed and ask again. The answer should tell you to
   run `changeplus init`, and list no commits.

## Remove

Delete the `[mcp_servers.changeplus]` part and the skill folder. `changeplus init --revoke`
withdraws access to the repository.
