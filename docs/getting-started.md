# Getting started

Try ChangePlus on a small made-up project. Your own repositories, settings and Git configuration
are not touched.

You need ChangePlus [installed](installation.md), and a copy of this repository.

## 1. Create the demo project

In the ChangePlus folder, choose a folder that does not exist yet:

```sh
examples/demo/create.sh ~/changeplus-tryout
```

This creates `~/changeplus-tryout/shop`, a Git repository with nine commits by two invented people,
Maya Rao and Sam Cole. The commits are dated from three days ago until now.

Now load the demo's settings, so that everything ChangePlus writes stays in the same folder:

```sh
source ~/changeplus-tryout/env.sh
cd ~/changeplus-tryout/shop
```

`env.sh` sets `XDG_CONFIG_HOME` and `XDG_DATA_HOME`, which other programs use too. Do nothing else in
this terminal, and close it when you are done.

## 2. Allow the repository

ChangePlus reads nothing until you allow it. Here you are Maya:

```sh
changeplus init --author "Maya Rao"
```

Type `y`. ChangePlus remembers this repository; it asks again for every other one.

## 3. Make reports

```sh
changeplus daily                          # everything so far, and saves the report
changeplus daily                          # again: nothing new
changeplus standup --author me            # yesterday and today, only Maya's commits
changeplus summary --from v1.0 --to v1.1  # between two versions
changeplus search login                   # commits about "login"
```

Add a commit, and `changeplus daily` reports only that one:

```sh
echo "Opening hours: 9 to 5" >> README.md
git -c user.name="Maya Rao" -c user.email=demo@example.invalid commit -am "docs: add opening hours"
changeplus daily
```

## 4. Make release notes

```sh
changeplus release --base v1.0 --head v1.1 --label 1.1 --audience customer
```

This prints a run ID and the path of a draft. Answer the questions with that ID:

```sh
changeplus release --approve RUN_ID
```

One commit is called only "Update login text", so ChangePlus asks you what kind of change it is. It
also asks who is affected, whether anyone must act, whether the release is deployed, and whether there are
known issues. When you
approve, it writes the release notes and a technical changelog, and prints where they are.

## 5. Clean up

Close the terminal, then delete the folder:

```sh
rm -r ~/changeplus-tryout
```

## Next

Open a new terminal, go to one of your own projects and run `changeplus init --author "Your Name"`.

- [Daily reports, standups and search](daily-reports.md)
- [Release notes and changelogs](release-notes.md)
- Connect [Claude Code](../plugins/claude-code/README.md), [Codex](integrations/codex.md) or
  [Cursor](integrations/cursor.md)
