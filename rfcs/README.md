# Plain language RFCs

Use a Request for Comments (RFC) for proposed changes to meaning, reserved words,
syntax, type rules, diagnostics that affect compatibility, or edition policy.
Small fixes that bring an implementation back into agreement with the current
spec can go through the usual pull request. When it is unclear whether a fix
changes an existing program, start as an RFC.

The [template](template.md) is the source of truth for the proposal record.
The [boolean literals walkthrough](examples/boolean-literals.md) shows the
process with real examples and tests; it is not a record of public votes.

## From draft to decision

1. **Draft.** Copy the template. Say what the reader or programmer cannot do
   today, give the smallest useful program, and show a counterexample or two
   plausible readings. Record the current edition, compiler revision and
   commands. Mark informal ideas as drafts.
2. **Proposed.** Open an RFC issue in the project repository and link the draft.
   Keep the discussion open and link any revisions so readers can compare
   them. An issue is not an implementation promise. A maintainer may assign
   an RFC number and a repository path when the proposal is ready for review.
3. **In review.** Review the motivation, rejected alternatives, syntax and
   semantics, edition and migration consequences, and the evidence. Leave
   open questions in the draft and link substantive comments. Any acceptance
   time or review period is announced by the maintainers on the issue; silence
   is not approval. Update the proposal visibly when its scope changes.
4. **Decision.** A maintainer records the disposition and rationale in writing
   on the issue and in the RFC: accepted, revise and return to review,
   declined, or withdrawn by the author. Record what changed from the draft,
   unresolved risks, any conditions, the target edition, and links. Do not
   infer a decision from experiment code, a passing test, or an unmerged PR.
5. **Implementation and release.** Link a separate implementation PR and each
   check that supports an accepted guarantee. Mark unimplemented or unverified
   promises as such. A preview is not a release or a new default. Maintainers
   choose when to merge and ship, and separately record any decision to change
   the default edition. Update the RFC links when the implementation lands.

## Review gates

| Guarantee | What reviewers should ask for |
| --- | --- |
| One reading per sentence | An example for each plausible reading and parser output or the diagnostic that reports ambiguity. |
| Meaning frozen within an edition | A concrete previously valid program checked in the current edition. If the proposal changes it, keep the current edition unchanged and test the new edition explicitly. See [SPEC section 13](../SPEC.md#13-the-vocabulary). |
| Compiler agreement | Commands and expected results for both public CLIs. When applicable include check diagnostics, Core IR, LLVM IR, explain, fmt, and package locks. Use native execution for behavior that must hold there. |
| Review and implementation are traceable | Issue, revision, decision and implementation links; each promised behavior points to a test or named review procedure. Record any checks that could not be run. |

Copying a draft, reviewing local code, and running tests do not publish or decide
an RFC. Public submission and decisions belong to the project maintainers and
contributors using the official project repository.
