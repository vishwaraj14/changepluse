# Security

## Report a problem

Please do not open a public issue. On this repository's **Security** tab, choose **Report a
vulnerability**. Only the maintainers can see your report.

Include the ChangePlus and git versions, what happens, and the steps to repeat it with an invented
repository. Do not send real secrets or private source code.

ChangePlus is in early development. Fixes are made on the `main` branch only.

## What counts as a vulnerability

- A repository makes ChangePlus run a program, open a network connection or read files outside it
- ChangePlus changes a repository it reads
- An MCP tool reads a repository you did not allow, gives access, or approves a release
- Another user of the computer can read ChangePlus's files
- ChangePlus reads source code without `changeplus init --code`, or opens a file such as `.env`
- A source file being parsed makes ChangePlus run a program, or stop working
- Source text, an author's email address or a recognizable secret appear in a report or MCP answer

## Known limits

These are documented and not vulnerabilities:

- A program that already runs as your user can read what you can read, and can imitate a terminal.
- Secrets are recognized by their shape; an ordinary password in a commit message is not.
- An AI assistant that you connect sends what it receives to its provider.
- Windows and macOS have no tested protection.

More in [Limitations](docs/limitations.md) and [Architecture](docs/architecture.md).
