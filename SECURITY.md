# Security

Please report a vulnerability privately through GitHub's **Report a vulnerability** button
(Security → Advisories) on this repository, not in a public issue. Include the version or commit,
what an attacker can do, and the steps to reproduce, with synthetic data only.

You can expect a first answer within a week. Fixes go into the next release; the advisory is
published once a fix is available.

Scope notes: TaskMem reads and writes Markdown files in the vault folder you point it at, and
runs `ssh` only when you configure remote routing (`tm-route`). Path handling that escapes the
vault, unsafe quoting of remote commands, and leaks of vault content are in scope.
