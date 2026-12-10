# agent-diff

Agents write code faster than you can read the review.

`agent-diff` opens the change in your browser as a side-by-side diff: mechanical edits folded away, files in reading order, the agent's notes on the lines where behavior changes.

```bash
apm install xronos-i-am/agent-diff
```

Русская версия: [README.ru.md](README.ru.md)

![agent-diff demo: launch from the terminal, the diff page with reading order, and a live answer to a question on a line](docs/demo.gif)

A regular diff in GitLab, GitHub or an IDE shows a long list of files, and it is hard to tell what actually changed: the real edit is mixed with noise — moved code, renamed files, formatting and indentation changes, mode changes, deleted files, the same tiny edit in a dozen places.

`agent-diff` strips that noise first. Many technical edits are detected automatically with `git` and `difftastic` and set aside: you know there is nothing to read there. The agent arranges the rest by meaning in reading order — from the main point to the details: first the change the MR was made for, last the mechanical edits that do not change behavior. On top of that, the agent adds notes where behavior changes invisibly: a condition changed, a check disappeared, a default value changed.

The result opens in the browser on a side-by-side diff page. If a line is unclear, select it and ask the agent — the answer appears right under your question.

## Contents

- [Install](#install)
- [`agent-diff` — side-by-side diff](#agent-diff)
- [`agent-read-doc` — read whole documents](#agent-read-doc)
- [`setup-agent-diff` — your own annotation rules](#setup-agent-diff)
- [Compared with hosted AI reviewers](#compared-with-hosted-ai-reviewers)
- [Main branch of the repository](#main-branch-of-the-repository)

## Install

The package ships several skills: [`agent-diff`](#agent-diff), [`agent-read-doc`](#agent-read-doc) and [`setup-agent-diff`](#setup-agent-diff).

**Through APM (recommended)** — run it in the project root and the skills land in its [`apm.yml`](https://github.com/microsoft/apm):

```bash
apm install xronos-i-am/agent-diff
apm install -g xronos-i-am/agent-diff   # every project on the machine
```

**As a Claude Code plugin** — Claude Code 2.1.275 or newer:

```bash
claude plugin marketplace add xronos-i-am/agent-diff
claude plugin install agent-diff@agent-diff
```

**As a Gemini CLI extension**:

```bash
gemini extensions install https://github.com/xronos-i-am/agent-diff
```

**As a Codex plugin** — Codex CLI 0.142 or newer (earlier versions rejected the `./` path to the repository root in `.agents/plugins/marketplace.json`):

```bash
codex plugin marketplace add xronos-i-am/agent-diff
codex plugin add agent-diff@agent-diff
```

**Through `npx skills`** — [skills.sh](https://skills.sh) finds `skills/*/SKILL.md` in the repository:

```bash
npx skills add xronos-i-am/agent-diff
```

### Platforms

Linux and macOS. Windows is not supported.

### Requirements

Minimum versions:

1. `git` ≥ 2.31 — for `rev-parse --path-format=absolute`;
2. `python3` ≥ 3.9.

Optional — `agent-diff` works without them, but does less:

| Tool | What it adds |
| --- | --- |
| `difftastic` | finds files where only formatting changed and sets them aside |
| `gh` | links GitHub issues, imports PR discussions, posts to PRs |
| `glab` | links GitLab issues, imports MR discussions, posts to MRs |
| Chrome or Chromium | the browser that shows the diff page |
| `xdg-open` (Linux), `open` (macOS) | lets the agent open the page itself |

## agent-diff

The `agent-diff` skill opens a diff on a side-by-side page with the agent's notes. It works in two modes.

### Current changes

Live mode: the page follows the working tree, and when the agent fixes something from your note, the fix shows up immediately.

```
/agent-diff
```

What ends up in the review:

- **in a worktree** — every commit of the worktree since its common ancestor with the main branch of the main checkout, plus uncommitted changes;
- **on a separate branch** — all of its commits and uncommitted changes;
- **in the main checkout on the main branch** — uncommitted changes, or the last commit when there are none.

### Branches, MRs and PRs

You can review a branch, MR, PR or commit without a local copy of the code, and without changing anything. With `gh` or `glab` configured, the result of a thread goes back to the PR or MR as a comment.

```
/agent-diff https://gitlab.example.com/group/project/-/merge_requests/123
/agent-diff main...feature
```

You can also say what to review in your own words: the skill understands a link to an MR, PR or issue, a number, a branch, a tag, a hash and a range.

PR/MR discussions are pulled onto the page while you review.

### The page

The agent reads the changes, writes the summary, groups the files and comments the non-obvious lines, then opens the diff in the browser. While the page is open, the agent answers the questions you ask right on it.

## agent-read-doc

The `agent-read-doc` skill opens Markdown documents for reading.

```
/agent-read-doc
/agent-read-doc README.md
/agent-read-doc docs/*.md **/SKILL.md
```

What you can pass:

- **nothing** — every `*.md` in the root and recursively in `docs/` and `skills/`;
- **a file path** — a single document;
- **a directory** — every `*.md` in it, recursively;
- **a glob** — for example `docs/*.md` or `**/SKILL.md`.

## setup-agent-diff

Both skills — [`agent-diff`](#agent-diff) and [`agent-read-doc`](#agent-read-doc) — let you define the rules they follow: the order of groups, the shape of the summary, descriptions and comments. The skill keeps a minimum that makes a review self-sufficient, and leaves the rest in a sample you can copy and edit.

To override the rules, run the `setup-agent-diff` skill: it drops the sample into the project's `docs/agents/` or into your personal directory, and you edit the copy.

Rules come from the first place found, in descending priority:

1. the project file `docs/agents/agent-diff-rules.md` (for reading — `docs/agents/agent-read-doc-rules.md`);
2. the personal file `~/.config/agent-diff/agent-diff-rules.md` (for reading — `agent-read-doc-rules.md`);
3. by default, the sample inside the skill itself: [for reviews](skills/agent-diff/assets/rules.md), [for reading](skills/agent-read-doc/assets/rules.md).

## Compared with hosted AI reviewers

Hosted reviewers put a bot on your pull requests. `agent-diff` is not a bot: it prepares a change for you to read, on your machine, and lets you ask about any line while you read it.

| | agent-diff | CodeRabbit | Greptile | Claude Code Review |
| --- | --- | --- | --- | --- |
| Where it runs | your machine, in your browser | vendor cloud | vendor cloud | Anthropic's infrastructure |
| What it does | prepares a diff for a human to read: noise folded, reading order, notes on the lines | autonomous review bot posting PR comments | autonomous review over an indexed codebase | autonomous multi-agent review of pull requests |
| When you see it | when you ask for it | on every pull request | on every pull request | on every pull request |
| Where your code goes | nowhere new: the page is served from your machine, and only the model your agent already runs sees the diff | the vendor's cloud and its model providers | the vendor's cloud and its model providers | Anthropic's infrastructure |
| Git hosts | any repository you can clone; MR/PR through `gh` or `glab` | GitHub, GitLab, Bitbucket, Azure DevOps | GitHub, GitLab | GitHub only |
| Price | free, MIT | free for public repositories, paid plans from about $24 per developer per month | from about $30 per seat, review credits on top | Team and Enterprise plans, billed per review |

"Local" here means there is no review service in the middle: `agent-diff` runs on your machine and talks to no vendor of its own. Your agent's model still reads the diff — the same model that already read the file when it wrote the change. If the code must not reach a model at all, no AI reviewer will do, including this one.

Figures checked in December 2026; vendors change plans often, so confirm on their pages.

They are complementary. A bot reviews the pull request; `agent-diff` reads anything a bot cannot reach — uncommitted work, a branch on your machine, a PR from another repository, a diff the reviewer already commented on.

## Main branch of the repository

`agent-diff` measures changes against the repository's main branch — `main` or `master`. If your task branch was created from another branch, the review includes that branch's changes too, even though you have already seen them.

Example: `feature-2` was created from `feature-1`, and `feature-1` from `main`. A review of `feature-2` shows the changes of both branches.

In that case, tell git which branch is the main one:

```bash
git remote set-head origin feature-1
```

Now `agent-diff` measures changes from `feature-1`.

To switch back:

```bash
git remote set-head origin --auto   # ask the server which branch is the default
# or explicitly
git remote set-head origin main
```

MRs and PRs are also measured from the main branch: `agent-diff` does not ask `gh` or `glab` for the target branch. The main branch is `<remote>/HEAD` of the remote that holds the target — for an MR, the remote where it was found, otherwise `origin`.

## License

[MIT](LICENSE)
