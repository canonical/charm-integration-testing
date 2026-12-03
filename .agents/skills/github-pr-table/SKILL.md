---
name: github-pr-table
description: Create a Markdown table of a user's pull requests, including change size, stack groups, and review status. Use when asked to summarize PRs ready for review across one or more repositories.
---

# Summarize pull requests

## Goal

Return a current, evidence-based Markdown table of the requested author's PRs.
This skill only reads GitHub; it does not change PRs or post the table.

## Workflow

1. **Set the scope.** Use the requested repositories and author; for "my PRs",
   identify the authenticated user with `gh api user --jq '.login'`. Unless
   the user specifies otherwise, include open, non-draft PRs, even if they are
   approved or based on another PR. If a repository or author is ambiguous,
   ask. Do not include merged PRs unless the requested scope includes them.
2. **Collect PRs.** Query each repository, following all pages. For example,
   `gh api --paginate --slurp 'repos/OWNER/REPO/pulls?state=open&per_page=100'`
   returns all open PRs; filter by author and `draft` locally. For each match,
   use `gh pr view NUMBER --repo OWNER/REPO --json url,title,body,additions,deletions,reviewDecision,reviewRequests,reviews,isDraft,headRefName,baseRefName,state,mergedAt`
   to retrieve the details. For a different requested state, adjust the query.
   If a repository or field cannot be read, report the limitation instead of
   presenting an incomplete result as complete.
3. **Identify stacks.** Compare each PR's base branch with the head branch and
   repository of other PRs, including relevant PRs outside the requested
   output scope. Check PR descriptions for explicit stack relationships.
   Group connected PRs under a short descriptive label and number each position
   from base to tip, such as `Docs/triage stack (5/5)`. Count the whole stack,
   including relevant PRs outside the requested output scope; leave standalone
   PRs blank. Do not infer a stack from similar titles or shared topics. If a
   dependency or position cannot be resolved, say so rather than guessing.
4. **Report.** Put each stack's rows together, ordered from base to tip.
   Sort stacks by label, then list standalone PRs grouped by repository and
   ordered by descending PR number. Produce one row per PR with:
   - **Link:** `[repo#number](PR-URL)`, using the actual PR URL.
   - **Title / description:** the title, optionally with a concise summary.
   - **Lines changed:** additions and deletions separately, as `+N / -N`.
   - **Stack group:** the shared label and position, or blank.
   - **Status:** `:merged:` for merged PRs. For open PRs, show `:draft:` if
     draft, `:approved:` if the current `reviewDecision` is `APPROVED`, or
     `:changes-requested:` if it is `CHANGES_REQUESTED`. Also show
     `:git-rereview-requested:` when a currently requested individual reviewer
     has previously submitted a review; a first review request alone is not a
     rereview. Multiple statuses can apply; otherwise leave the cell blank.

Escape Markdown table delimiters in PR titles and summaries. State any
uncertainties or inaccessible data alongside the table. If there are no
matches, say so.
