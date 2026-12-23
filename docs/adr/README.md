# Decision records

Each file here records one decision that the code can't explain on its own. It
is a choice between real alternatives that someone could undo by mistake.
Product calls count as well as technical ones. Write one when the API leaves
something out on purpose, when it departs from what an ODK or OpenRosa spec
seems to say, or when the obvious fix is the one that was turned down.

Most changes don't need one. The reason for a line of code belongs in a comment
next to it, and how a feature works belongs in its docstrings or in
[`docs/`](..).

## Writing one

Copy the shape of a recent record and give it the next number. Each record
opens with a short list of its status and dates, then has sections for the rest:

- **Status.** Proposed, Accepted, or Superseded by the record that replaces it.
- **Recorded date.** When the record was written. A record written after the
  decision was made also gives the **Decided date**.
- **Context.** What forced a choice.
- **Decision.** What was chosen, stated so a reader can act on it.
- **Alternatives.** What else was considered, and why it lost.
- **Consequences.** What follows, including the costs.
- **References.** Repository docs and source files.

Explain the decision without the issue tracker. A reader should not need an
issue or pull request to follow it. Link docs and source in this repository, and
keep issue and pull request links in commits and pull requests.

Don't rewrite a decision that changes. Mark the old record Superseded, link the
new one, and record the new decision under the next number.

## Records

| Number                                                      | Decision                                                                 |
| ----------------------------------------------------------- | ------------------------------------------------------------------------ |
| [0001](0001-active-organization-project-form-visibility.md) | Projects and forms are visible only while their organization is active  |
| [0002](0002-submission-edits-leave-updated-entities.md)     | Editing a submission doesn't change entities it already created or updated |
| [0003](0003-entity-versions-and-update-conflicts.md)        | Entities have versions, and the server refuses only API updates for a stale version |
| [0004](0004-submission-review-holds-back-only-creates.md)   | Submission review holds back entity creates, but not updates |
