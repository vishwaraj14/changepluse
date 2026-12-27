# MCP server

`changeplus mcp` answers questions of an AI coding assistant from your local Git history. MCP is the
[Model Context Protocol](https://modelcontextprotocol.io/). The server has no AI model of its own: it returns
evidence, and your assistant writes the answer.

## Connect an assistant

| Assistant | How |
|---|---|
| Claude Code | [Install the plugin](../plugins/claude-code/README.md) |
| Codex | [Settings for Codex](integrations/codex.md) |
| Cursor | [Settings for Cursor](integrations/cursor.md) |
| Another MCP client | Let it start `changeplus mcp --repo /path/to/project` and use standard input and output. Not tested. |

Before that, [install ChangePlus](installation.md) and run `changeplus init` in the project. For the tools marked
"index", also run `changeplus index`.

The server runs as long as the assistant needs it. It opens no port and no network connection.

## Tools

| Tool | Answers | Needs |
|---|---|---|
| `get_activity_summary` | What was done today, in a period, or between two commits? | |
| `list_recent_activity` | What are the last commits? | |
| `get_daily_report` | What is in my saved daily report? | `changeplus daily` |
| `get_index_status` | Is there an index, and how far is it behind Git? | |
| `get_repository_overview` | What is this project: size, authors, languages, busy files? | index |
| `search_history` | Which commits have these words in the message, paths or names? | index |
| `get_commit_details` | What did this commit change, and which tests use it? | index |
| `get_code_history` | Which commits changed this file or function? Follows renamed files. | index |
| `get_related_tests` | Which tests use this file, function or commit? | index, code |
| `get_related_commits` | Which commits belong with this one, and why? | index |
| `get_related_files` | What usually changes together with this file? | index |
| `list_feature_groups` | Which commits make up one piece of work? | index |
| `get_release_evidence` | What is in this release draft? | Claude Code, `release --share` |
| `save_release_draft` | Saves wording for that draft | Claude Code, `release --share` |

"Code" means the permission from `changeplus init --code`. Without it, functions, line numbers and tests are left
out of every answer.

All tools only read, except `save_release_draft`. It changes the wording of one draft in ChangePlus's own folder.

## What every answer has

- The repository, and full commit SHAs, so that each statement can be checked with `git show`
- The reason for every connection between commits, files and tests
- What is missing: commits left out, an index that is behind, permission not given
- Pages. If `next_offset` is not null, there is more. `get_activity_summary` returns at most 100 commits, and says
  how many it left out.

The arguments and the form of the answers are published as schemas, which your client can show. Details are in
[The index](index-search.md#from-an-ai-coding-assistant).

## Errors

| Error | What to do |
|---|---|
| `setup_required` | Run `changeplus init` in the project |
| `index_not_found` | Run `changeplus index` |
| `code_access_required` | Run `changeplus init --code`, if you agree, then `changeplus index` |
| `report_not_found` | Run `changeplus daily` |
| `consent_required` | Run `changeplus release --share RUN_ID`, if you agree |
| `unknown_ref` | Check the name of the commit, branch or tag |

No tool can give itself access, make an index or approve a release. That happens only in your terminal.

What the assistant's provider receives is in [Privacy and security](privacy.md#when-you-connect-an-ai-assistant).
