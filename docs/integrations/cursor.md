# ChangePlus with Cursor

**Status: partially verified.** See [what was tested](#what-was-tested). Cursor has listed the
tools, but no tool call or answer inside Cursor has been checked, because that needs a signed-in
Cursor.

Cursor starts the same local server as every other app, `changeplus mcp`. Cursor's documentation
now opens at docs.grok.com and calls the product "Grok Build"; on 2026-12-25 it still documented the
`.cursor/` paths used here.

## Set up one project

1. [Install ChangePlus](../installation.md) and allow the project. Run this in the project:

   ```sh
   changeplus init --author "Your Name"
   ```

2. Create `.cursor/mcp.json` in the project. Start from
   [the example](../../examples/cursor/.cursor/mcp.json):

   ```json
   {
     "mcpServers": {
       "changeplus": {
         "type": "stdio",
         "command": "/absolute/path/to/changeplus",
         "args": ["mcp", "--repo", "/absolute/path/to/your/project"]
       }
     }
   }
   ```

   Replace `command` with what `command -v changeplus` prints, and the last value with the full
   path of the project. If you forget the second one, the server refuses to start.

3. Copy the [rule](../../examples/cursor/.cursor/rules/changeplus.mdc) and the shared skill to the
   project. Run this in the ChangePlus folder:

   ```sh
   mkdir -p /path/to/project/.cursor/rules /path/to/project/.agents/skills
   cp examples/cursor/.cursor/rules/changeplus.mdc /path/to/project/.cursor/rules/
   cp -r .agents/skills/changeplus-daily-summary /path/to/project/.agents/skills/
   ```

4. Open the project in Cursor and approve the server when asked.

If the project is shared, `mcp.json` contains paths from your computer. Do not commit it without
thinking about that.

## Why not `${workspaceFolder}`

Cursor documents `${workspaceFolder}` for `mcp.json`. But `cursor-agent mcp list-tools` in version
2026.12.23 passed it on without filling it in, and a real session could not be tested without
signing in. Until it is verified, use the full path. With an unfilled variable the server stops with
an error, so it can never pick another repository by accident.

There is no recommended `~/.cursor/mcp.json` for the same reason: one fixed path is wrong for
every other project.

## Use

Ask "What did I work on today?" or "Summarize my last five commits".

## Which repository it uses

Only the one in `--repo`, wherever Cursor starts the server. You can offer more with
`allowed_repos` in ChangePlus's `config.toml`; each also needs `changeplus init`. Tools accept
only the names of these repositories, never another path.

## Privacy

- Cursor receives commit SHAs, the first lines of messages, author names, dates, file names and
  line counts. It sends them to its own service and to the provider of the model you chose.
- It receives no source files, author email addresses or full messages from ChangePlus.
  Recognizable secrets are removed.
- If you allowed reading source code and made an index, it can also receive names and line numbers of
  functions, classes and tests.
- Every tool only reads. Cursor's own approval settings stay as they are.
- The release wording tools do not exist here. Release notes still work without AI, with
  `changeplus release` in a terminal.

## What was tested

With the Cursor command line 2026.12.23-045d656 on Linux, on 2026-12-25, with an empty home folder,
no account, and the example's two paths replaced by real ones:

| Check | Result |
|---|---|
| Server starts from the project file after approval | Passed |
| Exactly the three tools of version 0.1.0 are listed | Passed |
| The nine tools that read the [index](../index-search.md), added later | **Not tested in Cursor** |
| `${workspaceFolder}` is filled in by `mcp list-tools` | **No** |
| Cursor calls a tool | **Not tested, needs sign-in** |
| A model chooses the tools, uses the rule and skill, and cites real commits | **Not tested, needs sign-in** |
| Desktop app | **Not tested** |

`tests/integration/test_integrations.py` starts the server with the example's arguments on every
tested git version. There, the tools answer with real commits, and repositories without
permission are refused. It does not start Cursor.

## Finish the verification

In a signed-in Cursor, in an allowed project with recent commits:

1. The MCP settings list `changeplus` with twelve tools.
2. Ask "What did I work on today?", "Summarize my last five commits" and "Show my daily report"
   (run `changeplus daily` first). Cursor should call one tool for each.
3. Check every SHA in the answers with `git show --stat SHA`.
4. Run `changeplus index`, then ask "Which commits changed README.md?".
5. Point `--repo` to a repository you have not allowed and ask again. The answer should tell you
   to run `changeplus init`, and list no commits.
6. Try `${workspaceFolder}` as the path. If the server starts, Cursor filled it in. Check with two
   projects that each gets its own repository.

## Remove

Delete `changeplus` from `.cursor/mcp.json`, and the rule and skill. `changeplus init --revoke`
withdraws access to the repository.
